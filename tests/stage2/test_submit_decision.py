"""spec 6.3–6.4：结论必须通过校验才能入库。"""

import json

import pytest

from erp_core.audit import CallLog
from mcp_server import server

from .conftest import finding, record


def accepted(result):
    return result["accepted"], result["errors"]


# ---------------------------------------------------------------- 正常提交


def test_clean_report_passes_and_is_saved(desk):
    assert desk.submit("R-0010", "pass") == {"accepted": True, "final": True, "errors": []}
    [row] = desk.saved("R-0010")
    assert (row["run_id"], row["source"], row["verdict"], row["reason_code"]) == ("test-run", "agent", "pass", None)
    assert row["effective_at"] == "2026-03-05T10:00:00", "业务时间是报销单的提交时间"
    assert row["payload"]["status"] == "ok"
    assert row["payload"]["confidence"] == 0.9


@pytest.mark.parametrize("report, verdict, code, item", [
    ("R-0011", "return", "OVER_LIMIT_ERROR", "I-0011"),
    ("R-0012", "pass", "OVER_LIMIT_WARNING", "I-0012"),
    ("R-0013", "return", "DUPLICATE", "I-0113"),
    ("R-0013", "return", "DUPLICATE", "I-0013"),  # 同单内重复，标在哪一条都可以
    ("R-0014", "return", "MISSING_RECEIPT", "I-0014"),
    ("R-0015", "escalate", "OFFICIAL_ENTERTAINMENT", "I-0015"),
    ("R-0016", "return", "DUPLICATE", "I-0016"),
    ("R-0010", "escalate", "ITINERARY_MISMATCH", "I-0010"),  # 规则看不出、由 agent 判断的
    ("R-0010", "escalate", "OTHER", "I-0010"),
])
def test_verdict_follows_the_finding(desk, report, verdict, code, item):
    assert accepted(desk.submit(report, verdict, finding(code, item))) == (True, [])
    [row] = desk.saved(report)
    assert (row["verdict"], row["reason_code"], row["reason"]) == (verdict, code, "测试理由")


def test_most_severe_finding_wins(desk):
    both = [finding("OVER_LIMIT_ERROR", "I-0011"), finding("ITINERARY_MISMATCH", "I-0011")]
    assert not desk.submit("R-0011", "return", *both)["accepted"]
    assert desk.submit("R-0011", "escalate", *both)["accepted"]
    assert desk.saved("R-0011")[0]["reason_code"] == "ITINERARY_MISMATCH"


def test_weak_approver_keeps_the_verdict_and_adds_an_action(desk):
    server.get_approver_stats(report_id="R-0010")
    weak = finding("WEAK_APPROVER", None, {"kind": "stat", "source": "approver_stats"})
    assert accepted(desk.submit("R-0010", "pass", report_level=[weak])) == (True, [])
    assert desk.saved("R-0010")[0]["payload"]["audit_actions"] == [{"action": "enhance_audit", "target": "EMP-010"}]


# ---------------------------------------------------------------- 抵消


def test_approved_exception_needs_a_trip(desk):
    without = desk.submit("R-0011", "pass", finding("APPROVED_EXCEPTION", "I-0011"))
    assert not without["accepted"] and "出差申请" in without["errors"][0]
    assert accepted(desk.submit("R-0011", "pass", finding("APPROVED_EXCEPTION", "I-0011", record("T-0001")))) == (True, [])


def test_legit_repeat_needs_two_receipts(desk):
    one = desk.submit("R-0013", "pass", finding("LEGIT_REPEAT", "I-0113", record("RC-0113")))
    assert not one["accepted"] and "两张不同的收据" in one["errors"][0]
    two = finding("LEGIT_REPEAT", "I-0113", record("RC-0113"), record("RC-0013"))
    assert accepted(desk.submit("R-0013", "pass", two)) == (True, [])


def test_receipt_of_an_earlier_report_can_be_looked_up(desk):
    """跨单重复时，用 get_item 查看另一条，才能比较两张收据。"""
    two = finding("LEGIT_REPEAT", "I-0016", record("RC-0016"), record("RC-0010"))
    assert not desk.submit("R-0016", "pass", two)["accepted"]
    other = server.get_item(report_id="R-0016", item_id="I-0010")
    assert (other.report_id, other.receipt.invoice_no) == ("R-0010", "NO-RC-0010")
    assert desk.submit("R-0016", "pass", two)["accepted"]
    assert server.get_item(report_id="R-0016", item_id="I-0099").error.code == "NOT_FOUND", "以后才提交的费用不可见"


# ---------------------------------------------------------------- 与规则引擎一致


@pytest.mark.parametrize("report, item", [
    ("R-0011", "I-0011"), ("R-0012", "I-0012"), ("R-0013", "I-0113"), ("R-0014", "I-0014"), ("R-0015", "I-0015"), ("R-0016", "I-0016"),
])
def test_rule_hits_cannot_be_left_out(desk, report, item):
    result = desk.submit(report, "pass")
    assert not result["accepted"]
    assert any(item in error for error in result["errors"])


@pytest.mark.parametrize("code, verdict", [
    ("OVER_LIMIT_ERROR", "return"), ("OVER_LIMIT_WARNING", "pass"), ("DUPLICATE", "return"), ("MISSING_RECEIPT", "return"),
    ("APPROVED_EXCEPTION", "pass"), ("LEGIT_REPEAT", "pass"),
])
def test_rule_hits_cannot_be_invented(desk, code, verdict):
    result = desk.submit("R-0010", verdict, finding(code, "I-0010", record("RC-0010"), record("I-0010")))
    assert not result["accepted"]
    assert any("规则引擎" in error for error in result["errors"])


def test_warning_cannot_be_reported_as_error(desk):
    assert not desk.submit("R-0012", "return", finding("OVER_LIMIT_ERROR", "I-0012"))["accepted"]


# ---------------------------------------------------------------- 结论与置信度


@pytest.mark.parametrize("verdict, items", [
    ("pass", [finding("OVER_LIMIT_ERROR", "I-0011")]), ("escalate", [finding("OVER_LIMIT_ERROR", "I-0011")]),
])
def test_verdict_must_match_findings(desk, verdict, items):
    result = desk.submit("R-0011", verdict, *items)
    assert not result["accepted"] and "return" in result["errors"][0]


def test_low_confidence_must_escalate(desk):
    assert not desk.submit("R-0010", "pass", confidence=0.59)["accepted"]
    assert desk.submit("R-0010", "escalate", finding("OTHER", "I-0010"), confidence=0.59)["accepted"]
    assert desk.submit("R-0010", "pass", confidence=0.6)["accepted"]
    assert not desk.submit("R-0010", "escalate", confidence=0.59)["accepted"], "升级人工要写明哪里拿不准"


# ---------------------------------------------------------------- 证据


def test_evidence_must_have_been_looked_up(desk):
    """库里有、但这次没查过的记录不能当证据；编造的更不行。"""
    server.get_report(report_id="R-0010")
    for unseen in ("T-0001", "T-9999"):
        result = desk.submit("R-0010", "escalate", finding("OTHER", "I-0010", record(unseen)), look=False)
        assert not result["accepted"], unseen
        assert unseen in result["errors"][0]


def test_evidence_from_another_report_does_not_count(desk):
    desk.look("R-0011")  # 在另一张单里查到了 T-0001
    server.get_report(report_id="R-0010")
    assert not desk.submit("R-0010", "escalate", finding("OTHER", "I-0010", record("T-0001")), look=False)["accepted"]


def test_absence_is_checked_again(desk):
    def absence(source, day, **change):
        return finding("ITINERARY_MISMATCH", "I-0015", {"kind": "absence", "source": source, "date_from": day, "date_to": day, **change})

    official = finding("OFFICIAL_ENTERTAINMENT", "I-0015")
    assert desk.submit("R-0015", "escalate", official, absence("trips", "2026-03-18"))["accepted"]
    assert desk.submit("R-0015", "escalate", official, absence("calendar", "2026-03-18"))["accepted"], "内部会议不算客户拜访"
    for wrong in (absence("trips", "2026-03-12"), absence("calendar", "2026-03-12"), absence("trips", "三月"), absence("trips", "2026-03-18", date_to=None)):
        result = desk.submit("R-0015", "escalate", official, wrong)
        assert not result["accepted"], wrong


def test_statistics_need_the_tool_to_be_called(desk):
    stat = finding("OTHER", None, {"kind": "stat", "source": "approver_stats"})
    assert not desk.submit("R-0010", "escalate", report_level=[stat])["accepted"]
    server.get_approver_stats(report_id="R-0010")
    assert desk.submit("R-0010", "escalate", report_level=[stat])["accepted"]


def test_policy_ref_and_precedents_must_exist(desk):
    assert not desk.submit("R-0011", "return", finding("OVER_LIMIT_ERROR", "I-0011", policy_ref="差旅政策 9.9"))["accepted"]
    assert desk.submit("R-0011", "return", finding("OVER_LIMIT_ERROR", "I-0011", policy_ref="差旅政策 3.2"))["accepted"]
    assert not desk.submit("R-0010", "pass", precedents=["ep-0001"])["accepted"], "没有召回过的案例不能引用"


# ---------------------------------------------------------------- 格式


@pytest.mark.parametrize("change", [
    {"item_level": [finding("NO_SUCH_CODE", "I-0010")]},
    {"item_level": [finding("WEAK_APPROVER", "I-0010")]},
    {"report_level": [finding("OTHER", "I-0010")]},
    {"report_level": [finding("DUPLICATE", None, record("I-0010"))]},
    {"item_level": [{**finding("OTHER", "I-0010"), "evidence": []}]},
    {"item_level": [{**finding("OTHER", "I-0010"), "reason": ""}]},
    {"item_level": [finding("OTHER", "I-0011", record("I-0010"))]},  # 不是本单的条目
    {"item_level": []},  # 升级却没有理由
    {"confidence": 1.2},
    {"verdict": "approve"},
    {"extra": 1},
])
def test_malformed_decisions_are_explained_not_raised(desk, change):
    desk.look("R-0010")
    decision = {"report_id": "R-0010", "verdict": "escalate", "confidence": 0.9, "item_level": [finding("OTHER", "I-0010")], **change}
    result = server.submit_decision(decision=decision)
    assert result.accepted is False
    assert result.errors and all(isinstance(e, str) and e for e in result.errors)
    assert desk.saved("R-0010") == []


def test_unknown_report(desk):
    assert server.submit_decision(decision={"report_id": "R-9999", "verdict": "pass", "confidence": 1}).error.code == "NOT_FOUND"
    assert server.submit_decision(decision={"verdict": "pass"}).error.code == "INVALID_ARGUMENT"


# ---------------------------------------------------------------- 重试一次


def test_second_failure_is_final(desk):
    first = desk.submit("R-0011", "pass")
    assert (first["accepted"], first["final"]) == (False, False)
    assert desk.saved("R-0011") == []
    second = desk.submit("R-0011", "pass")
    assert (second["accepted"], second["final"]) == (False, True)
    [row] = desk.saved("R-0011")
    assert (row["verdict"], row["reason_code"], row["payload"]["status"]) == ("escalate", None, "invalid_output")
    assert row["payload"]["errors"] == second["errors"]


def test_failures_are_counted_per_report(desk):
    desk.submit("R-0011", "pass")
    assert desk.submit("R-0014", "pass")["final"] is False


def test_correction_after_one_failure(desk):
    desk.submit("R-0011", "pass")
    assert desk.submit("R-0011", "return", finding("OVER_LIMIT_ERROR", "I-0011"))["accepted"]
    [row] = desk.saved("R-0011")
    assert (row["verdict"], row["payload"]["status"]) == ("return", "ok")


def test_a_new_round_starts_after_a_conclusion(desk):
    """已有定论后再次审核同一张单（例如员工补充了材料），重新有两次机会。"""
    desk.submit("R-0011", "pass")
    desk.submit("R-0011", "return", finding("OVER_LIMIT_ERROR", "I-0011"))
    assert desk.submit("R-0011", "pass")["final"] is False


# ---------------------------------------------------------------- 调用日志（4.1）


def test_calls_are_logged(desk):
    desk.look("R-0011")
    server.get_report(report_id="R-9999")
    server.get_employee(employee_id="EMP-001")
    desk.submit("R-0011", "pass", finding("OTHER", "I-0011", record("T-0001"), record("T-9999")), look=False)
    calls = CallLog.beside(desk.path, "test-run").calls()
    assert [(c["tool"], c["report_id"]) for c in calls] == [
        ("get_report", "R-0011"), ("check_report", "R-0011"), ("get_trips", "R-0011"), ("get_calendar", "R-0011"),
        ("get_report", "R-9999"), ("get_employee", None), ("submit_decision", "R-0011"),
    ]
    assert {"R-0011", "I-0011", "RC-0011", "EMP-001", "EMP-010"} <= set(json.loads(calls[0]["record_ids"]))
    assert json.loads(calls[2]["record_ids"]) == ["EMP-001", "T-0001"]
    assert calls[4]["error"] == "NOT_FOUND"
    submitted = json.loads(calls[6]["detail"])
    assert (submitted["evidence_total"], submitted["evidence_valid"]) == (2, 1), "评测用它计算首次提交的证据有效率"


def test_runs_are_separate(desk, monkeypatch):
    desk.look("R-0011")
    monkeypatch.setenv("RUN_ID", "another")
    result = desk.submit("R-0011", "return", finding("OVER_LIMIT_ERROR", "I-0011"), look=False)
    assert not result["accepted"], "别的运行查到的记录不能当证据"


def test_through_mcp(desk, start_server):
    """真正经过 MCP：大模型看到的参数说明是完整的，结果也一致。"""
    with start_server(desk.path) as running:
        schema = running.tools()["submit_decision"]["inputSchema"]["properties"]["decision"]
        text = json.dumps(schema)
        assert "$ref" not in text, "有的模型接口不支持 $ref"
        assert "OVER_LIMIT_ERROR" in text and "WEAK_APPROVER" in text
        running.call("get_report", report_id="R-0011")
        decision = {"report_id": "R-0011", "verdict": "return", "confidence": 0.9, "item_level": [finding("OVER_LIMIT_ERROR", "I-0011")]}
        assert running.call("submit_decision", decision=decision) == {"accepted": True, "final": True, "errors": []}
        assert running.call("submit_decision", decision={"report_id": "R-0011", "verdict": 3})["accepted"] is False
