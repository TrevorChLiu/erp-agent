"""三层记忆（spec 第 7 节）。"""

from .. import db
from ..audit import save_human_ruling
from .store import Memory

__all__ = ["Memory", "record_human_feedback"]


def record_human_feedback(erp_db, memory, run_id, report_id, verdict, reason, *, reason_code=None, item_id=None):
    """审计员的裁决：写入 audit_decision（来源为 human），并更新记忆。审计 agent 不能调用。"""
    with db.connect(erp_db, writable=True) as con:
        snapshot = db.Snapshot(con, report_id)
        save_human_ruling(snapshot, run_id, verdict, reason, reason_code=reason_code, item_id=item_id)
        return memory.record_human_feedback(snapshot, verdict, reason, snapshot.as_of, reason_code=reason_code, item_id=item_id) if memory else []
