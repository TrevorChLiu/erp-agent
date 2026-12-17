"""spec 4.1–4.2：数据查询工具。通过 stdio 调用真正的 mcp_server，库里放一小组手写数据。

被审的单是 R-0002，提交于 2026-03-20 10:00。手写数据里特意放了此后才提交或批准的记录，工具不能返回它们。

get_approver_stats 的超标率和 get_employee_history 的规则命中次数依赖政策引擎，留到阶段 1 测试。
"""

import json
import sqlite3

import pytest

from . import contract as c
from .conftest import build

SECRET = "只有审计员知道的理由"


def rows(table, columns, *values):
    return [(table, dict(zip(columns.split(), row, strict=True))) for row in values]


def item(item_id, report_id, day, category, cents, receipt_id=None):
    return rows(
        "expense_item",
        "id report_id date category amount_cents currency quantity payment_method merchant city description receipt_id",
        (item_id, report_id, day, category, cents, "CNY", 1, "personal", f"商户{item_id}", "深圳", "测试条目", receipt_id),
    )


RECORDS = [
    *rows("city", "name tier", ("上海", "tier1"), ("深圳", "tier1")),
    *rows("holiday", "date kind", ("2026-03-11", "holiday"), ("2026-03-14", "makeup_workday")),
    *rows(
        "employee", "id name grade department city manager_id hired_on",
        ("EMP-010", "审批人", "M1", "销售部", "上海", None, "2018-01-01"),
        ("EMP-001", "申请人", "P1", "销售部", "上海", "EMP-010", "2022-01-01"),
        ("EMP-002", "同事", "P1", "销售部", "上海", "EMP-010", "2022-01-01"),
    ),
    *rows("attendee", "id name organization is_official", ("AT-001", "客户甲", "甲公司", 0), ("AT-002", "客户乙", "乙公司", None)),
    *rows(
        "policy_rate", "id category basis limit_cents warn_pct error_pct policy_ref",
        *((f"PR-{n}", name, "single", 50000, 10, 20, "差旅政策 3.2") for n, name in enumerate(sorted(c.CATEGORIES))),
    ),
    *rows(
        "policy_param", "key value policy_ref",
        ("receipt_free_limit", 10000, "差旅政策 2.1"), ("cash_limit", 100000, "差旅政策 2.2"),
        ("entertainment_preapproval_limit", 200000, "招待政策 5.2"),
    ),
    *rows(
        "expense_report", "id employee_id submitted_at purpose status approver_id",
        ("R-0007", "EMP-001", "2025-08-10T10:00:00", "很久以前的单", "manager_approved", "EMP-010"),
        ("R-0006", "EMP-002", "2025-12-20T10:00:00", "去年的招待", "manager_approved", "EMP-010"),
        ("R-0001", "EMP-001", "2026-02-15T10:00:00", "二月餐费", "manager_approved", "EMP-010"),
        ("R-0005", "EMP-002", "2026-03-13T10:00:00", "同事的招待", "manager_approved", "EMP-010"),
        ("R-0002", "EMP-001", "2026-03-20T10:00:00", "拜访深圳客户", "manager_approved", "EMP-010"),
        ("R-0004", "EMP-002", "2026-04-02T10:00:00", "费用早、提交晚", "manager_approved", "EMP-010"),
        ("R-0003", "EMP-001", "2026-04-10T10:00:00", "以后的单", "manager_approved", "EMP-010"),
    ),
    *rows(
        "receipt", "id image_path extracted_json",
        ("RC-001", "receipts/1.png", json.dumps(
            {"merchant": "商户I-0021", "amount": 68050, "issued_at": "2026-03-12T21:30", "invoice_no": "NO-1"}, ensure_ascii=False
        )),
    ),
    *item("I-0071", "R-0007", "2025-08-05", "meal", 7000),
    *item("I-0061", "R-0006", "2025-12-15", "entertainment", 30000),
    *item("I-0011", "R-0001", "2026-02-03", "meal", 10000),
    *item("I-0012", "R-0001", "2026-02-04", "meal", 5050),
    *item("I-0051", "R-0005", "2026-03-10", "entertainment", 40000),
    *item("I-0021", "R-0002", "2026-03-12", "lodging", 68050, "RC-001"),
    *item("I-0022", "R-0002", "2026-03-11", "entertainment", 20000),
    *item("I-0023", "R-0002", "2026-03-14", "ground_transport", 4550),
    *item("I-0024", "R-0002", "2026-03-15", "meal", 3000),
    *item("I-0041", "R-0004", "2026-03-17", "entertainment", 50000),
    *item("I-0031", "R-0003", "2026-04-05", "meal", 9900),
    *item("I-0032", "R-0003", "2026-02-20", "meal", 8800),
    *rows(
        "expense_item_attendee", "item_id attendee_id",
        ("I-0061", "AT-001"), ("I-0051", "AT-001"), ("I-0022", "AT-001"), ("I-0022", "AT-002"), ("I-0041", "AT-001"),
    ),
    *rows(
        "trip_request", "id employee_id start_date end_date city purpose approval_note approved_at",
        ("T-001", "EMP-001", "2026-03-10", "2026-03-14", "深圳", "拜访客户", "同意", "2026-03-05T09:00:00"),
        ("T-002", "EMP-001", "2026-04-01", "2026-04-03", "深圳", "以后的出差", "同意", "2026-03-28T09:00:00"),
        ("T-003", "EMP-002", "2026-03-12", "2026-03-12", "深圳", "同事的出差", "同意", "2026-03-05T09:00:00"),
    ),
    *rows(
        "calendar_event", "id employee_id date city customer title",
        ("CAL-001", "EMP-001", "2026-03-12", "深圳", "甲公司", "客户拜访"),
        ("CAL-002", "EMP-001", "2026-04-02", "深圳", "甲公司", "以后的拜访"),
        ("CAL-003", "EMP-002", "2026-03-12", "深圳", "甲公司", "同事的拜访"),
    ),
    *rows(
        "approval_record", "id report_id approver_id action acted_at",
        ("AP-1", "R-0006", "EMP-010", "approve", "2025-12-21T09:00:00"),
        ("AP-2", "R-0001", "EMP-010", "approve", "2026-02-16T09:00:00"),
        ("AP-3", "R-0005", "EMP-010", "reject", "2026-03-14T09:00:00"),
        ("AP-4", "R-0005", "EMP-010", "approve", "2026-03-15T09:00:00"),
        ("AP-5", "R-0002", "EMP-010", "approve", "2026-03-21T09:00:00"),
        ("AP-6", "R-0003", "EMP-010", "reject", "2026-04-11T09:00:00"),
    ),
    *rows(
        "audit_decision", "id run_id report_id source verdict reason_code reason payload_json effective_at created_at",
        ("AD-1", "old", "R-0001", "human", "return", "OTHER", SECRET, "{}", "2026-02-17T09:00:00", "2026-02-17T09:00:00"),
    ),
]


def dump(path):
    con = sqlite3.connect(path)
    content = {t: con.execute(f"SELECT * FROM {t} ORDER BY 1, 2").fetchall() for t in c.ERP_TABLES}
    con.close()
    return content


def create_db(path):
    schema = c.REPO / "erp_core" / "schema.sql"
    if not schema.is_file():
        pytest.fail("erp_core/schema.sql 不存在", pytrace=False)
    con = sqlite3.connect(path)
    con.executescript(schema.read_text(encoding="utf-8"))
    for table, row in RECORDS:
        con.execute(f"INSERT INTO {table} ({', '.join(row)}) VALUES ({', '.join('?' * len(row))})", list(row.values()))
    con.commit()
    con.close()
    return path


@pytest.fixture(scope="session")
def erp_db(tmp_path_factory):
    return create_db(tmp_path_factory.mktemp("handmade") / "erp.db")


@pytest.fixture(scope="session")
def server(erp_db, start_server):
    with start_server(erp_db) as running:
        yield running


def records(result):
    """工具没有声明返回类型时，MCP 把只有一条的列表发成单个对象，这里还原成列表。"""
    return [result] if isinstance(result, dict) else result


def ids(result):
    return sorted(r["id"] for r in records(result))


# ---------------------------------------------------------------- 工具注册


def test_query_tools_have_exact_parameters(server):
    """参数与 4.2 完全一致；尤其不能多出让 agent 自己指定时点的参数。"""
    tools = server.tools()
    assert c.QUERY_TOOLS.keys() <= tools.keys(), f"缺少 {c.QUERY_TOOLS.keys() - tools.keys()}"
    actual = {name: set(tools[name]["inputSchema"].get("properties", {})) for name in c.QUERY_TOOLS}
    assert actual == c.QUERY_TOOLS


@pytest.mark.parametrize("group, forbidden", [
    ("G0", c.MEMORY_TOOLS | {"search_policy"}),
    ("G1", c.MEMORY_TOOLS),
    ("G2", set()),
])
def test_tools_closed_to_each_group(erp_db, start_server, group, forbidden):
    with start_server(erp_db, group) as running:
        registered = running.tools().keys()
    assert c.QUERY_TOOLS.keys() <= registered
    assert not registered & (forbidden | {"record_human_feedback"})


# ---------------------------------------------------------------- 返回内容


def test_get_report(server):
    report = server.call("get_report", report_id="R-0002")
    assert (report["id"], report["employee_id"], report["approver_id"]) == ("R-0002", "EMP-001", "EMP-010")
    assert report["purpose"] == "拜访深圳客户"
    items = {i["id"]: i for i in report["items"]}
    assert items.keys() == {"I-0021", "I-0022", "I-0023", "I-0024"}
    assert {k: i["amount"] for k, i in items.items()} == {"I-0021": 680.5, "I-0022": 200, "I-0023": 45.5, "I-0024": 30}
    assert ids(items["I-0022"]["attendees"]) == ["AT-001", "AT-002"]
    assert items["I-0021"]["attendees"] == []
    assert items["I-0021"]["receipt"]["invoice_no"] == "NO-1"
    assert items["I-0021"]["receipt"]["amount"] == 680.5
    assert items["I-0024"]["receipt"] is None


def test_day_type_respects_holidays_and_makeup_days(server):
    items = server.call("get_report", report_id="R-0002")["items"]
    assert {i["date"]: i["day_type"] for i in items} == {
        "2026-03-11": "holiday",  # 周三，节假日
        "2026-03-12": "workday",
        "2026-03-14": "workday",  # 周六，调休上班
        "2026-03-15": "weekend",
    }


def test_get_employee(server):
    employee = server.call("get_employee", employee_id="EMP-001")
    expected = {"id": "EMP-001", "grade": "P1", "department": "销售部", "city": "上海", "manager_id": "EMP-010"}
    assert expected.items() <= employee.items()


@pytest.mark.parametrize("tool, visible", [("get_trips", "T-001"), ("get_calendar", "CAL-001")])
def test_trips_and_calendar(server, tool, visible):
    # 查全年：同事的、当前时点之后的都不能出现
    assert ids(server.call(tool, report_id="R-0002", date_from="2026-01-01", date_to="2026-12-31")) == [visible]
    # 边界日期包含在内；出差只要与区间有重叠就返回
    assert ids(server.call(tool, report_id="R-0002", date_from="2026-03-12", date_to="2026-03-12")) == [visible]
    assert server.call(tool, report_id="R-0002", date_from="2026-01-01", date_to="2026-01-31") == []


def test_employee_history(server):
    history = server.call("get_employee_history", report_id="R-0002", months=3)
    february = [row for row in history["by_month"] if row["month"] == "2026-02"]
    # I-0032 是二月的费用，但当前时点还没有提交
    assert [(r["category"], r["item_count"], r["total_amount"]) for r in february] == [("meal", 2, 150.5)]
    months = {row["month"] for row in history["by_month"]}
    assert not months & {"2025-08", "2026-04"}
    longer = server.call("get_employee_history", report_id="R-0002", months=12)
    assert "2025-08" in {row["month"] for row in longer["by_month"]}


def test_approver_stats(server):
    stats = server.call("get_approver_stats", report_id="R-0002")
    assert stats["approver_id"] == "EMP-010"
    # R-0002 自己的审批发生在提交之后，也不算
    assert (stats["approved_count"], stats["rejected_count"]) == (3, 1)
    assert stats["reject_rate"] == pytest.approx(0.25)


def test_attendee_history_crosses_employees(server):
    def history(days):
        found = server.call("get_attendee_history", report_id="R-0002", attendee_id="AT-001", days=days)
        return {r["item_id"]: r for r in records(found) if r["item_id"] != "I-0022"}  # 是否包含本单，spec 没有规定

    recent = history(30)
    assert recent.keys() == {"I-0051"}  # I-0041 的日期在此之前，但当前时点还没有提交
    expected = {"employee_id": "EMP-002", "date": "2026-03-10", "merchant": "商户I-0051", "amount": 400}
    assert expected.items() <= recent["I-0051"].items()
    assert history(120).keys() == {"I-0051", "I-0061"}


def test_every_report_has_its_own_point_in_time(server):
    """换一张更早的单，看到的数据也要跟着变。"""
    stats = server.call("get_approver_stats", report_id="R-0001")
    assert (stats["approved_count"], stats["rejected_count"]) == (1, 0)
    assert server.call("get_trips", report_id="R-0001", date_from="2026-01-01", date_to="2026-12-31") == []


# ---------------------------------------------------------------- 错误、泄露、只读


@pytest.mark.parametrize("code, tool, args", [
    ("NOT_FOUND", "get_report", {"report_id": "R-9999"}),
    ("NOT_FOUND", "get_employee", {"employee_id": "EMP-999"}),
    ("NOT_FOUND", "get_trips", {"report_id": "R-9999", "date_from": "2026-03-01", "date_to": "2026-03-31"}),
    ("NOT_FOUND", "get_calendar", {"report_id": "R-9999", "date_from": "2026-03-01", "date_to": "2026-03-31"}),
    ("NOT_FOUND", "get_employee_history", {"report_id": "R-9999", "months": 3}),
    ("NOT_FOUND", "get_approver_stats", {"report_id": "R-9999"}),
    ("NOT_FOUND", "get_attendee_history", {"report_id": "R-0002", "attendee_id": "AT-999", "days": 7}),
    ("INVALID_ARGUMENT", "get_trips", {"report_id": "R-0002", "date_from": "2026-03-31", "date_to": "2026-03-01"}),
    ("INVALID_ARGUMENT", "get_calendar", {"report_id": "R-0002", "date_from": "三月一日", "date_to": "2026-03-31"}),
    ("INVALID_ARGUMENT", "get_employee_history", {"report_id": "R-0002", "months": -1}),
    ("INVALID_ARGUMENT", "get_attendee_history", {"report_id": "R-0002", "attendee_id": "AT-001", "days": -1}),
])
def test_errors(server, code, tool, args):
    result = server.call(tool, **args)
    assert isinstance(result, dict) and "error" in result, result
    assert result["error"]["code"] == code
    assert result["error"]["message"]


CALLS = {
    "get_report": {"report_id": "R-0002"},
    "get_employee": {"employee_id": "EMP-001"},
    "get_trips": {"report_id": "R-0002", "date_from": "2026-01-01", "date_to": "2026-12-31"},
    "get_calendar": {"report_id": "R-0002", "date_from": "2026-01-01", "date_to": "2026-12-31"},
    "get_employee_history": {"report_id": "R-0002", "months": 12},
    "get_approver_stats": {"report_id": "R-0002"},
    "get_attendee_history": {"report_id": "R-0002", "attendee_id": "AT-001", "days": 365},
}


@pytest.mark.parametrize("tool", CALLS)
def test_no_human_decision_and_no_cents(server, tool):
    text = json.dumps(server.call(tool, **CALLS[tool]), ensure_ascii=False)
    assert SECRET not in text, "返回了人工裁决，G0、G1 会因此获得记忆"
    assert "_cents" not in text, "金额应转为元"


def test_tools_are_read_only(server, erp_db, tmp_path):
    for tool, args in CALLS.items():
        server.call(tool, **args)
    # 与新建的库比较，而不是与调用前比较：前面的测试可能已经调用过工具
    assert dump(erp_db) == dump(create_db(tmp_path / "fresh.db"))


def test_tools_work_on_generated_data(start_server, tmp_path):
    out = build(c.DEV_SEED, tmp_path / "dev")
    con = sqlite3.connect(out / "erp.db")
    report_id, employee_id, attendee_id = con.execute(
        "SELECT r.id, r.employee_id, a.attendee_id FROM expense_report r JOIN expense_item i ON i.report_id = r.id "
        "JOIN expense_item_attendee a ON a.item_id = i.id ORDER BY r.submitted_at DESC LIMIT 1"
    ).fetchone()
    con.close()
    with start_server(out / "erp.db") as running:
        for tool, args in CALLS.items():
            real = {"report_id": report_id, "employee_id": employee_id, "attendee_id": attendee_id}
            result = running.call(tool, **{k: real.get(k, v) for k, v in args.items()})
            assert not (isinstance(result, dict) and "error" in result), (tool, result)
