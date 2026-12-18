"""业务数据查询。

凡是涉及历史的查询都从 Snapshot 走：它代表某张报销单提交那一刻能看到的数据（spec 4.1）。
时点过滤只写在 VISIBLE 里，其余查询一律从 visible_* 取数，不直接读原表。
"""

import json
import sqlite3
from contextlib import closing
from datetime import date, timedelta
from pathlib import Path

from . import models


# 每条历史查询前都带上这段。费用以所属报销单的提交时间判断是否可见，而不是费用日期
VISIBLE = """
WITH visible_item AS (
    SELECT i.*, r.employee_id, r.submitted_at, r.status AS report_status
    FROM expense_item i JOIN expense_report r ON r.id = i.report_id
    WHERE r.submitted_at <= :as_of
),
visible_approval AS (SELECT * FROM approval_record WHERE acted_at <= :as_of),
visible_trip AS (SELECT * FROM trip_request WHERE approved_at <= :as_of),
visible_event AS (SELECT * FROM calendar_event WHERE date <= :today)
"""


class QueryError(Exception):
    """调用方可以理解并处理的错误。"""

    def __init__(self, code, message):
        super().__init__(message)
        self.code, self.message = code, message


def not_found(kind, key):
    return QueryError("NOT_FOUND", f"没有找到{kind} {key}")


def connect(path, *, writable=False):
    """默认只读。只有保存审计结论时才需要 writable。"""
    con = sqlite3.connect(f"{Path(path).resolve().as_uri()}?mode={'rw' if writable else 'ro'}", uri=True, timeout=30)
    con.row_factory = sqlite3.Row
    return closing(con)


def get_employee(con, employee_id):
    row = con.execute("SELECT * FROM employee WHERE id = ?", (employee_id,)).fetchone()
    if row is None:
        raise not_found("员工", employee_id)
    return models.Employee(**row)


class Snapshot:
    """以某张报销单的提交时间为当前时点的数据视图。"""

    def __init__(self, con, report_id):
        self.con = con
        self.report = con.execute("SELECT * FROM expense_report WHERE id = ?", (report_id,)).fetchone()
        if self.report is None:
            raise not_found("报销单", report_id)
        self.as_of = self.report["submitted_at"]
        self.today = date.fromisoformat(self.as_of[:10])

    def _query(self, sql, **params):
        """参数 as_of、today、report_id、employee_id 总是可用。"""
        own = {"report_id": self.report["id"], "employee_id": self.report["employee_id"]}
        return self.con.execute(VISIBLE + sql, {**own, "as_of": self.as_of, "today": self.today.isoformat(), **params}).fetchall()

    def get_report(self):
        return models.Report(**self.report, items=self._items("i.report_id = :report_id"))

    def get_item(self, item_id):
        """单条费用，可以属于更早的报销单，用来核对重复报销。"""
        items = self._items("i.id = :item_id", item_id=item_id)
        if not items:
            raise not_found("费用", item_id)
        return items[0]

    def _items(self, condition, **params):
        rows = self._query(
            f"""
            SELECT i.*, r.extracted_json, h.kind AS holiday_kind
            FROM visible_item i
            LEFT JOIN receipt r ON r.id = i.receipt_id
            LEFT JOIN holiday h ON h.date = i.date
            WHERE {condition}
            ORDER BY i.id
            """,
            **params,
        )
        attendees = {row["id"]: [] for row in rows}
        for link in self._query(
            f"""
            SELECT x.item_id, a.*
            FROM expense_item_attendee x
            JOIN visible_item i ON i.id = x.item_id
            JOIN attendee a ON a.id = x.attendee_id
            WHERE {condition}
            ORDER BY a.id
            """,
            **params,
        ):
            attendees[link["item_id"]].append(models.Attendee(**link))
        return [
            models.Item(
                **row,
                amount=_yuan(row["amount_cents"]),
                day_type=_day_type(row["date"], row["holiday_kind"]),
                attendees=attendees[row["id"]],
                receipt=_receipt(row["extracted_json"]),
            )
            for row in rows
        ]

    def get_trips(self, date_from, date_to):
        """与区间有重叠的出差申请。"""
        _check_range(date_from, date_to)
        rows = self._query(
            """
            SELECT * FROM visible_trip
            WHERE employee_id = :employee_id AND start_date <= :date_to AND end_date >= :date_from
            ORDER BY start_date, id
            """,
            date_from=date_from, date_to=date_to,
        )
        return [models.Trip(**row) for row in rows]

    def get_calendar(self, date_from, date_to):
        _check_range(date_from, date_to)
        rows = self._query(
            """
            SELECT * FROM visible_event
            WHERE employee_id = :employee_id AND date BETWEEN :date_from AND :date_to
            ORDER BY date, id
            """,
            date_from=date_from, date_to=date_to,
        )
        return [models.CalendarEvent(**row) for row in rows]

    def get_attendee_history(self, attendee_id, days):
        """某参会人最近被招待的记录，跨员工，含本单。"""
        _check_positive("days", days)
        if self.con.execute("SELECT 1 FROM attendee WHERE id = ?", (attendee_id,)).fetchone() is None:
            raise not_found("参会人", attendee_id)
        rows = self._query(
            """
            SELECT i.id AS item_id, i.employee_id, i.date, i.merchant, i.amount_cents
            FROM expense_item_attendee x
            JOIN visible_item i ON i.id = x.item_id
            WHERE x.attendee_id = :attendee_id AND i.date >= :since
            ORDER BY i.date, i.id
            """,
            attendee_id=attendee_id, since=_days_before(self.today, days).isoformat(),
        )
        return [models.AttendeeRecord(**row, amount=_yuan(row["amount_cents"])) for row in rows]

    # ---- 供政策引擎使用，金额保持为分

    def expenses(self, employee_id=None):
        """当前时点可见的费用，按提交先后排列，附带匹配限额所需的职级、城市等级和参会人类型。"""
        return self._query(
            """
            SELECT i.*, e.grade, c.tier AS city_tier,
                CASE
                    WHEN i.category <> 'entertainment' THEN NULL
                    WHEN EXISTS (
                        SELECT 1 FROM expense_item_attendee x JOIN attendee a ON a.id = x.attendee_id
                        WHERE x.item_id = i.id AND a.is_official = 1
                    ) THEN 'official'
                    ELSE 'private'
                END AS attendee_type
            FROM visible_item i
            JOIN employee e ON e.id = i.employee_id
            JOIN city c ON c.name = i.city
            WHERE :only IS NULL OR i.employee_id = :only
            ORDER BY i.submitted_at, i.report_id, i.date, i.id
            """,
            only=employee_id,
        )

    def approvals(self, approver_id=None):
        return self._query(
            "SELECT * FROM visible_approval WHERE :only IS NULL OR approver_id = :only ORDER BY acted_at, id", only=approver_id
        )

    def months_ago(self, months):
        """当前时点往前推几个自然月的日期。"""
        _check_positive("months", months)
        return _months_before(self.today, months).isoformat()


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
