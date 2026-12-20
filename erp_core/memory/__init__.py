"""三层记忆（spec 第 7 节）。"""

from .. import db
from ..audit import save_human_ruling
from .store import Memory

__all__ = ["Memory", "record_human_feedback"]


def record_human_feedback(erp_db, memory, run_id, report_id, verdict, reason, *, reason_code=None, item_id=None):
    """审计员的裁决：更新记忆，并写入 audit_decision（来源为 human）。审计 agent 不能调用。

    先更新记忆。记忆这一步出错时还没有写裁决，续跑会重做这张单的反馈；反过来，裁决已写而记忆没更新，续跑就再也补不上了。
    """
    with db.connect(erp_db, writable=True) as con:
        snapshot = db.Snapshot(con, report_id)
        touched = memory.record_human_feedback(snapshot, verdict, reason, snapshot.as_of, reason_code=reason_code, item_id=item_id) if memory else []
        save_human_ruling(snapshot, run_id, verdict, reason, reason_code=reason_code, item_id=item_id)
        return touched
