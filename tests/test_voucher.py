"""券规则、套餐与结算追查工具的核对。"""

import json
from pathlib import Path
import subprocess
import sys
import unittest

from voucher.ledger import Ledger
from voucher.model import ScopeStatus, SubsidyKind, SubsidyStatus
from voucher.views import settle_view, teller_view, trace_view

PACKAGE = Path(__file__).resolve().parents[1] / "materials" / "inbox.json"
ROOT = PACKAGE.parents[1]


class LedgerFixture(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.ledger = Ledger.from_package(PACKAGE)
        cls.p1 = cls.ledger.settle("P1")
        cls.p2 = cls.ledger.settle("P2")


class RuleParsingTests(LedgerFixture):
    def test_threshold_scope_exclusion_and_funding(self):
        r01 = next(rule for rule in self.ledger.rules if rule.record_id == "r01")
        self.assertEqual(r01.thresholds[0].minimum, 200)
        self.assertEqual(r01.thresholds[0].discount, 50)
        self.assertEqual(r01.thresholds[0].unit, "元")
        self.assertTrue(any("连续两晚" in clause for clause in r01.scope_clauses))
        self.assertEqual(r01.exclusions[0].fee, "接驳费")
        self.assertEqual(r01.exclusions[0].within, "联票")
        shares = {share.party: share.amount for share in r01.funding}
        self.assertEqual(shares, {"活动": 40, "门店": 10})
        self.assertTrue(any("自担" in text for text in r01.stacking))

    def test_supplement_hierarchy_and_clawback(self):
        r02 = next(rule for rule in self.ledger.rules if rule.record_id == "r02")
        self.assertEqual(r02.supplement_of, ["r01"])
        self.assertEqual(r02.clawbacks[0].trigger_below, 200)
        self.assertIn("活动承担部分", r02.clawbacks[0].target)
        self.assertIn("早餐券", r02.no_clawbacks[0].item)
        self.assertIn("已用份额", r02.no_clawbacks[0].scope)

    def test_no_unparsed_rule_fragments(self):
        for rule in self.ledger.rules:
            self.assertEqual(rule.unparsed, [], rule.record_id)


class OfferParsingTests(LedgerFixture):
    def test_optional_item_not_in_base_price(self):
        r03 = self.ledger.offers_by_id["r03"]
        base = [item for item in r03.items if not item.optional]
        optional = [item for item in r03.items if item.optional]
        self.assertEqual([item.price for item in base], [200])
        self.assertEqual([(item.label, item.price) for item in optional], [("接驳", 40)])
        self.assertTrue(r03.has_shared_items)

    def test_commitment_scope_pending(self):
        r09 = self.ledger.offers_by_id["r09"]
        commitment = r09.commitments[0]
        self.assertEqual(commitment.amount, 10)
        self.assertEqual(commitment.condition, "周末")
        self.assertEqual(commitment.scope_status, ScopeStatus.PENDING)
        self.assertTrue(any("环道" in issue and "灯湾" in issue for issue in commitment.scope_issues))
        self.assertFalse(commitment.occupies_activity_subsidy)

    def test_self_funded_never_occupies_activity_subsidy(self):
        for offer in self.ledger.offers:
            for commitment in offer.commitments:
                self.assertFalse(commitment.occupies_activity_subsidy)


class P1SettlementTests(LedgerFixture):
    def test_billable_excludes_shuttle(self):
        self.assertEqual(self.p1.billable_total, 240)
        self.assertTrue(self.p1.threshold_met)
        shuttle = next(line for line in self.p1.fee_lines if line.category == "transport")
        self.assertFalse(shuttle.billable)
        self.assertIn("接驳费排除", shuttle.excluded_reason)

    def test_subsidies_attributed_per_merchant(self):
        by_key = {(s.merchant, s.kind): s for s in self.p1.subsidies}
        self.assertEqual(by_key[("host", SubsidyKind.ACTIVITY)].amount, 28)
        self.assertEqual(by_key[("host", SubsidyKind.SELF_FUNDED)].amount, 8)
        self.assertEqual(by_key[("park", SubsidyKind.ACTIVITY)].amount, 12)

    def test_refund_returns_revoked_merchant_share(self):
        park = next(s for s in self.p1.subsidies if s.merchant == "park")
        self.assertEqual(park.status, SubsidyStatus.RETURNED)
        effect = self.p1.refund_effects[0]
        self.assertEqual(effect.merchant, "park")
        self.assertEqual(effect.billable_after, 160)
        self.assertTrue(effect.threshold_broken)

    def test_threshold_break_claws_back_activity_share_only(self):
        host_activity = next(
            s for s in self.p1.subsidies if s.merchant == "host" and s.kind == SubsidyKind.ACTIVITY
        )
        host_self = next(
            s for s in self.p1.subsidies if s.merchant == "host" and s.kind == SubsidyKind.SELF_FUNDED
        )
        self.assertEqual(host_activity.status, SubsidyStatus.CLAWED_BACK)
        self.assertIn("r02", host_activity.clause)
        self.assertEqual(host_self.status, SubsidyStatus.RETAINED)
        self.assertIn("不追收", host_self.clause)

    def test_shuttle_kept_and_hotel_stay_completed(self):
        states = {line.category: line.state for line in self.p1.fee_lines}
        self.assertEqual(states["transport"], "kept")
        self.assertEqual(states["ticket"], "revoked")
        self.assertEqual(states["lodging"], "active")

    def test_store_share_difference_traced(self):
        diff = next(d for d in self.p1.differences if "门店承担" in d.topic)
        self.assertEqual((diff.expected, diff.recorded, diff.difference), (10, 8, 2))
        self.assertEqual(diff.status, ScopeStatus.PENDING)
        self.assertIn("r01", diff.evidence)
        self.assertIn("r06", diff.evidence)

    def test_subsidy_never_exceeds_billable_fee(self):
        self.assertFalse(any("超过可计价金额" in d.topic for d in self.p1.differences))

    def test_no_double_claim_on_shared_items(self):
        self.assertFalse(any("重复认领" in d.topic for d in self.p1.differences))
        merchants = {}
        for line in self.p1.fee_lines:
            if line.merchant:
                self.assertNotIn(line.category, merchants)
                merchants[line.category] = line.merchant

    def test_late_commitment_not_applied(self):
        self.assertTrue(any("r09" in note for note in self.p1.timeline_notes))
        self.assertFalse(any("环道" in p.question for p in self.p1.pending))


class P2SettlementTests(LedgerFixture):
    def test_no_coupon_no_subsidy(self):
        self.assertFalse(self.p2.coupon_used)
        self.assertEqual(self.p2.subsidies, [])
        self.assertEqual(self.p2.billable_total, 220)

    def test_unverified_claim_pending_with_missing_evidence(self):
        claim = next(p for p in self.p2.pending if "接驳包含在房价中" in p.question)
        self.assertIn("核销依据", claim.missing_evidence[0])
        self.assertEqual(claim.confirm_with, ["host"])
        self.assertIn("r11", claim.records)

    def test_commitment_pending_for_this_order(self):
        commitment = next(p for p in self.p2.pending if "环道" in p.question)
        self.assertTrue(any("早餐费用明细" in item for item in commitment.missing_evidence))

    def test_hotel_part_settles_independently(self):
        lodging = next(line for line in self.p2.fee_lines if line.category == "lodging")
        self.assertEqual(lodging.merchant, "host")
        self.assertEqual(lodging.actual, 220)
        self.assertTrue(lodging.redeemed)

    def test_price_difference_traced(self):
        diff = next(d for d in self.p2.differences if "标价与实收" in d.topic)
        self.assertEqual(diff.difference, -20)
        self.assertEqual(diff.status, ScopeStatus.PENDING)


class ViewTests(LedgerFixture):
    def test_teller_remaining_benefits_and_confirmer(self):
        view = teller_view(self.p1)
        self.assertIn("接送", view["remaining_benefits"])
        states = {b["item"]: b["state"] for b in view["benefits"]}
        self.assertEqual(states["景区一张"], "已退")
        shuttle = next(p for p in view["pending_confirmations"] if "接送" in p["question"])
        self.assertEqual(shuttle["confirm_with"], ["host", "park", "sale"])

    def test_trace_links_difference_to_version_and_voucher(self):
        view = trace_view(self.ledger, self.p1)
        versions = {r["record"]: r for r in view["rule_versions"]}
        self.assertEqual(versions["r02"]["supplement_of"], ["r01"])
        self.assertIn("满200减50", versions["r01"]["text"])
        diff = next(d for d in view["differences"] if "门店承担" in d["topic"])
        self.assertEqual(diff["status"], "待核")
        for record_id in diff["evidence"]:
            self.assertIn(record_id, view["evidence_texts"])
        clawback = next(s for s in view["subsidies"] if s["status"].startswith("待追收"))
        self.assertEqual(clawback["voucher"], "r06")
        self.assertIn("r02", clawback["clause"])
        self.assertTrue(view["disputed_pending"])

    def test_settle_view_merchant_positions(self):
        view = settle_view(self.p1)
        self.assertEqual(view["merchants"]["host"]["outstanding_clawback"], 28)
        self.assertEqual(view["merchants"]["host"]["final_subsidy"], 8)
        self.assertEqual(view["merchants"]["park"]["returned_subsidy"], 12)


class CliTests(unittest.TestCase):
    def test_trace_command_outputs_json(self):
        process = subprocess.run(
            [sys.executable, "-m", "voucher", str(PACKAGE), "trace", "P1"],
            check=True, capture_output=True, text=True, encoding="utf-8",
            cwd=ROOT,
        )
        result = json.loads(process.stdout)
        self.assertEqual(result["order"], "P1")
        self.assertEqual(result["payment_record"], "r05")

    def test_orders_command_lists_both_orders(self):
        process = subprocess.run(
            [sys.executable, "-m", "voucher", str(PACKAGE), "orders"],
            check=True, capture_output=True, text=True, encoding="utf-8",
            cwd=ROOT,
        )
        keys = {item["order"] for item in json.loads(process.stdout)}
        self.assertEqual(keys, {"P1", "P2"})


if __name__ == "__main__":
    unittest.main()
