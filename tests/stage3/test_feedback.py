"""模拟审计员（spec 9.3）。"""

import json

from erp_core.memory import Memory
from eval import feedback

from ..stage2.conftest import desk, finding  # noqa: F401
from .conftest import patch_receipts
from .test_memory import Desk, overridden_rides, ride


def row(code, verdict, finding_code, tier="easy", item="I-1", reason="理由"):
    return {"anomaly_code": code, "expected_verdict": verdict, "expected_finding_code": finding_code, "tier": tier, "item_id": item, "human_reason": reason}


def test_ruling_from_the_answer_key():
    assert feedback.ruling([]) == ("pass", feedback.NORMAL_REASON, None, None)
    assert feedback.ruling([row("B5", "escalate", "OFF_HOURS_RIDE")]) == ("escalate", "理由", "OFF_HOURS_RIDE", "I-1")
    weak_only = row("B6", "pass", "WEAK_APPROVER", item=None)
    assert feedback.ruling([weak_only]) == ("pass", "理由", "WEAK_APPROVER", None)
    assert feedback.ruling([weak_only, row("A1", "return", "OVER_LIMIT_ERROR")])[2] == "OVER_LIMIT_ERROR", "有别的问题时以它为准"


def test_feedback_is_written_once(desk, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setenv("AUDIT_GROUP", "G2")
    monkeypatch.setenv("MEMORY_DB_PATH", str(tmp_path / "memory.db"))
    memory = Memory(tmp_path / "memory.db")
    desk.submit("R-0011", "return", finding("OVER_LIMIT_ERROR", "I-0011"))
    assert not feedback.already_ruled(desk.path, "test-run", "R-0011")
    feedback.give_feedback(desk.path, memory, "test-run", "R-0011", [row("C1", "pass", "APPROVED_EXCEPTION", item="I-0011")])
    assert feedback.already_ruled(desk.path, "test-run", "R-0011")
    assert [r["source"] for r in desk.saved("R-0011")] == ["agent", "human"]
    assert memory.episodes()[0]["source"] == "human_override"


def test_consistent_candidates_are_approved(tmp_path, monkeypatch):
    patch_receipts(monkeypatch)
    book = Desk(tmp_path / "memory.db")
    overridden_rides(book, 3)
    [candidate] = book.memory.candidates()
    feedback.approve_consistent_rules(book.memory, book.snapshot(book.report(ride())).as_of)
    assert book.memory.candidates() == []
    assert book.memory.active_rules(book.snapshot(book.report(ride())))[0].id == candidate["id"]


def test_inconsistent_candidates_wait(tmp_path, monkeypatch):
    patch_receipts(monkeypatch)
    book = Desk(tmp_path / "memory.db")
    overridden_rides(book, 3)
    [candidate] = book.memory.candidates()
    other = book.report(ride(day="2026-03-20", destination="锦绣家园"))
    book.agent(other, "escalate", (1, "OFF_HOURS_RIDE"))
    [conflicting] = [row["id"] for row in book.memory.episodes() if row["verdict"] == "escalate"]
    with book.memory._connect() as con:  # 构造一条来源案例结论不一致的候选规则
        sources = json.loads(candidate["source_episodes"]) + [conflicting]
        con.execute("UPDATE procedural_memory SET source_episodes = ? WHERE id = ?", (json.dumps(sources), candidate["id"]))
        con.commit()
    feedback.approve_consistent_rules(book.memory, book.snapshot(book.report(ride())).as_of)
    assert [rule["id"] for rule in book.memory.candidates()] == [candidate["id"]]
