"""把来件原文解析为结构化的规则、套餐、账单与凭证。

解析只依据原文里的明确说法: 金额带单位(元/万元/块, 支持中文数字),
规则之间的上下级关系来自来件 references。识别不了的分句进入
unparsed 并在视图中提示人工确认, 不做静默丢弃或猜测。
"""

from __future__ import annotations

import re
from decimal import Decimal

from .model import (
    Claim,
    ClawbackClause,
    Commitment,
    Exclusion,
    FundingShare,
    NoClawbackClause,
    Offer,
    OfferItem,
    Payment,
    PaymentItem,
    Record,
    Redemption,
    RedemptionFee,
    RedemptionSubsidy,
    Refund,
    RevokedItem,
    Rule,
    ScopeStatus,
    SubsidyKind,
    Threshold,
    categorize,
)

_NUM = r"\d+(?:\.\d+)?"
_CN_NUM = r"[零一二两三四五六七八九十百千]+"
_UNIT = r"万元|元|块"

CN_DIGITS = {"零": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}
CN_UNITS = {"十": 10, "百": 100, "千": 1000}

# 承诺里表示适用条件的词
CONDITION_WORDS = ("周末", "节假日", "工作日")
# 不构成门店名的通用词
GENERIC_TOKENS = {"酒店", "景区", "门店", "游客", "平台", "套餐"}


def chinese_to_int(text: str) -> int:
    """把十/二十/三百这类中文数字转成整数。"""
    total = 0
    current = 0
    for ch in text:
        if ch in CN_DIGITS:
            current = CN_DIGITS[ch]
        elif ch in CN_UNITS:
            total += (current or 1) * CN_UNITS[ch]
            current = 0
        else:
            raise ValueError(f"无法识别的中文数字: {text}")
    return total + current


def parse_amount(num: str, unit: str | None) -> Decimal:
    """把数字连同单位换算成元。"""
    value = Decimal(num) if num[0].isdigit() else Decimal(chinese_to_int(num))
    if unit == "万元":
        value *= 10000
    return value


def split_sentences(text: str) -> list[str]:
    return [s.strip() for s in re.split(r"[。；;]", text) if s.strip()]


def split_clauses(sentence: str) -> list[str]:
    return [c.strip() for c in re.split(r"[，,]", sentence) if c.strip()]


# ---------- 规则 ----------

_THRESHOLD_RE = re.compile(rf"满(?P<min>{_NUM})(?P<min_unit>{_UNIT})?减(?P<off>{_NUM})(?P<off_unit>{_UNIT})?")
_EXCLUSION_RE = re.compile(r"(?P<within>联票|套餐|订单|费用|票)中?(?P<fee>[一-鿿]*?(?:费|票))排除")
_FUNDING_RE = re.compile(rf"(?P<party>活动|门店|平台|商户)承担(?P<amt>{_NUM})(?P<unit>{_UNIT})?")
_STACKING_RE = re.compile(r"可与(?P<allows>.+?)叠加")
_TRIGGER_RE = re.compile(rf"跌破(?P<amt>{_NUM})")
_TARGET_RE = re.compile(r"(?P<target>[一-鿿]+?部分)按(?P<method>.+?)收回")
_NO_CLAWBACK_RE = re.compile(r"(?P<item>.+?)不追收(?P<scope>.+)$")
_SCOPE_HINT_RE = re.compile(r"可用|联票|连续\d+晚")


def parse_rule(record: Record, rule_ids: set[str]) -> Rule:
    rule = Rule(
        record_id=record.id,
        namespace=record.namespace,
        title=record.title,
        text=record.text,
        received_order=record.received_order,
        supplement_of=[ref for ref in record.references if ref in rule_ids],
    )
    for sentence in split_sentences(record.text):
        trigger = _TRIGGER_RE.search(sentence)
        if trigger and "收回" in sentence:
            target = _TARGET_RE.search(sentence)
            rule.clawbacks.append(
                ClawbackClause(
                    trigger_below=Decimal(trigger.group("amt")),
                    target=target.group("target") if target else "",
                    method=target.group("method") if target else "",
                    text=sentence,
                )
            )
            continue
        for clause in split_clauses(sentence):
            if m := _THRESHOLD_RE.search(clause):
                rule.thresholds.append(
                    Threshold(
                        minimum=parse_amount(m.group("min"), m.group("min_unit")),
                        discount=parse_amount(m.group("off"), m.group("off_unit")),
                        unit=m.group("off_unit") or m.group("min_unit") or "元",
                    )
                )
            elif m := _EXCLUSION_RE.search(clause):
                rule.exclusions.append(Exclusion(fee=m.group("fee"), within=m.group("within"), text=clause))
            elif m := _FUNDING_RE.fullmatch(clause):
                rule.funding.append(
                    FundingShare(party=m.group("party"), amount=parse_amount(m.group("amt"), m.group("unit")))
                )
            elif _STACKING_RE.search(clause):
                rule.stacking.append(clause)
            elif m := _NO_CLAWBACK_RE.search(clause):
                rule.no_clawbacks.append(
                    NoClawbackClause(item=m.group("item"), scope=m.group("scope"), text=clause)
                )
            elif _SCOPE_HINT_RE.search(clause):
                rule.scope_clauses.append(clause)
            else:
                rule.unparsed.append(clause)
    return rule


def parse_rules(records: list[Record]) -> list[Rule]:
    rule_ids = {r.id for r in records if r.kind == "rule"}
    return [parse_rule(r, rule_ids) for r in records if r.kind == "rule"]


# ---------- 套餐与承诺 ----------

_BASE_ITEM_RE = re.compile(rf"^(?P<label>.+?)，?付(?P<amt>{_NUM})(?P<unit>{_UNIT})?$")
_OPTIONAL_RE = re.compile(rf"可另[加购](?P<amt>{_NUM})(?:元)?(?:预订|购买|加购)?(?P<label>[一-鿿]+)")
_PER_PIECE_RE = re.compile(rf"(?P<label>[一-鿿]+?)每张(?P<amt>{_NUM})(?P<unit>{_UNIT})?")
_GIFT_RE = re.compile(rf"附送(?P<label>[一-鿿]+?)折价(?P<amt>{_NUM})(?P<unit>{_UNIT})?")
_COMMITMENT_RE = re.compile(rf"(?P<who>[一-鿿]+?)自担(?P<what>[一-鿿]+?)再?减(?P<amt>{_NUM}|{_CN_NUM})元?")
_TOKEN_RE = re.compile(r"^(?P<token>[一-鿿]{2,6}?)(?=两晚|\d+晚|套餐|联票|合作票|门票)")


def _merchant_token(label: str) -> str | None:
    m = _TOKEN_RE.match(label)
    if not m:
        return None
    token = m.group("token")
    return None if token in GENERIC_TOKENS else token


def parse_offer(record: Record) -> Offer:
    offer = Offer(
        record_id=record.id,
        namespace=record.namespace,
        title=record.title,
        text=record.text,
        received_order=record.received_order,
        references=list(record.references),
    )
    for sentence in split_sentences(record.text):
        if m := _BASE_ITEM_RE.match(sentence):
            label = m.group("label")
            offer.items.append(
                OfferItem(
                    label=label,
                    price=parse_amount(m.group("amt"), m.group("unit")),
                    optional=False,
                    category=categorize(label),
                    text=sentence,
                )
            )
            offer.merchant_token = offer.merchant_token or _merchant_token(label)
            continue
        consumed = False
        for clause in split_clauses(sentence):
            if m := _OPTIONAL_RE.search(clause):
                label = m.group("label")
                offer.items.append(
                    OfferItem(
                        label=label,
                        price=Decimal(m.group("amt")),
                        optional=True,
                        category=categorize(label),
                        text=clause,
                    )
                )
            elif m := _PER_PIECE_RE.search(clause):
                label = m.group("label")
                offer.items.append(
                    OfferItem(
                        label=label,
                        price=parse_amount(m.group("amt"), m.group("unit")),
                        optional=False,
                        category=categorize(label),
                        text=clause,
                    )
                )
                offer.merchant_token = offer.merchant_token or _merchant_token(label)
            elif m := _GIFT_RE.search(clause):
                offer.commitments.append(
                    Commitment(
                        text=clause,
                        amount=parse_amount(m.group("amt"), m.group("unit")),
                        target=m.group("label"),
                    )
                )
            elif m := _COMMITMENT_RE.search(clause):
                who, what = m.group("who"), m.group("what")
                condition = next((w for w in CONDITION_WORDS if w in what), None)
                target = what.replace(condition, "", 1) if condition else what
                offer.commitments.append(
                    Commitment(
                        text=clause,
                        amount=parse_amount(m.group("amt"), None),
                        target=target,
                        condition=condition,
                        merchant_hint=who.removesuffix("门店") or None,
                    )
                )
            elif "分账" in clause:
                offer.has_shared_items = True
                offer.notes.append(clause)
            elif "见核销单" in clause or "不在" in clause or "范围不变" in clause:
                offer.notes.append(clause)
            else:
                offer.unparsed.append(clause)
            consumed = True
        if not consumed:
            offer.unparsed.append(sentence)
    return offer


def parse_offers(records: list[Record]) -> list[Offer]:
    """解析套餐说明, 并核对承诺的适用范围。

    承诺方与所引套餐门店不一致、或适用条件缺少凭证时, 标为待核;
    自担承诺一律不自动占用活动补贴。
    """
    offers = [parse_offer(r) for r in records if r.kind == "offer"]
    by_id = {o.record_id: o for o in offers}
    for offer in offers:
        referenced_tokens = {
            by_id[ref].merchant_token for ref in offer.references if ref in by_id
        } - {None}
        for commitment in offer.commitments:
            issues: list[str] = []
            if commitment.merchant_hint and referenced_tokens and commitment.merchant_hint not in referenced_tokens:
                issues.append(
                    f"承诺方「{commitment.merchant_hint}」与所引套餐门店「{'/'.join(sorted(referenced_tokens))}」不一致"
                )
            if commitment.condition:
                issues.append(f"适用条件「{commitment.condition}」缺少入住日期等凭证")
            if issues:
                commitment.scope_status = ScopeStatus.PENDING
                commitment.scope_issues = issues
    return offers


# ---------- 支付单 ----------

_GROUP_TOTAL_RE = re.compile(rf"(?P<items>.+?)合记(?P<amt>{_NUM})(?P<unit>{_UNIT})?")
_COUPON_RE = re.compile(r"已用活动券")
_SEPARATE_RE = re.compile(rf"(?P<label>[一-鿿]+?)另扣(?P<amt>{_NUM})(?P<unit>{_UNIT})?")
_SINGLE_RE = re.compile(rf"只买(?P<label>[一-鿿]+?)(?P<amt>{_NUM})(?P<unit>{_UNIT})?")
_CLAIM_RE = re.compile(r"(?P<claim>.+?)的传言(?P<status>尚无|未有|缺少)(?P<missing>[一-鿿]+)")
_ORDER_KEY_RE = re.compile(r"[A-Za-z]+\d+")


def parse_payment(record: Record) -> Payment:
    key_match = _ORDER_KEY_RE.search(record.title) or _ORDER_KEY_RE.search(record.text)
    payment = Payment(
        record_id=record.id,
        namespace=record.namespace,
        title=record.title,
        text=record.text,
        received_order=record.received_order,
        references=list(record.references),
        order_key=key_match.group(0) if key_match else record.id,
        coupon_used=bool(_COUPON_RE.search(record.text)),
    )
    for sentence in split_sentences(record.text):
        for clause in split_clauses(sentence):
            if m := _CLAIM_RE.search(clause):
                payment.claims.append(Claim(text=m.group("claim"), missing_evidence=[m.group("missing")]))
            elif m := _GROUP_TOTAL_RE.search(clause):
                payment.group_total = parse_amount(m.group("amt"), m.group("unit"))
                for label in re.split(r"[和与、+＋]", m.group("items")):
                    label = label.strip()
                    if label:
                        payment.items.append(
                            PaymentItem(label=label, amount=None, category=categorize(label), text=clause)
                        )
            elif m := _SEPARATE_RE.search(clause):
                label = m.group("label")
                payment.items.append(
                    PaymentItem(
                        label=label,
                        amount=parse_amount(m.group("amt"), m.group("unit")),
                        category=categorize(label),
                        separate=True,
                        text=clause,
                    )
                )
            elif m := _SINGLE_RE.search(clause):
                label = m.group("label")
                payment.items.append(
                    PaymentItem(
                        label=label,
                        amount=parse_amount(m.group("amt"), m.group("unit")),
                        category=categorize(label),
                        text=clause,
                    )
                )
            elif _COUPON_RE.search(clause):
                pass
            elif "显示在" in clause:
                payment.notes.append(clause)
            else:
                payment.unparsed.append(clause)
    return payment


# ---------- 核销凭证 ----------

_RECEIVED_RE = re.compile(rf"(?P<label>[一-鿿]+?)实收(?P<amt>{_NUM})")
_FULL_RE = re.compile(rf"(?P<label>[一-鿿]+?)全额(?P<amt>{_NUM})")
_ACTIVITY_RE = re.compile(rf"活动补贴(?P<amt>{_NUM})")
_SELF_RE = re.compile(rf"^自担(?P<label>[一-鿿]+?)(?P<amt>{_NUM})$")
_UNREDEEMED_RE = re.compile(r"(?P<label>[一-鿿]+?)未核销")
_ATTRIBUTION_RE = re.compile(r"归属仅(?P<who>[一-鿿]+)")
_SEPARATE_INVOICE_RE = re.compile(r"(?P<label>[一-鿿]+?)单独开票")
_USED_RE = re.compile(r"(?P<label>[一-鿿]+?)已使用")
_GENERIC_FEE_RE = re.compile(rf"^(?P<label>[一-鿿]{{2,8}}?)(?P<amt>{_NUM})$")


def parse_redemption(record: Record) -> Redemption:
    redemption = Redemption(
        record_id=record.id,
        namespace=record.namespace,
        title=record.title,
        text=record.text,
        received_order=record.received_order,
        references=list(record.references),
    )
    for sentence in split_sentences(record.text):
        settled = "已结算" in sentence
        for clause in split_clauses(sentence):
            if clause == "已结算":
                continue
            if m := _RECEIVED_RE.search(clause):
                label = m.group("label")
                redemption.fees.append(
                    RedemptionFee(label=label, amount=Decimal(m.group("amt")), category=categorize(label), text=clause)
                )
            elif m := _FULL_RE.search(clause):
                label = m.group("label")
                redemption.fees.append(
                    RedemptionFee(label=label, amount=Decimal(m.group("amt")), category=categorize(label), text=clause)
                )
            elif m := _ACTIVITY_RE.search(clause):
                redemption.subsidies.append(
                    RedemptionSubsidy(
                        kind=SubsidyKind.ACTIVITY,
                        label="活动补贴",
                        amount=Decimal(m.group("amt")),
                        settled=settled,
                        text=clause,
                    )
                )
            elif m := _SELF_RE.match(clause):
                redemption.subsidies.append(
                    RedemptionSubsidy(
                        kind=SubsidyKind.SELF_FUNDED,
                        label=m.group("label"),
                        amount=Decimal(m.group("amt")),
                        settled=settled,
                        text=clause,
                    )
                )
            elif m := _UNREDEEMED_RE.search(clause):
                redemption.unredeemed_items.append(m.group("label"))
            elif m := _ATTRIBUTION_RE.search(clause):
                redemption.attribution = m.group("who")
            elif _SEPARATE_INVOICE_RE.search(clause):
                redemption.notes.append(clause)
            elif m := _USED_RE.search(clause):
                redemption.used_items.append(m.group("label"))
            elif m := _GENERIC_FEE_RE.match(clause):
                label = m.group("label")
                redemption.fees.append(
                    RedemptionFee(label=label, amount=Decimal(m.group("amt")), category=categorize(label), text=clause)
                )
            else:
                redemption.unparsed.append(clause)
    return redemption


# ---------- 退款 ----------

_REVOKE_RE = re.compile(rf"只退(?P<label>[一-鿿]+?)(?P<amt>{_NUM})")
_KEEP_RE = re.compile(r"保留(?P<label>[一-鿿]+)")


def parse_refund(record: Record) -> Refund:
    refund = Refund(
        record_id=record.id,
        namespace=record.namespace,
        title=record.title,
        text=record.text,
        received_order=record.received_order,
        references=list(record.references),
    )
    for sentence in split_sentences(record.text):
        for clause in split_clauses(sentence):
            if m := _REVOKE_RE.search(clause):
                label = m.group("label")
                refund.revoked.append(
                    RevokedItem(label=label, amount=Decimal(m.group("amt")), category=categorize(label))
                )
            elif m := _KEEP_RE.search(clause):
                refund.kept.append(m.group("label"))
            else:
                refund.unparsed.append(clause)
    return refund
