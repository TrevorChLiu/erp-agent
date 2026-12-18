import json
import sqlite3

import pytest

from mcp_server import server

from ..handmade import create_db, rows

# 每张单只触发一种规则。限额：住宿每晚 500，免收据 200，其余很高
REPORTS = {
    # 单号: (提交时间, [(条目, 日期, 类别, 元, 收据, 参会人)])
    "R-0010": ("2026-03-05T10:00:00", [("I-0010", "2026-03-03", "misc", 50, "RC-0010", None)]),  # 没有命中
    "R-0011": ("2026-03-20T10:00:00", [("I-0011", "2026-03-12", "lodging", 700, "RC-0011", None)]),  # 超过错误线
    "R-0012": ("2026-03-21T10:00:00", [("I-0012", "2026-03-13", "lodging", 560, "RC-0012", None)]),  # 只超过警告线
    "R-0013": ("2026-03-22T10:00:00", [  # 同一张单内重复
        ("I-0013", "2026-03-16", "ground_transport", 30, "RC-0013", None), ("I-0113", "2026-03-16", "ground_transport", 30, "RC-0113", None),
    ]),
    "R-0014": ("2026-03-23T10:00:00", [("I-0014", "2026-03-17", "misc", 300, None, None)]),  # 缺收据
    "R-0015": ("2026-03-24T10:00:00", [("I-0015", "2026-03-18", "entertainment", 100, "RC-0015", "AT-001")]),  # 公职人员
    "R-0016": ("2026-03-25T10:00:00", [("I-0016", "2026-03-03", "misc", 50, "RC-0016", None)]),  # 与 R-0010 重复
    "R-0099": ("2026-04-20T10:00:00", [("I-0099", "2026-03-03", "misc", 77, "RC-0099", None)]),  # 以后才提交
}

RECORDS = [
    *rows("city", "name tier", ("上海", "tier1"), ("深圳", "tier1")),
    *rows(
        "employee", "id name grade department city manager_id hired_on",
        ("EMP-010", "审批人", "M1", "销售部", "上海", None, "2018-01-01"), ("EMP-001", "申请人", "P1", "销售部", "上海", "EMP-010", "2022-01-01"),
    ),
    *rows("attendee", "id name organization is_official", ("AT-001", "甲", "上海市税务局", 1)),
    *rows(
        "policy_rate", "id category basis limit_cents warn_pct error_pct policy_ref",
        *((f"PR-{n}", category, "single", 50000 if category == "lodging" else 900000, 10, 20, "差旅政策 3.2")
          for n, category in enumerate(("lodging", "misc", "ground_transport", "entertainment"))),
    ),
    *rows(
        "policy_param", "key value policy_ref",
        ("receipt_free_limit", 20000, "费用政策 2.1"), ("cash_limit", 900000, "费用政策 2.2"), ("entertainment_preapproval_limit", 200000, "招待政策 5.2"),
    ),
    *rows(
        "trip_request", "id employee_id start_date end_date city purpose approval_note approved_at",
        ("T-0001", "EMP-001", "2026-03-11", "2026-03-13", "深圳", "参加展会", "同意", "2026-03-02T09:00:00"),
    ),
    *rows(
        "calendar_event", "id employee_id date city customer title",
        ("CAL-0001", "EMP-001", "2026-03-12", "深圳", "甲公司", "客户拜访"), ("CAL-0002", "EMP-001", "2026-03-18", "上海", None, "部门例会"),
    ),
    *rows("approval_record", "id report_id approver_id action acted_at", ("AP-0001", "R-0010", "EMP-010", "approve", "2026-03-06T09:00:00")),
]
for _report, (_at, _items) in REPORTS.items():
    RECORDS += rows(
        "expense_report", "id employee_id submitted_at purpose status approver_id", (_report, "EMP-001", _at, "日常费用", "manager_approved", "EMP-010")
    )
    for _item, _day, _category, _yuan, _receipt, _guest in _items:
        if _receipt:
            _fields = {"merchant": "商户", "amount": _yuan * 100, "issued_at": f"{_day}T12:00", "invoice_no": f"NO-{_receipt}"}
            RECORDS += rows("receipt", "id image_path extracted_json", (_receipt, "-", json.dumps(_fields, ensure_ascii=False)))
        RECORDS += rows(
            "expense_item", "id report_id date category amount_cents currency quantity payment_method merchant city description receipt_id",
            (_item, _report, _day, _category, _yuan * 100, "CNY", 1, "personal", "商户", "上海", "-", _receipt),
        )
        RECORDS += rows("expense_item_attendee", "item_id attendee_id", *([(_item, _guest)] if _guest else []))


def record(record_id):
    return {"kind": "record", "id": record_id}


def finding(code, item_id=None, *evidence, **fields):
    """一条发现。不给证据时，用条目自己作证据。"""
    body = {"code": code, "reason": "测试理由", "evidence": list(evidence) or [record(item_id)], **fields}
    return {**body, "item_id": item_id} if item_id else body


class Desk:
    """审计员的桌子：直接调用 mcp_server 的工具函数，和 agent 走同一条路。"""

    def __init__(self, path):
        self.path = path

    def look(self, report_id):
        """把这张单能查的都查一遍，之后这些记录才能当证据。"""
        everything = {"report_id": report_id, "date_from": "2026-01-01", "date_to": "2026-12-31"}
        server.get_report(report_id=report_id)
        server.check_report(report_id=report_id)
        server.get_trips(**everything)
        server.get_calendar(**everything)

    def submit(self, report_id, verdict, *items, look=True, **fields):
        if look:
            self.look(report_id)
        decision = {"report_id": report_id, "verdict": verdict, "confidence": 0.9, "item_level": list(items), **fields}
        return server.submit_decision(decision=decision).model_dump()

    def saved(self, report_id):
        con = sqlite3.connect(self.path)
        con.row_factory = sqlite3.Row
        found = [dict(r) for r in con.execute("SELECT * FROM audit_decision WHERE report_id = ? ORDER BY rowid", (report_id,))]
        con.close()
        return [{**row, "payload": json.loads(row["payload_json"])} for row in found]


@pytest.fixture
def desk(tmp_path, monkeypatch):
    path = create_db(tmp_path / "erp.db", RECORDS)
    monkeypatch.setenv("ERP_DB_PATH", str(path))
    monkeypatch.setenv("RUN_ID", "test-run")
    return Desk(path)
