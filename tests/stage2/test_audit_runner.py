"""审单脚本中不依赖 DeerFlow 的部分：过程记录、抽样和评分。"""

from types import SimpleNamespace

from eval import score, trace

from ..conftest import build
from ..stage0.contract import DEV_SEED, EXPECTED
from ..stage0.oracle import read_db


def event(kind, **data):
    return SimpleNamespace(type=kind, data=data)


def call(call_id, name, **args):
    return {"id": call_id, "name": name, "args": args}


EVENTS = [
    event("messages-tuple", type="ai", id="m1", content="", tool_calls=[call("c1", "check_report", report_id="R-0001")]),
    event("messages-tuple", type="ai", id="m1", content="", tool_calls=[call("c1", "check_report", report_id="R-0001")]),  # 重复推送
    event("messages-tuple", type="tool", name="check_report", tool_call_id="c1", content="{}"),
    event("messages-tuple", type="ai", id="m2", content="", tool_calls=[call("t1", "task", subagent_type="context-check", prompt="查一下")]),
    event("custom", type="task_started", task_id="t1", description="核查"),
    event("custom", type="task_running", task_id="t1", usage={"input_tokens": 50, "output_tokens": 5},
          message={"type": "ai", "tool_calls": [call("s1", "get_trips", report_id="R-0002")]}),
    event("custom", type="task_running", task_id="t1", usage={"input_tokens": 90, "output_tokens": 9},
          message={"type": "tool", "name": "get_trips", "content": [{"type": "text", "text": "[]"}]}),
    event("custom", type="task_completed", task_id="t1", result="没有出差", usage={"input_tokens": 90, "output_tokens": 9}),
    event("messages-tuple", type="ai", id="m3", content="结论："),
    event("messages-tuple", type="ai", id="m3", content="通过"),
    event("end", usage={"input_tokens": 300, "output_tokens": 30, "total_tokens": 330}),
]


def test_summarize():
    result = trace.summarize(EVENTS)
    assert [(s["agent"], s.get("call") or s.get("result") or s.get("finished")) for s in result["steps"]] == [
        ("lead", "check_report"), ("lead", "check_report"), ("lead", "task"),
        ("context-check", "get_trips"), ("context-check", "get_trips"), ("context-check", "task_completed"),
    ]
    assert result["usage"] == {"input_tokens": 390, "output_tokens": 39}, "lead 与子 agent 相加，子 agent 的累计值只算一次"
    assert result["answer"] == "结论：通过"


def test_foreign_reports():
    steps = trace.summarize(EVENTS)["steps"]
    assert trace.foreign_reports(steps, "R-0001") == ["R-0002"]
    assert trace.foreign_reports([{"call": "submit_decision", "args": {"decision": {"report_id": "R-0003"}}}], "R-0001") == ["R-0003"]


def test_interrupted_run_still_has_usage():
    assert trace.summarize(EVENTS[:7])["usage"] == {"input_tokens": 90, "output_tokens": 9}
    assert trace.summarize([]) == {"steps": [], "usage": {"input_tokens": 0, "output_tokens": 0}, "answer": "", "model_error": None}


def test_model_errors_are_not_mistaken_for_answers():
    """DeerFlow 遇到接口错误时，会返回一条看起来正常的文字。"""
    extra = {"deerflow_error_fallback": True, "error_reason": "auth", "error_detail": "401 invalid key"}
    failed = event("messages-tuple", type="ai", id="m9", content="The provider is unavailable.", additional_kwargs=extra)
    assert "401 invalid key" in trace.summarize([failed])["model_error"]
    assert trace.summarize(EVENTS)["model_error"] is None


def test_sample_covers_every_class_and_tier(tmp_path):
    out = build(DEV_SEED, tmp_path / "dev")
    truth = score.load_truth(out)
    reports = [r["id"] for r in read_db(out / "erp.db")["expense_report"]]
    chosen = score.sample(reports, truth, 30)
    assert len(chosen) == len(set(chosen)) == 30
    covered = {(row["anomaly_code"], row["tier"]) for row in truth if row["report_id"] in chosen}
    assert {code for code, _ in covered} == set(EXPECTED)
    assert {code for code, tier in covered if tier == "hard"} == set(EXPECTED) - {"A2", "A4"}
    assert any(r not in {row["report_id"] for row in truth} for r in chosen), "也要有正常单"
    assert chosen == score.sample(reports, truth, 30), "每次抽样结果相同"


def test_score():
    truth = [
        {"report_id": "R-1", "anomaly_code": "B1", "expected_verdict": "escalate"},
        {"report_id": "R-2", "anomaly_code": "B1", "expected_verdict": "escalate"},
        {"report_id": "R-3", "anomaly_code": "B6", "expected_verdict": "pass"},
    ]
    results = [
        {"report_id": "R-1", "verdict": "escalate", "status": "ok", "audit_actions": []},
        {"report_id": "R-2", "verdict": "escalate", "status": "invalid_output", "audit_actions": []},  # 出错转人工，不算判对
        {"report_id": "R-3", "verdict": "pass", "status": "ok", "audit_actions": [{"action": "enhance_audit", "target": "EMP-002"}]},
        {"report_id": "R-4", "verdict": "return", "status": "ok", "audit_actions": []},
    ]
    assert score.by_class(results, truth) == {"B1": (1, 2), "B6": (1, 1), "正常": (1, 2)}
