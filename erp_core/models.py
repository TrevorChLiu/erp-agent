"""查询结果的数据模型，字段见 spec 4.3。金额单位为元。"""

from typing import Literal

from pydantic import BaseModel


class Employee(BaseModel):
    id: str
    name: str
    grade: str
    department: str
    city: str
    manager_id: str | None
    hired_on: str


class Attendee(BaseModel):
    id: str
    name: str
    organization: str
    is_official: bool | None  # None 表示未知


class Receipt(BaseModel):
    merchant: str
    amount: float
    issued_at: str
    invoice_no: str
    origin: str | None = None
    destination: str | None = None


class Item(BaseModel):
    id: str
    report_id: str
    date: str
    day_type: Literal["workday", "weekend", "holiday"]
    category: str
    amount: float
    currency: str
    quantity: int
    payment_method: str
    merchant: str
    city: str
    description: str
    attendees: list[Attendee]
    receipt_id: str | None
    receipt: Receipt | None
    card_transaction_id: str | None


class Report(BaseModel):
    id: str
    employee_id: str
    submitted_at: str
    purpose: str
    status: str
    approver_id: str
    items: list[Item]


class Trip(BaseModel):
    id: str
    employee_id: str
    start_date: str
    end_date: str
    city: str
    purpose: str
    approval_note: str | None
    approved_at: str


class CalendarEvent(BaseModel):
    id: str
    employee_id: str
    date: str
    city: str
    customer: str | None
    title: str


class MonthlySpend(BaseModel):
    month: str
    category: str
    item_count: int
    total_amount: float
    rule_hit_count: int


class EmployeeHistory(BaseModel):
    employee_id: str
    by_month: list[MonthlySpend]


class ApproverStats(BaseModel):
    approver_id: str
    approved_count: int
    rejected_count: int
    reject_rate: float
    over_limit_rate: float
    overall_over_limit_rate: float


class AttendeeRecord(BaseModel):
    item_id: str
    employee_id: str
    date: str
    merchant: str
    amount: float


class Violation(BaseModel):
    item_id: str
    rule: str
    level: Literal["warning", "error"]
    amount: float  # 参与比较的金额：单笔口径为单价（住宿为每晚），合计口径为累计额
    limit: float
    threshold: float  # 被越过的那条线
    policy_ref: str


class ReviewFlag(BaseModel):
    item_id: str
    flag: Literal["official_attendee"]
    policy_ref: str


class RoutingHints(BaseModel):
    context_check: bool
    history_check: bool
    reasons: list[str]


class PolicyCheck(BaseModel):
    report_id: str
    violations: list[Violation]
    duplicates: list[tuple[str, str]]  # (本单条目, 与它相同的最早一条)
    missing_receipts: list[str]
    review_flags: list[ReviewFlag]
    routing_hints: RoutingHints

    def hit_items(self):
        """至少命中一条规则的条目。"""
        return {
            *(violation.item_id for violation in self.violations),
            *(item_id for item_id, _ in self.duplicates),
            *self.missing_receipts,
            *(flag.item_id for flag in self.review_flags),
        }
