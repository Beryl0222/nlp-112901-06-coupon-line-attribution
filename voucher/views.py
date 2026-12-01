"""柜员与结算员视图。

柜员视图回答: 这笔订单还有哪些权益、不明费用找谁确认。
结算视图回答: 差额能追到哪个券版本、哪句费用原文、哪张核销凭证,
以及有争议的份额是否仍在等待核对。
"""

from __future__ import annotations

from decimal import Decimal

from .ledger import Ledger
from .model import (
    CATEGORY_LABELS,
    OrderSettlement,
    ScopeStatus,
    SubsidyKind,
    SubsidyStatus,
)

KIND_LABELS = {
    SubsidyKind.ACTIVITY: "活动承担",
    SubsidyKind.STORE: "门店承担",
    SubsidyKind.SELF_FUNDED: "商户自担",
}

STATUS_LABELS = {
    SubsidyStatus.SETTLED: "已结算",
    SubsidyStatus.RETURNED: "已归还(服务撤销)",
    SubsidyStatus.CLAWED_BACK: "待追收(退款跌破门槛)",
    SubsidyStatus.RETAINED: "保留(条款不追收)",
    SubsidyStatus.PENDING: "待核",
}

STATE_LABELS = {
    "active": "有效",
    "completed": "已完成",
    "revoked": "已退",
    "kept": "保留",
}

SCOPE_LABELS = {
    ScopeStatus.CONFIRMED: "已确认",
    ScopeStatus.PENDING: "待核",
}


def money(value: Decimal | None):
    if value is None:
        return None
    return int(value) if value == value.to_integral_value() else float(value)


def _line_state(line, settlement: OrderSettlement) -> str:
    if line.state in ("revoked", "kept"):
        return line.state
    if line.redeemed:
        return "completed"
    return "active"


def _pending_dict(item) -> dict:
    return {
        "question": item.question,
        "status": "待核",
        "missing_evidence": item.missing_evidence,
        "confirm_with": item.confirm_with,
        "records": item.records,
    }


def _subsidy_dict(s) -> dict:
    return {
        "merchant": s.merchant,
        "kind": KIND_LABELS[s.kind],
        "label": s.label,
        "amount": money(s.amount),
        "status": STATUS_LABELS[s.status],
        "voucher": s.voucher,
        "voucher_text": s.voucher_text,
        "clause": s.clause,
    }


def _difference_dict(d) -> dict:
    return {
        "topic": d.topic,
        "expected": money(d.expected),
        "recorded": money(d.recorded),
        "difference": money(d.difference),
        "status": SCOPE_LABELS[d.status],
        "evidence": d.evidence,
        "note": d.note,
    }


def _fee_line_dict(line, settlement: OrderSettlement) -> dict:
    state = _line_state(line, settlement)
    return {
        "label": line.label,
        "category": CATEGORY_LABELS.get(line.category, line.category),
        "merchant": line.merchant,
        "list_price": money(line.list_price),
        "actual": money(line.actual),
        "billable": line.billable,
        "excluded_reason": line.excluded_reason,
        "state": STATE_LABELS[state],
        "evidence": line.evidence,
        "confirm_with": line.confirm_with,
    }


# ---------- 总览视图 ----------


def rules_view(ledger: Ledger) -> list[dict]:
    view = []
    for rule in ledger.rules:
        view.append(
            {
                "record": rule.record_id,
                "title": rule.title,
                "namespace": rule.namespace,
                "supplement_of": rule.supplement_of,
                "thresholds": [
                    {"minimum": money(t.minimum), "discount": money(t.discount), "unit": t.unit}
                    for t in rule.thresholds
                ],
                "scope_clauses": rule.scope_clauses,
                "exclusions": [
                    {"fee": e.fee, "within": e.within, "text": e.text} for e in rule.exclusions
                ],
                "funding": [
                    {"party": f.party, "amount": money(f.amount)} for f in rule.funding
                ],
                "stacking": rule.stacking,
                "clawbacks": [
                    {
                        "trigger_below": money(c.trigger_below),
                        "target": c.target,
                        "method": c.method,
                        "text": c.text,
                    }
                    for c in rule.clawbacks
                ],
                "no_clawbacks": [
                    {"item": n.item, "scope": n.scope, "text": n.text} for n in rule.no_clawbacks
                ],
                "unparsed": rule.unparsed,
                "text": rule.text,
            }
        )
    return view


def offers_view(ledger: Ledger) -> list[dict]:
    view = []
    for offer in ledger.offers:
        view.append(
            {
                "record": offer.record_id,
                "title": offer.title,
                "namespace": offer.namespace,
                "merchant_token": offer.merchant_token,
                "items": [
                    {
                        "label": i.label,
                        "price": money(i.price),
                        "optional": i.optional,
                        "category": CATEGORY_LABELS.get(i.category, i.category),
                        "text": i.text,
                    }
                    for i in offer.items
                ],
                "commitments": [
                    {
                        "text": c.text,
                        "amount": money(c.amount),
                        "target": c.target,
                        "condition": c.condition,
                        "self_funded": c.self_funded,
                        "occupies_activity_subsidy": c.occupies_activity_subsidy,
                        "scope_status": SCOPE_LABELS[c.scope_status],
                        "scope_issues": c.scope_issues,
                    }
                    for c in offer.commitments
                ],
                "has_shared_items": offer.has_shared_items,
                "notes": offer.notes,
                "unparsed": offer.unparsed,
                "text": offer.text,
            }
        )
    return view


def orders_view(ledger: Ledger) -> list[dict]:
    view = []
    for key, payment in ledger.payments.items():
        settlement = ledger.settle(key)
        view.append(
            {
                "order": key,
                "payment_record": payment.record_id,
                "title": payment.title,
                "coupon_used": payment.coupon_used,
                "billable_total": money(settlement.billable_total),
                "merchants": sorted(
                    {line.merchant for line in settlement.fee_lines if line.merchant}
                ),
                "pending_count": len(settlement.pending)
                + sum(1 for d in settlement.differences if d.status == ScopeStatus.PENDING),
            }
        )
    return view


# ---------- 结算视图 ----------


def settle_view(settlement: OrderSettlement) -> dict:
    merchants: dict[str, dict] = {}
    for line in settlement.fee_lines:
        if line.merchant is None:
            continue
        entry = merchants.setdefault(
            line.merchant,
            {"fees": [], "subsidies": [], "final_subsidy": 0, "outstanding_clawback": 0, "returned_subsidy": 0},
        )
        entry["fees"].append(_fee_line_dict(line, settlement))
    for s in settlement.subsidies:
        entry = merchants.setdefault(
            s.merchant,
            {"fees": [], "subsidies": [], "final_subsidy": 0, "outstanding_clawback": 0, "returned_subsidy": 0},
        )
        entry["subsidies"].append(_subsidy_dict(s))
        if s.status in (SubsidyStatus.SETTLED, SubsidyStatus.RETAINED):
            entry["final_subsidy"] += money(s.amount)
        elif s.status == SubsidyStatus.CLAWED_BACK:
            entry["outstanding_clawback"] += money(s.amount)
        elif s.status == SubsidyStatus.RETURNED:
            entry["returned_subsidy"] += money(s.amount)
    return {
        "order": settlement.order_key,
        "payment_record": settlement.payment_record,
        "coupon_used": settlement.coupon_used,
        "billable_total": money(settlement.billable_total),
        "threshold": {
            "minimum": money(settlement.threshold.minimum),
            "discount": money(settlement.threshold.discount),
            "unit": settlement.threshold.unit,
            "met": settlement.threshold_met,
            "source": settlement.threshold_source,
        }
        if settlement.threshold
        else None,
        "fee_lines": [_fee_line_dict(line, settlement) for line in settlement.fee_lines],
        "merchants": merchants,
        "refund_effects": [
            {
                "refund_record": e.refund_record,
                "revoked": e.revoked_label,
                "amount": money(e.amount),
                "merchant": e.merchant,
                "threshold_broken": e.threshold_broken,
                "billable_after": money(e.billable_after),
                "text": e.text,
            }
            for e in settlement.refund_effects
        ],
        "differences": [_difference_dict(d) for d in settlement.differences],
        "pending": [_pending_dict(p) for p in settlement.pending],
        "timeline_notes": settlement.timeline_notes,
        "stacking_notes": settlement.stacking_notes,
    }


# ---------- 柜员视图 ----------


def teller_view(settlement: OrderSettlement) -> dict:
    benefits = []
    for line in settlement.fee_lines:
        state = _line_state(line, settlement)
        note = None
        if not line.billable:
            note = f"不计入券计价({line.excluded_reason})"
        benefits.append(
            {
                "item": line.label,
                "category": CATEGORY_LABELS.get(line.category, line.category),
                "merchant": line.merchant,
                "state": STATE_LABELS[state],
                "amount": money(line.actual if line.actual is not None else line.list_price),
                "note": note,
                "evidence": line.evidence,
            }
        )
    for s in settlement.subsidies:
        benefits.append(
            {
                "item": f"{s.label}({KIND_LABELS[s.kind]}{money(s.amount)})",
                "category": "补贴",
                "merchant": s.merchant,
                "state": STATUS_LABELS[s.status],
                "amount": money(s.amount),
                "note": s.clause,
                "evidence": [s.voucher],
            }
        )
    remaining = [
        b["item"]
        for b in benefits
        if b["state"] in (STATE_LABELS["active"], STATE_LABELS["kept"])
    ]
    return {
        "order": settlement.order_key,
        "payment_record": settlement.payment_record,
        "coupon_used": settlement.coupon_used,
        "benefits": benefits,
        "remaining_benefits": remaining,
        "pending_confirmations": [_pending_dict(p) for p in settlement.pending],
    }


# ---------- 结算员追索视图 ----------


def trace_view(ledger: Ledger, settlement: OrderSettlement) -> dict:
    evidence_ids = set()
    for line in settlement.fee_lines:
        evidence_ids.update(line.evidence)
    for d in settlement.differences:
        evidence_ids.update(d.evidence)
    for s in settlement.subsidies:
        evidence_ids.add(s.voucher)
    for p in settlement.pending:
        evidence_ids.update(p.records)
    evidence_texts = {
        record_id: ledger.records[record_id].text
        for record_id in sorted(evidence_ids)
        if record_id in ledger.records
    }
    return {
        "order": settlement.order_key,
        "payment_record": settlement.payment_record,
        "rule_versions": [
            {
                "record": rule.record_id,
                "title": rule.title,
                "supplement_of": rule.supplement_of,
                "text": rule.text,
            }
            for rule in settlement.rule_versions
        ],
        "billable_total": money(settlement.billable_total),
        "fee_lines": [_fee_line_dict(line, settlement) for line in settlement.fee_lines],
        "subsidies": [_subsidy_dict(s) for s in settlement.subsidies],
        "differences": [_difference_dict(d) for d in settlement.differences],
        "disputed_pending": [
            _pending_dict(p) for p in settlement.pending if p.status == "pending"
        ],
        "timeline_notes": settlement.timeline_notes,
        "stacking_notes": settlement.stacking_notes,
        "evidence_texts": evidence_texts,
    }
