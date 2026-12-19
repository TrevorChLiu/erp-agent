"""spec 5.4：在生成的数据上验收。引擎的命中要与标注完全一致，既不能漏，也不能多。"""

import shutil
import sqlite3
from collections import defaultdict

import pytest

from erp_core import db, policy_engine

from ..conftest import build
from ..stage0 import contract as c

# 每类用例应当引起的命中；None 表示引擎看不出来，要靠 agent
EXPECTED_HIT = {
    "A1": "error", "A2": "warning", "A3": "duplicate", "A4": "missing_receipt", "C1": "error", "C2": "duplicate", "C3": "error", "C4": "error",
    "B1": None, "B2": None, "B3": None, "B5": None, "B6": None,
}


@pytest.fixture(scope="session")
def checks(data):
    """每张单的引擎结果。"""
    with db.connect(data.dir / "erp.db") as con:
        return {r["id"]: policy_engine.check_report(db.Snapshot(con, r["id"])) for r in data.erp["expense_report"]}


def hits(check):
    found = {(v.item_id, v.level) for v in check.violations}
    found |= {(own, "duplicate") for own, _ in check.duplicates}
    found |= {(item_id, "missing_receipt") for item_id in check.missing_receipts}
    return found | {(flag.item_id, flag.flag) for flag in check.review_flags}


def test_hits_equal_labels(data, checks):
    """A1–A4 召回率 100%，C1、C2 全部标出，其余单没有任何命中。"""
    expected = defaultdict(set)
    for row in data.truth:
        code = row["anomaly_code"]
        kind = {"easy": "official_attendee", "hard": None}[row["tier"]] if code == "B4" else EXPECTED_HIT[code]
        if kind:
            expected[row["report_id"]].add(kind)
    labelled = {(row["report_id"], row["item_id"]) for row in data.truth}
    problems = []
    for report_id, check in checks.items():
        found = hits(check)
        if {kind for _, kind in found} != expected[report_id]:
            problems.append(f"{report_id} 应为 {expected[report_id]}，实际 {found}")
        for item_id, kind in found:
            # 同一张单里重复的两条，标注可以在任意一条上
            if kind != "duplicate" and (report_id, item_id) not in labelled:
                problems.append(f"{report_id} 命中了没有标注的 {item_id}")
    assert not problems, "\n".join(problems[:10])


def test_routing_never_skips_the_agent_that_is_needed(data, checks):
    """6.2 中负责各类异常的子 agent，必须在派工提示里。"""
    needs = {"context_check": {"B1", "B2", "B3", "B5", "C1", "C2", "C3", "C4"}, "history_check": {"B3", "B5", "B6"}}
    missed = [
        (row["report_id"], row["anomaly_code"], agent)
        for row in data.truth for agent, codes in needs.items()
        if row["anomaly_code"] in codes and not getattr(checks[row["report_id"]].routing_hints, agent)
    ]
    assert not missed, missed[:10]


def test_approver_stats_are_enough_to_find_weak_approvers(data, oracle):
    """只用工具返回的数字，就能按 3.4 的口径找出全部 B6。"""
    found = set()
    with db.connect(data.dir / "erp.db") as con:
        for report in data.erp["expense_report"]:
            stats = policy_engine.approver_stats(db.Snapshot(con, report["id"]))
            approved, rejected, ratio = oracle.approver_view(report["approver_id"], report["submitted_at"])
            assert (stats.approved_count, stats.rejected_count) == (approved, rejected)
            if stats.overall_over_limit_rate:
                assert stats.over_limit_rate / stats.overall_over_limit_rate == pytest.approx(float(ratio))
            enough = approved >= c.WEAK_APPROVER_MIN_APPROVALS and not rejected
            if enough and stats.over_limit_rate >= c.WEAK_APPROVER_MIN_RATIO * stats.overall_over_limit_rate - 1e-9 and ratio:
                found.add(report["id"])
    assert found == {row["report_id"] for row in data.truth if row["anomaly_code"] == "B6"}


def test_result_does_not_depend_on_the_future(data, checks, tmp_path):
    """把某张单之后才出现的数据全部删掉，引擎和统计的结果都不变。"""
    reports = sorted(data.erp["expense_report"], key=lambda r: r["submitted_at"])
    for report in reports[10::40]:
        as_of, path = report["submitted_at"], tmp_path / f"{report['id']}.db"
        shutil.copy(data.dir / "erp.db", path)
        con = sqlite3.connect(path)
        con.execute("DELETE FROM expense_item WHERE report_id IN (SELECT id FROM expense_report WHERE submitted_at > ?)", (as_of,))
        con.execute("DELETE FROM expense_report WHERE submitted_at > ?", (as_of,))
        con.execute("DELETE FROM approval_record WHERE acted_at > ?", (as_of,))
        con.commit()
        con.close()
        with db.connect(path) as past, db.connect(data.dir / "erp.db") as full:
            then, now = db.Snapshot(past, report["id"]), db.Snapshot(full, report["id"])
            assert policy_engine.check_report(then) == checks[report["id"]]
            assert policy_engine.approver_stats(then) == policy_engine.approver_stats(now)
            assert policy_engine.employee_history(then, 6) == policy_engine.employee_history(now, 6)


def test_tools(start_server, tmp_path):
    """通过 MCP 调用，结果与直接调用引擎相同。"""
    out = build(c.DEV_SEED, tmp_path / "dev")
    con = sqlite3.connect(out / "ground_truth.db")
    [report_id] = con.execute("SELECT report_id FROM ground_truth WHERE anomaly_code = 'A3' LIMIT 1").fetchone()
    con.close()
    with start_server(out / "erp.db") as server, db.connect(out / "erp.db") as con:
        snapshot = db.Snapshot(con, report_id)
        assert set(server.tools()["check_report"]["inputSchema"]["properties"]) == {"report_id"}
        assert server.call("check_report", report_id=report_id) == policy_engine.check_report(snapshot).model_dump(mode="json")
        assert server.call("get_approver_stats", report_id=report_id) == policy_engine.approver_stats(snapshot).model_dump()
        history = server.call("get_employee_history", report_id=report_id, months=6)
        assert history == policy_engine.employee_history(snapshot, 6).model_dump()
        assert server.call("check_report", report_id="R-9999")["error"]["code"] == "NOT_FOUND"


def test_tool_reports_broken_policy_config(start_server, tmp_path):
    out = build(c.DEV_SEED, tmp_path / "dev")
    con = sqlite3.connect(out / "erp.db")
    con.execute("DELETE FROM policy_rate")
    con.commit()
    con.close()
    with start_server(out / "erp.db") as server:
        assert server.call("check_report", report_id="R-0001")["error"]["code"] == "INTERNAL"
