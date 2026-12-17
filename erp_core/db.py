"""业务数据查询。

凡是涉及历史的查询都从 Snapshot 走：它代表某张报销单提交那一刻能看到的数据，
时点过滤只写在这里，调用方不能绕过，也不能自己指定时点（spec 4.1）。
"""

import json
import sqlite3
from contextlib import closing
from datetime import date, timedelta
from pathlib import Path

from . import models


class QueryError(Exception):
    """调用方可以理解并处理的错误。"""

    def __init__(self, code, message):
        super().__init__(message)
        self.code, self.message = code, message


def not_found(kind, key):
    return QueryError("NOT_FOUND", f"没有找到{kind} {key}")


def connect(path):
    """只读连接。"""
    con = sqlite3.connect(f"{Path(path).resolve().as_uri()}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    return closing(con)


def get_employee(con, employee_id):
    row = con.execute("SELECT * FROM employee WHERE id = ?", (employee_id,)).fetchone()
    if row is None:
        raise not_found("员工", employee_id)
    return models.Employee(**row)


class Snapshot:
    """以某张报销单的提交时间为当前时点的数据视图。

    费用以所属报销单的提交时间判断是否可见，审批看 acted_at，出差看 approved_at，日历看 date。
    """

    def __init__(self, con, report_id):
        self.con = con
        self.report = con.execute("SELECT * FROM expense_report WHERE id = ?", (report_id,)).fetchone()
        if self.report is None:
            raise not_found("报销单", report_id)
        self.as_of = self.report["submitted_at"]
        self.today = date.fromisoformat(self.as_of[:10])

    def get_report(self):
        rows = self.con.execute(
            """
            SELECT i.*, r.extracted_json, h.kind AS holiday_kind
            FROM expense_item i
            LEFT JOIN receipt r ON r.id = i.receipt_id
            LEFT JOIN holiday h ON h.date = i.date
            WHERE i.report_id = ?
            ORDER BY i.id
            """,
            (self.report["id"],),
        ).fetchall()
        attendees = {row["id"]: [] for row in rows}
        for link in self.con.execute(
            """
            SELECT x.item_id, a.*
            FROM expense_item_attendee x
            JOIN expense_item i ON i.id = x.item_id
            JOIN attendee a ON a.id = x.attendee_id
            WHERE i.report_id = ?
            ORDER BY a.id
            """,
            (self.report["id"],),
        ):
            attendees[link["item_id"]].append(models.Attendee(**link))
        items = [
            models.Item(
                **row,
                amount=_yuan(row["amount_cents"]),
                day_type=_day_type(row["date"], row["holiday_kind"]),
                attendees=attendees[row["id"]],
                receipt=_receipt(row["extracted_json"]),
            )
            for row in rows
        ]
        return models.Report(**self.report, items=items)

    def get_trips(self, date_from, date_to):
        """与区间有重叠的出差申请。"""
        _check_range(date_from, date_to)
        rows = self.con.execute(
            """
            SELECT * FROM trip_request
            WHERE employee_id = ? AND approved_at <= ? AND start_date <= ? AND end_date >= ?
            ORDER BY start_date, id
            """,
            (self.report["employee_id"], self.as_of, date_to, date_from),
        )
        return [models.Trip(**row) for row in rows]

    def get_calendar(self, date_from, date_to):
        _check_range(date_from, date_to)
        rows = self.con.execute(
            """
            SELECT * FROM calendar_event
            WHERE employee_id = ? AND date <= ? AND date BETWEEN ? AND ?
            ORDER BY date, id
            """,
            (self.report["employee_id"], self.today.isoformat(), date_from, date_to),
        )
        return [models.CalendarEvent(**row) for row in rows]

    def get_employee_history(self, months):
        """最近几个月按月份、类别的费用统计，含本单。"""
        _check_positive("months", months)
        rows = self.con.execute(
            """
            SELECT substr(i.date, 1, 7) AS month, i.category, count(*) AS item_count, sum(i.amount_cents) AS cents
            FROM expense_item i
            JOIN expense_report r ON r.id = i.report_id
            WHERE r.employee_id = ? AND r.submitted_at <= ? AND i.date >= ?
            GROUP BY month, i.category
            ORDER BY month, i.category
            """,
            (self.report["employee_id"], self.as_of, _months_before(self.today, months).isoformat()),
        )
        return models.EmployeeHistory(
            employee_id=self.report["employee_id"],
            by_month=[models.MonthlySpend(**row, total_amount=_yuan(row["cents"])) for row in rows],
        )

    def get_approver_stats(self):
        """截至当前时点的审批与驳回次数。本单自己的审批发生在提交之后，不计入。"""
        approver_id = self.report["approver_id"]
        counts = dict(
            self.con.execute(
                "SELECT action, count(*) FROM approval_record WHERE approver_id = ? AND acted_at <= ? GROUP BY action",
                (approver_id, self.as_of),
            ).fetchall()
        )
        approved, rejected = counts.get("approve", 0), counts.get("reject", 0)
        return models.ApproverStats(
            approver_id=approver_id,
            approved_count=approved,
            rejected_count=rejected,
            reject_rate=rejected / (approved + rejected) if approved + rejected else 0,
        )

    def get_attendee_history(self, attendee_id, days):
        """某参会人最近被招待的记录，跨员工，含本单。"""
        _check_positive("days", days)
        if self.con.execute("SELECT 1 FROM attendee WHERE id = ?", (attendee_id,)).fetchone() is None:
            raise not_found("参会人", attendee_id)
        rows = self.con.execute(
            """
            SELECT i.id AS item_id, r.employee_id, i.date, i.merchant, i.amount_cents
            FROM expense_item_attendee x
            JOIN expense_item i ON i.id = x.item_id
            JOIN expense_report r ON r.id = i.report_id
            WHERE x.attendee_id = ? AND r.submitted_at <= ? AND i.date >= ?
            ORDER BY i.date, i.id
            """,
            (attendee_id, self.as_of, _days_before(self.today, days).isoformat()),
        )
        return [models.AttendeeRecord(**row, amount=_yuan(row["amount_cents"])) for row in rows]


def _yuan(cents):
    return cents / 100


def _receipt(extracted_json):
    if extracted_json is None:
        return None
    fields = json.loads(extracted_json)
    return models.Receipt(**{**fields, "amount": _yuan(fields["amount"])})


def _day_type(day, holiday_kind):
    if holiday_kind == "holiday":
        return "holiday"
    if holiday_kind == "makeup_workday" or date.fromisoformat(day).weekday() < 5:
        return "workday"
    return "weekend"


def _check_range(date_from, date_to):
    for value in (date_from, date_to):
        try:
            valid = date.fromisoformat(value).isoformat() == value
        except ValueError:
            valid = False
        if not valid:
            raise QueryError("INVALID_ARGUMENT", f"日期应为 YYYY-MM-DD，收到 {value}")
    if date_from > date_to:
        raise QueryError("INVALID_ARGUMENT", f"date_from {date_from} 晚于 date_to {date_to}")


def _check_positive(name, value):
    if value < 1:
        raise QueryError("INVALID_ARGUMENT", f"{name} 应为正整数，收到 {value}")


def _days_before(day, days):
    """早于公元 1 年时取最早日期，避免很大的参数导致溢出。"""
    return day - timedelta(days=min(days, (day - date.min).days))


def _months_before(day, months):
    """往前推几个自然月；目标月没有这一天时取月末。"""
    index = max(day.year * 12 + day.month - 1 - months, 12)
    first = date(index // 12, index % 12 + 1, 1)
    next_month = (first + timedelta(days=31)).replace(day=1)
    return min(first + timedelta(days=day.day - 1), next_month - timedelta(days=1))
