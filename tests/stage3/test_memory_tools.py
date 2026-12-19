"""记忆接入 MCP 工具和结论提交（spec 4.2、7.2、7.4）。沿用阶段 2 的手写数据。"""

import pytest

from erp_core.memory import Memory, record_human_feedback
from mcp_server import server

from ..stage2.conftest import desk, finding, record  # noqa: F401  desk 是共用的测试准备

MEMORY_TOOLS = {"recall_similar_cases", "get_entity_profile", "get_active_rules"}


@pytest.fixture
def g2(desk, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setenv("AUDIT_GROUP", "G2")
    monkeypatch.setenv("MEMORY_DB_PATH", str(tmp_path / "memory.db"))
    return Memory(tmp_path / "memory.db")


def test_only_g2_gets_memory_tools(desk, start_server):  # noqa: F811
    for group, expected in (("G0", set()), ("G1", set()), ("G2", MEMORY_TOOLS)):
        with start_server(desk.path, group) as running:
            assert set(running.tools()) & MEMORY_TOOLS == expected, group


def test_memory_tools_refuse_without_memory(desk):  # noqa: F811
    assert server.recall_similar_cases(report_id="R-0011").error.code == "INVALID_ARGUMENT"


def test_accepted_decision_is_remembered(desk, g2):  # noqa: F811
    assert desk.submit("R-0011", "return", finding("OVER_LIMIT_ERROR", "I-0011"))["accepted"]
    [case] = g2.episodes()
    assert (case["source"], case["finding_code"], case["verdict"], case["created_at"]) == ("agent", "OVER_LIMIT_ERROR", "return", "2026-03-20T10:00:00")


def test_rejected_decision_is_not_remembered(desk, g2):  # noqa: F811
    assert not desk.submit("R-0011", "pass")["accepted"]
    assert g2.episodes() == []


def test_without_memory_nothing_is_written(desk, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setenv("MEMORY_DB_PATH", str(tmp_path / "memory.db"))  # 组别仍是 G0
    desk.submit("R-0011", "return", finding("OVER_LIMIT_ERROR", "I-0011"))
    assert not (tmp_path / "memory.db").exists()


def test_human_ruling_is_saved_and_learned(desk, g2):  # noqa: F811
    desk.submit("R-0011", "return", finding("OVER_LIMIT_ERROR", "I-0011"))
    record_human_feedback(desk.path, g2, "test-run", "R-0011", "pass", "展会期间涨价，放行", reason_code="APPROVED_EXCEPTION")
    agent_row, human_row = desk.saved("R-0011")
    assert (agent_row["source"], human_row["source"], human_row["verdict"]) == ("agent", "human", "pass")
    [case] = g2.episodes()
    assert (case["source"], case["finding_code"], case["verdict"]) == ("human_override", "APPROVED_EXCEPTION", "pass")


def test_recalled_case_can_be_cited(desk, g2):  # noqa: F811
    desk.submit("R-0011", "return", finding("OVER_LIMIT_ERROR", "I-0011"))
    record_human_feedback(desk.path, g2, "test-run", "R-0011", "pass", "展会期间涨价，放行", reason_code="APPROVED_EXCEPTION")
    desk.look("R-0012")
    [case] = server.recall_similar_cases(report_id="R-0012")
    assert (case.verdict, case.decided_by, case.same_employee) == ("pass", "审计员改判", True)
    assert desk.submit("R-0012", "pass", finding("OVER_LIMIT_WARNING", "I-0012"), look=False, precedents=[case.id])["accepted"]
    assert g2.episodes()[0]["use_count"] == 1


def test_recall_for_one_item_of_the_report(desk, g2):  # noqa: F811
    desk.submit("R-0011", "return", finding("OVER_LIMIT_ERROR", "I-0011"))
    record_human_feedback(desk.path, g2, "test-run", "R-0011", "pass", "展会期间涨价，放行", reason_code="APPROVED_EXCEPTION")
    [case] = server.recall_similar_cases(report_id="R-0012", item_id="I-0012")
    assert case.category == "lodging"
    assert server.recall_similar_cases(report_id="R-0012", item_id="I-0011").error.code == "INVALID_ARGUMENT", "不是本单的条目"


def test_profile_tool(desk, g2):  # noqa: F811
    assert server.get_entity_profile(report_id="R-0011", entity_type="boss", entity_id="EMP-010").error.code == "INVALID_ARGUMENT"
    profile = server.get_entity_profile(report_id="R-0011", entity_type="approver", entity_id="EMP-010")
    assert (profile.entity_type, profile.entity_id, profile.risk_tags) == ("approver", "EMP-010", [])
