"""spec 9.5：防止泄露的检查全部自动化。"""

import json

from deerflow_config import home
from erp_core import audit, db
from eval import run
from mcp_server import server

from ..stage0.contract import REPO
from ..stage2.conftest import desk, finding  # noqa: F401

AGENT_SIDE = ("mcp_server", "erp_core", "deerflow_config", "skills")


def test_agent_side_code_never_mentions_the_answer_key():
    """只有生成数据的代码会写标准答案，agent 和工具服务能用到的代码都不提它。"""
    mentions = [
        path.relative_to(REPO).as_posix()
        for folder in AGENT_SIDE for path in (REPO / folder).rglob("*")
        if path.suffix in (".py", ".md", ".yaml", ".json", ".sql") and "seed" not in path.parts
        and "ground_truth" in path.read_text(encoding="utf-8")
    ]
    assert not mentions


def dump(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, default=lambda o: o.model_dump())


def every_query(report_id):
    span = {"report_id": report_id, "date_from": "2026-01-01", "date_to": "2026-12-31"}
    return dump({
        "get_report": server.get_report(report_id=report_id),
        "get_employee": server.get_employee(employee_id="EMP-001"),
        "get_trips": server.get_trips(**span),
        "get_calendar": server.get_calendar(**span),
        "get_employee_history": server.get_employee_history(report_id=report_id, months=12),
        "get_approver_stats": server.get_approver_stats(report_id=report_id),
        "get_attendee_history": server.get_attendee_history(report_id=report_id, attendee_id="AT-001", days=60),
        "check_report": server.check_report(report_id=report_id),
    })


def test_rulings_never_reach_the_query_tools(desk):  # noqa: F811
    """G0、G1 也用这些工具。结论和审计员的裁决一旦漏进去，它们就等于也有了记忆。"""
    before = every_query("R-0016")
    desk.submit("R-0011", "return", finding("OVER_LIMIT_ERROR", "I-0011"))
    with db.connect(desk.path, writable=True) as con:
        audit.save_human_ruling(db.Snapshot(con, "R-0011"), "test-run", "pass", "展会期间放行", reason_code="APPROVED_EXCEPTION", item_id="I-0011")
    assert every_query("R-0016") == before


def record(*calls, foreign=()):
    return {"report_id": "R-1", "foreign_reports": list(foreign), "steps": [{"agent": "lead", "call": name, "args": {}} for name in calls]}


def test_run_checks_find_leaks(tmp_path):
    folder = tmp_path / "run"
    (folder / "data").mkdir(parents=True)
    clean = record("get_report", "check_report", "task", "submit_decision")
    assert run.leak_problems(folder, "G1", [clean]) == []
    assert run.leak_problems(folder, "G1", [record("read_file")]), "白名单以外的工具"
    assert run.leak_problems(folder, "G1", [record("recall_similar_cases")]), "G1 用了记忆工具"
    assert run.leak_problems(folder, "G1", [record("get_report", foreign=["R-2"])]), "查了别的单"
    (folder / "memory.db").touch()
    assert run.leak_problems(folder, "G1", [clean]), "只有 G2 有记忆库"
    assert run.leak_problems(folder, "G2", [clean]) == []
    (folder / "data" / "ground_truth.db").touch()
    assert any("ground_truth" in problem for problem in run.leak_problems(folder, "G2", [clean]))


def test_whitelist_matches_the_groups():
    assert "search_policy" not in home.allowed_tools("G0") and "recall_similar_cases" not in home.allowed_tools("G1")
