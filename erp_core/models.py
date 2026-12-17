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


class EmployeeHistory(BaseModel):
    employee_id: str
    by_month: list[MonthlySpend]


class ApproverStats(BaseModel):
    approver_id: str
    approved_count: int
    rejected_count: int
    reject_rate: float


class AttendeeRecord(BaseModel):
    item_id: str
    employee_id: str
    date: str
    merchant: str
    amount: float
