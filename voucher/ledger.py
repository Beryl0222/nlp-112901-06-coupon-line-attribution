"""订单台账: 依据核销明细与条款认定价款、权益和退款影响。

认定原则:
- 已领券按领取时(以来件接收序衡量)的有效规则与承诺认定;
- 可另购项目不计入套餐原价, 条款排除的费用不计入门槛计价额;
- 商户自担承诺不自动占用活动补贴, 范围未确认的一律待核;
- 同一费用类别只归属一家商户, 两家认领同一类别即记差额待核;
- 任何一项实际费用的补贴不超过自己那份可计价金额;
- 部分退款先辨明撤销的服务由哪家归还, 再按条款复核满额门槛。
"""

from __future__ import annotations

import json
from decimal import Decimal
from pathlib import Path

from .model import (
    CATEGORY_KEYWORDS,
    Difference,
    FeeLine,
    OrderSettlement,
    PendingItem,
    Record,
    RefundEffect,
    Rule,
    ScopeStatus,
    SubsidyKind,
    SubsidyStatus,
    SubsidyLine,
    Threshold,
    categorize,
)
from .parsing import (
    parse_offers,
    parse_payment,
    parse_redemption,
    parse_refund,
    parse_rules,
)

# 条款承担方 → 核对时使用的核销记录类别
_PARTY_PROBE = {
    "活动": SubsidyKind.ACTIVITY,
    "平台": SubsidyKind.ACTIVITY,
    "门店": SubsidyKind.SELF_FUNDED,
    "商户": SubsidyKind.SELF_FUNDED,
}


def load_records(path: str | Path) -> list[Record]:
    """读取资料包, 保留原始文本和信封字段。"""
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    return [Record(**item) for item in data["records"]]


class Ledger:
    """把一个资料包汇总成可结算、可追索的台账。"""

    def __init__(self, records: list[Record]):
        self.records = {r.id: r for r in records}
        self.rules = parse_rules(records)
        self.offers = parse_offers(records)
        self.offers_by_id = {o.record_id: o for o in self.offers}
        self.payments: dict[str, object] = {}
        for record in records:
            if record.kind == "payment":
                payment = parse_payment(record)
                self.payments[payment.order_key] = payment
        self.redemptions = []
        for record in records:
            if record.kind == "redemption":
                redemption = parse_redemption(record)
                redemption.payment_id = next(
                    (ref for ref in record.references if self.records[ref].kind == "payment"), None
                )
                self.redemptions.append(redemption)
        self.refunds = []
        for record in records:
            if record.kind == "refund":
                refund = parse_refund(record)
                refund.payment_id = next(
                    (ref for ref in record.references if self.records[ref].kind == "payment"), None
                )
                refund.voucher_ids = [
                    ref for ref in record.references if self.records[ref].kind == "redemption"
                ]
                self.refunds.append(refund)

    @classmethod
    def from_package(cls, path: str | Path) -> "Ledger":
        return cls(load_records(path))

    def order_keys(self) -> list[str]:
        return list(self.payments)

    # ---------- 内部工具 ----------

    @staticmethod
    def _find_line(fee_lines: list[FeeLine], category: str, namespace: str | None) -> FeeLine | None:
        candidates = [line for line in fee_lines if line.category == category]
        if namespace is not None:
            for line in candidates:
                if line.merchant == namespace:
                    return line
        for line in candidates:
            if line.merchant is None:
                return line
        return candidates[0] if candidates else None

    def _related_record_ids(self, payment) -> list[str]:
        """与订单相关的全部来件编号(账单、引用、核销、退款、承诺链)。"""
        ids = {payment.record_id, *payment.references}
        offer_ids = {ref for ref in payment.references if ref in self.offers_by_id}
        for offer in self.offers:
            if set(offer.references) & offer_ids:
                ids.add(offer.record_id)
        for redemption in self.redemptions:
            if redemption.payment_id == payment.record_id:
                ids.add(redemption.record_id)
        for refund in self.refunds:
            if refund.payment_id == payment.record_id:
                ids.add(refund.record_id)
        return sorted(ids)

    def _confirm_candidates(self, category: str, record_ids: list[str]) -> list[str]:
        """哪些来件方在原文里谈到这类费用, 柜员可向其确认。"""
        keywords = dict(CATEGORY_KEYWORDS).get(category, ())
        found = []
        for record_id in record_ids:
            record = self.records[record_id]
            if any(keyword in record.text for keyword in keywords):
                found.append(record.namespace)
        return sorted(set(found))

    # ---------- 结算 ----------

    def settle(self, order_key: str) -> OrderSettlement:
        if order_key not in self.payments:
            raise KeyError(f"包内没有订单 {order_key}")
        payment = self.payments[order_key]
        related_ids = self._related_record_ids(payment)

        # 领取时有效的规则与承诺(按接收序衡量)
        rules = [r for r in self.rules if r.received_order <= payment.received_order]
        offers = [self.offers_by_id[ref] for ref in payment.references if ref in self.offers_by_id]
        offer_ids = {o.record_id for o in offers}
        timeline_notes: list[str] = []
        candidate_offers = []
        for offer in self.offers:
            if offer.record_id in offer_ids or not (set(offer.references) & offer_ids):
                continue
            if offer.received_order <= payment.received_order:
                candidate_offers.append(offer)
            else:
                timeline_notes.append(
                    f"来件{offer.record_id}《{offer.title}》在订单领取后补录,"
                    f"已领券按领取时的有效承诺衡量, 本单不适用"
                )

        # 条款排除的费用类别(如 联票中接驳费排除)
        excluded_categories: dict[str, list[str]] = {}
        for rule in rules:
            for exclusion in rule.exclusions:
                excluded_categories.setdefault(categorize(exclusion.fee), []).append(
                    f"{rule.record_id}: {exclusion.text}"
                )

        # 费用行: 先按支付单, 再补套餐标价, 最后落核销实收
        fee_lines: list[FeeLine] = []
        for item in payment.items:
            reasons = []
            if item.separate:
                reasons.append(f"{payment.record_id}: 支付单标注另扣")
            reasons += excluded_categories.get(item.category, [])
            fee_lines.append(
                FeeLine(
                    label=item.label,
                    category=item.category,
                    merchant=None,
                    list_price=None,
                    actual=item.amount,
                    billable=not reasons,
                    excluded_reason="；".join(reasons) or None,
                    state="active",
                    evidence=[payment.record_id],
                )
            )
        for offer in offers:
            for offer_item in offer.items:
                line = self._find_line(fee_lines, offer_item.category, None)
                if line is None:
                    if offer_item.optional:
                        continue  # 可另购项目未购买, 不计入原价
                    line = FeeLine(
                        label=offer_item.label,
                        category=offer_item.category,
                        merchant=None,
                        list_price=None,
                        actual=None,
                        billable=offer_item.category not in excluded_categories,
                        excluded_reason=None,
                        state="active",
                        evidence=[],
                    )
                    fee_lines.append(line)
                line.list_price = offer_item.price
                if offer.record_id not in line.evidence:
                    line.evidence.append(offer.record_id)

        differences: list[Difference] = []
        redemptions = [r for r in self.redemptions if r.payment_id == payment.record_id]
        for redemption in redemptions:
            for fee in redemption.fees:
                line = self._find_line(fee_lines, fee.category, redemption.namespace)
                if line is not None and line.merchant not in (None, redemption.namespace):
                    # 共用项目被两家重复认领
                    differences.append(
                        Difference(
                            topic=f"共用项目重复认领: {line.label}",
                            expected=None,
                            recorded=None,
                            difference=None,
                            status=ScopeStatus.PENDING,
                            evidence=sorted(set(line.evidence) | {redemption.record_id}),
                            note=f"{line.merchant}与{redemption.namespace}认领同一费用类别, 需核对分账",
                        )
                    )
                    continue
                if line is None:
                    line = FeeLine(
                        label=fee.label,
                        category=fee.category,
                        merchant=None,
                        list_price=None,
                        actual=None,
                        billable=fee.category not in excluded_categories,
                        excluded_reason=None,
                        state="active",
                        evidence=[],
                    )
                    fee_lines.append(line)
                line.merchant = redemption.namespace
                line.actual = fee.amount
                line.redeemed = True
                if redemption.record_id not in line.evidence:
                    line.evidence.append(redemption.record_id)

        subsidies: list[SubsidyLine] = []
        for redemption in redemptions:
            for sub in redemption.subsidies:
                subsidies.append(
                    SubsidyLine(
                        merchant=redemption.namespace,
                        kind=sub.kind,
                        label=sub.label,
                        amount=sub.amount,
                        voucher=redemption.record_id,
                        voucher_text=redemption.text,
                        status=SubsidyStatus.SETTLED if sub.settled else SubsidyStatus.PENDING,
                    )
                )

        # 门槛计价额: 支付单有合记按合记, 否则按可计价费用行求和
        if payment.group_total is not None:
            billable = payment.group_total
        else:
            billable = sum(
                (line.actual or line.list_price or Decimal(0)) for line in fee_lines if line.billable
            )
        threshold: Threshold | None = None
        threshold_source: str | None = None
        for rule in rules:
            if rule.thresholds:
                threshold, threshold_source = rule.thresholds[0], rule.record_id
                break
        threshold_met = threshold is not None and billable >= threshold.minimum

        # 条款承担份额 对 核销记录
        if payment.coupon_used and threshold_met:
            for rule in rules:
                for share in rule.funding:
                    probe = _PARTY_PROBE.get(share.party, SubsidyKind.ACTIVITY)
                    recorded = sum((s.amount for s in subsidies if s.kind == probe), Decimal(0))
                    if recorded != share.amount:
                        differences.append(
                            Difference(
                                topic=f"{share.party}承担份额核对",
                                expected=share.amount,
                                recorded=recorded,
                                difference=share.amount - recorded,
                                status=ScopeStatus.PENDING,
                                evidence=[rule.record_id]
                                + sorted({s.voucher for s in subsidies if s.kind == probe}),
                                note="门店承担份额以商户自担记录核对, 差额待门店确认"
                                if probe == SubsidyKind.SELF_FUNDED
                                else "活动承担份额与核销记录不一致",
                            )
                        )

        # 支付合计 对 套餐标价
        list_sum = sum(
            (line.list_price for line in fee_lines if line.billable and line.list_price is not None),
            Decimal(0),
        )
        if payment.group_total is not None and list_sum and list_sum != payment.group_total:
            differences.append(
                Difference(
                    topic="支付合计与套餐标价差异",
                    expected=list_sum,
                    recorded=payment.group_total,
                    difference=payment.group_total - list_sum,
                    status=ScopeStatus.PENDING,
                    evidence=sorted(offer_ids | {payment.record_id}),
                    note="账单合计与套餐标价不一致, 需收银确认计价口径",
                )
            )

        # 逐项 标价 对 实收, 补贴记录可解释的部分先行扣除
        for line in fee_lines:
            if not (line.billable and line.list_price is not None and line.actual is not None):
                continue
            if line.list_price == line.actual:
                continue
            merchant_subsidies = [s for s in subsidies if s.merchant == line.merchant]
            covered = sum((s.amount for s in merchant_subsidies), Decimal(0))
            gap = line.list_price - line.actual - covered
            if gap > 0:
                note = f"补贴记录合计{covered}, 仍有{gap}无凭证解释"
            elif gap < 0:
                note = f"实收较标价多{-gap}, 需商户确认构成"
            else:
                note = "差额已由补贴记录覆盖"
            differences.append(
                Difference(
                    topic=f"{line.label}标价与实收差异",
                    expected=line.list_price,
                    recorded=line.actual,
                    difference=line.list_price - line.actual,
                    status=ScopeStatus.PENDING if gap else ScopeStatus.CONFIRMED,
                    evidence=list(dict.fromkeys(line.evidence + [s.voucher for s in merchant_subsidies])),
                    note=note,
                )
            )

        # 补贴上限: 任何一项实际费用的补贴不超过自己那份可计价金额
        merchants = sorted(
            {line.merchant for line in fee_lines if line.merchant}
            | {s.merchant for s in subsidies}
        )
        for merchant in merchants:
            fee_total = sum(
                (line.actual or line.list_price or Decimal(0))
                for line in fee_lines
                if line.merchant == merchant and line.billable
            )
            subsidy_total = sum((s.amount for s in subsidies if s.merchant == merchant), Decimal(0))
            if subsidy_total > fee_total:
                differences.append(
                    Difference(
                        topic=f"{merchant}补贴超过可计价金额",
                        expected=fee_total,
                        recorded=subsidy_total,
                        difference=subsidy_total - fee_total,
                        status=ScopeStatus.PENDING,
                        evidence=[s.voucher for s in subsidies if s.merchant == merchant],
                        note="任何一项实际费用的补贴不能超过自己那份可计价金额",
                    )
                )

        # 退款: 先辨明撤销的服务由哪家归还, 再复核满额门槛
        refund_effects: list[RefundEffect] = []
        billable_after = billable
        payment_refunds = [r for r in self.refunds if r.payment_id == payment.record_id]
        for refund in payment_refunds:
            for revoked in refund.revoked:
                line = self._find_line(fee_lines, revoked.category, None)
                merchant = line.merchant if line else None
                if line is not None:
                    line.state = "revoked"
                for s in subsidies:
                    if (
                        s.merchant == merchant
                        and s.kind == SubsidyKind.ACTIVITY
                        and s.status == SubsidyStatus.SETTLED
                        and s.voucher in refund.voucher_ids
                    ):
                        s.status = SubsidyStatus.RETURNED
                        s.clause = f"{refund.record_id}: {refund.text}"
                billable_after -= revoked.amount or Decimal(0)
                broken = (
                    threshold is not None
                    and billable >= threshold.minimum
                    and billable_after < threshold.minimum
                )
                if broken:
                    for rule in rules:
                        for clause in rule.clawbacks:
                            if clause.trigger_below is not None and billable_after < clause.trigger_below:
                                for s in subsidies:
                                    if s.kind == SubsidyKind.ACTIVITY and s.status == SubsidyStatus.SETTLED:
                                        s.status = SubsidyStatus.CLAWED_BACK
                                        s.clause = f"{rule.record_id}: {clause.text}"
                refund_effects.append(
                    RefundEffect(
                        refund_record=refund.record_id,
                        revoked_label=revoked.label,
                        amount=revoked.amount,
                        merchant=merchant,
                        threshold_broken=broken,
                        billable_after=billable_after,
                        text=refund.text,
                    )
                )
            for kept in refund.kept:
                line = self._find_line(fee_lines, categorize(kept), None)
                if line is not None:
                    line.state = "kept"

        # 不追收条款: 已用的自担份额保留
        for rule in rules:
            for no_clawback in rule.no_clawbacks:
                for s in subsidies:
                    if s.kind != SubsidyKind.SELF_FUNDED or s.label not in no_clawback.item:
                        continue
                    if "已用" in no_clawback.scope:
                        used = any(
                            used_item in s.label or s.label in used_item
                            for redemption in redemptions
                            for used_item in redemption.used_items
                        )
                        if not used:
                            continue
                    s.status = SubsidyStatus.RETAINED
                    s.clause = f"{rule.record_id}: {no_clawback.text}"

        # 待核事项
        pending: list[PendingItem] = []
        merchant_namespaces = sorted(
            {r.namespace for r in redemptions} | {o.namespace for o in offers}
        )
        for claim in payment.claims:
            missing = list(claim.missing_evidence)
            for redemption in redemptions:
                for unredeemed in redemption.unredeemed_items:
                    if unredeemed in claim.text or any(
                        part in claim.text for part in unredeemed.split()
                    ):
                        missing.append(
                            f"{redemption.record_id}记载「{unredeemed}未核销」, 仍缺{claim.missing_evidence[0]}"
                        )
            pending.append(
                PendingItem(
                    question=f"账单说法待证实: {claim.text}",
                    missing_evidence=missing,
                    confirm_with=merchant_namespaces,
                    records=[payment.record_id] + [r.record_id for r in redemptions],
                )
            )
        for offer in candidate_offers:
            for commitment in offer.commitments:
                if commitment.scope_status != ScopeStatus.PENDING:
                    continue
                missing = list(commitment.scope_issues)
                if not any(commitment.target in line.label for line in fee_lines):
                    missing.append(f"{commitment.target}费用明细(用于核对自担折价上限)")
                pending.append(
                    PendingItem(
                        question=f"承诺「{commitment.text}」适用范围待核",
                        missing_evidence=missing,
                        confirm_with=[offer.namespace],
                        records=[offer.record_id],
                    )
                )
        for offer in offers:
            for commitment in offer.commitments:
                evidenced = any(commitment.target in s.label for s in subsidies) or any(
                    commitment.target in fee.label
                    for redemption in redemptions
                    for fee in redemption.fees
                )
                if not evidenced:
                    pending.append(
                        PendingItem(
                            question=f"优惠「{commitment.text}」是否已适用待核",
                            missing_evidence=[f"{commitment.target}核销或发票记录"],
                            confirm_with=[offer.namespace],
                            records=[offer.record_id]
                            + [r.record_id for r in redemptions if commitment.target in r.text],
                        )
                    )
        for line in fee_lines:
            if line.merchant is None:
                line.confirm_with = self._confirm_candidates(line.category, related_ids)
                pending.append(
                    PendingItem(
                        question=f"费用「{line.label}」的结算归属待确认",
                        missing_evidence=["核销记录"],
                        confirm_with=line.confirm_with,
                        records=line.evidence,
                    )
                )

        stacking_notes = [
            f"{rule.record_id}: {text}" for rule in rules for text in rule.stacking
        ]
        return OrderSettlement(
            order_key=order_key,
            payment_record=payment.record_id,
            coupon_used=payment.coupon_used,
            billable_total=billable,
            threshold=threshold,
            threshold_source=threshold_source,
            threshold_met=threshold_met,
            fee_lines=fee_lines,
            subsidies=subsidies,
            refund_effects=refund_effects,
            differences=differences,
            pending=pending,
            rule_versions=rules,
            timeline_notes=timeline_notes,
            stacking_notes=stacking_notes,
        )
