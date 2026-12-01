"""券规则、套餐承诺与结算追查的数据结构。

所有结构都保留来件编号与原文, 使结算员可以从差额追回到
券版本、费用原文和核销凭证; 无法确认的内容显式标为待核,
不做静默推断。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
from enum import Enum


class ScopeStatus(str, Enum):
    """适用范围或说法的确认状态。"""

    CONFIRMED = "confirmed"
    PENDING = "pending"  # 待核


class SubsidyKind(str, Enum):
    """补贴资金来源。"""

    ACTIVITY = "activity"  # 活动承担
    STORE = "store"  # 门店承担(活动券内份额)
    SELF_FUNDED = "self_funded"  # 商户自担(不自动占用活动补贴)


class SubsidyStatus(str, Enum):
    """补贴份额在结算中的状态。"""

    SETTLED = "settled"  # 已结算
    RETURNED = "returned"  # 服务撤销, 由该商户归还
    CLAWED_BACK = "clawed_back"  # 退款跌破门槛, 按条款追收
    RETAINED = "retained"  # 条款明确不追收的已用份额
    PENDING = "pending"  # 待核


# 费用类别关键词, 顺序即优先级。自然语言费用名先归入类别,
# 再按类别套用条款(如“接驳费排除”覆盖“接送另扣”等同义写法)。
CATEGORY_KEYWORDS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("transport", ("接驳", "接送", "交通")),
    ("ticket", ("门票", "联票", "景区", "票")),
    ("lodging", ("住宿", "两晚", "房价", "晚", "房")),
    ("breakfast", ("早餐", "早饭")),
)

CATEGORY_LABELS = {
    "transport": "交通接驳",
    "ticket": "景区门票",
    "lodging": "住宿",
    "breakfast": "早餐",
    "other": "其他",
}


def categorize(label: str) -> str:
    """按关键词把费用名称归入类别; 无法归类的记为 other。"""
    for category, keywords in CATEGORY_KEYWORDS:
        if any(keyword in label for keyword in keywords):
            return category
    return "other"


@dataclass
class Record:
    """来件信封与原文。"""

    id: str
    kind: str
    namespace: str
    received_order: int
    title: str
    text: str
    references: list[str]


# ---------- 规则 ----------


@dataclass
class Threshold:
    """满减门槛, 只对可计价费用生效。"""

    minimum: Decimal
    discount: Decimal
    unit: str = "元"


@dataclass
class Exclusion:
    """门槛计价中的排除费用(适用范围内的例外)。"""

    fee: str  # 如 接驳费
    within: str  # 如 联票
    text: str  # 原文分句


@dataclass
class FundingShare:
    """活动资金的承担方与金额。"""

    party: str  # 活动 / 门店
    amount: Decimal


@dataclass
class ClawbackClause:
    """退款导致计价额跌破门槛时的追收条款。"""

    trigger_below: Decimal | None
    target: str  # 追收对象, 如 活动承担部分
    method: str  # 追收方式, 如 各商户所得份额
    text: str


@dataclass
class NoClawbackClause:
    """不追收条款。"""

    item: str  # 如 商户自担的早餐券折价
    scope: str  # 如 已用份额
    text: str


@dataclass
class Rule:
    """结构化后的券规则; 未识别的分句保留在 unparsed。"""

    record_id: str
    namespace: str
    title: str
    text: str
    received_order: int
    supplement_of: list[str] = field(default_factory=list)  # 上下级: 补充/例外指向的规则
    thresholds: list[Threshold] = field(default_factory=list)
    scope_clauses: list[str] = field(default_factory=list)
    exclusions: list[Exclusion] = field(default_factory=list)
    funding: list[FundingShare] = field(default_factory=list)
    stacking: list[str] = field(default_factory=list)
    clawbacks: list[ClawbackClause] = field(default_factory=list)
    no_clawbacks: list[NoClawbackClause] = field(default_factory=list)
    unparsed: list[str] = field(default_factory=list)


# ---------- 套餐与承诺 ----------


@dataclass
class OfferItem:
    """套餐内项目; optional 的可另购项目不计入套餐原价。"""

    label: str
    price: Decimal | None
    optional: bool
    category: str
    text: str


@dataclass
class Commitment:
    """商户自担承诺; 不自动占用活动补贴。"""

    text: str
    amount: Decimal | None
    target: str  # 作用费用, 如 早餐 / 接驳
    condition: str | None = None  # 如 周末
    merchant_hint: str | None = None  # 如 环道
    self_funded: bool = True
    occupies_activity_subsidy: bool = False
    scope_status: ScopeStatus = ScopeStatus.CONFIRMED
    scope_issues: list[str] = field(default_factory=list)


@dataclass
class Offer:
    """结构化后的套餐说明或商户承诺。"""

    record_id: str
    namespace: str
    title: str
    text: str
    received_order: int
    references: list[str]
    merchant_token: str | None = None  # 套餐门店名, 如 灯湾
    items: list[OfferItem] = field(default_factory=list)
    commitments: list[Commitment] = field(default_factory=list)
    has_shared_items: bool = False  # 含跨商户分账项目
    notes: list[str] = field(default_factory=list)
    unparsed: list[str] = field(default_factory=list)


# ---------- 支付单 ----------


@dataclass
class PaymentItem:
    label: str
    amount: Decimal | None
    category: str
    separate: bool = False  # 另扣项目, 不计入合记
    text: str = ""


@dataclass
class Claim:
    """账单中尚无依据的说法, 待核。"""

    text: str
    missing_evidence: list[str]
    status: ScopeStatus = ScopeStatus.PENDING


@dataclass
class Payment:
    record_id: str
    namespace: str
    title: str
    text: str
    received_order: int
    references: list[str]
    order_key: str
    coupon_used: bool = False
    items: list[PaymentItem] = field(default_factory=list)
    group_total: Decimal | None = None  # 合记金额
    claims: list[Claim] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    unparsed: list[str] = field(default_factory=list)


# ---------- 核销凭证 ----------


@dataclass
class RedemptionFee:
    label: str
    amount: Decimal
    category: str
    text: str


@dataclass
class RedemptionSubsidy:
    kind: SubsidyKind
    label: str
    amount: Decimal
    settled: bool
    text: str


@dataclass
class Redemption:
    record_id: str
    namespace: str
    title: str
    text: str
    received_order: int
    references: list[str]
    payment_id: str | None = None
    fees: list[RedemptionFee] = field(default_factory=list)
    subsidies: list[RedemptionSubsidy] = field(default_factory=list)
    used_items: list[str] = field(default_factory=list)  # 已使用
    unredeemed_items: list[str] = field(default_factory=list)  # 未核销
    attribution: str | None = None  # 归属仅X
    notes: list[str] = field(default_factory=list)
    unparsed: list[str] = field(default_factory=list)


# ---------- 退款 ----------


@dataclass
class RevokedItem:
    label: str
    amount: Decimal | None
    category: str


@dataclass
class Refund:
    record_id: str
    namespace: str
    title: str
    text: str
    received_order: int
    references: list[str]
    payment_id: str | None = None
    voucher_ids: list[str] = field(default_factory=list)
    revoked: list[RevokedItem] = field(default_factory=list)
    kept: list[str] = field(default_factory=list)
    unparsed: list[str] = field(default_factory=list)


# ---------- 结算结果 ----------


@dataclass
class FeeLine:
    """订单内一项费用的认定结果。"""

    label: str
    category: str
    merchant: str | None
    list_price: Decimal | None
    actual: Decimal | None
    billable: bool  # 是否计入门槛计价额
    excluded_reason: str | None
    state: str  # active / revoked / kept
    redeemed: bool = False  # 已有核销凭证
    evidence: list[str] = field(default_factory=list)
    confirm_with: list[str] = field(default_factory=list)  # 可确认该费用的 namespace


@dataclass
class SubsidyLine:
    """一笔补贴份额及其结算状态。"""

    merchant: str
    kind: SubsidyKind
    label: str
    amount: Decimal
    voucher: str  # 核销凭证编号
    voucher_text: str
    status: SubsidyStatus
    clause: str | None = None  # 状态依据的条款原文


@dataclass
class Difference:
    """条款预期与凭证记录之间的差额, 供结算员追索。"""

    topic: str
    expected: Decimal | None
    recorded: Decimal | None
    difference: Decimal | None
    status: ScopeStatus
    evidence: list[str]
    note: str


@dataclass
class PendingItem:
    """待核事项: 缺哪项证据、谁能确认。"""

    question: str
    missing_evidence: list[str]
    confirm_with: list[str]
    records: list[str]
    status: str = "pending"


@dataclass
class RefundEffect:
    """一笔退款对订单的影响。"""

    refund_record: str
    revoked_label: str
    amount: Decimal | None
    merchant: str | None
    threshold_broken: bool
    billable_after: Decimal
    text: str


@dataclass
class OrderSettlement:
    """一笔订单的完整认定结果。"""

    order_key: str
    payment_record: str
    coupon_used: bool
    billable_total: Decimal
    threshold: Threshold | None
    threshold_source: str | None
    threshold_met: bool
    fee_lines: list[FeeLine] = field(default_factory=list)
    subsidies: list[SubsidyLine] = field(default_factory=list)
    refund_effects: list[RefundEffect] = field(default_factory=list)
    differences: list[Difference] = field(default_factory=list)
    pending: list[PendingItem] = field(default_factory=list)
    rule_versions: list[Rule] = field(default_factory=list)
    timeline_notes: list[str] = field(default_factory=list)
    stacking_notes: list[str] = field(default_factory=list)
