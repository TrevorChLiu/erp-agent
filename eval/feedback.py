"""模拟审计员（spec 9.3）：每审完一张，按标准答案给出裁决并写入记忆，下一张才能用上。

标准答案只在这里和评分时读取，审计 agent 看不到。
"""

import json

from erp_core import db
from erp_core.memory import record_human_feedback

NORMAL_REASON = "情况正常，予以通过"


def ruling(rows):
    """一张单的标准答案 → 审计员的裁决：(结论, 理由, 原因代码, 条目)。正常单放行。

    只标了 B6 的单，结论不受影响，按 B6 那一行给出；同时有别的问题时，以别的问题为准。
    """
    main = [row for row in rows if row["anomaly_code"] != "B6"] or rows
    if not main:
        return "pass", NORMAL_REASON, None, None
    row = main[0]
    return row["expected_verdict"], row["human_reason"], row["expected_finding_code"], row["item_id"]


def already_ruled(erp_db, run_id, report_id):
    with db.connect(erp_db) as con:
        found = con.execute(
            "SELECT 1 FROM audit_decision WHERE run_id = ? AND report_id = ? AND source = 'human'", (run_id, report_id)
        ).fetchone()
    return found is not None


def give_feedback(erp_db, memory, run_id, report_id, rows):
    """写入裁决，再模拟审计员确认新出现的候选规则：来源案例的结论一致就启用（spec 7.4）。"""
    verdict, reason, code, item = ruling(rows)
    record_human_feedback(erp_db, memory, run_id, report_id, verdict, reason, reason_code=code, item_id=item)
    with db.connect(erp_db) as con:
        approve_consistent_rules(memory, db.Snapshot(con, report_id).as_of)


def approve_consistent_rules(memory, as_of):
    episodes = {row["id"]: row for row in memory.episodes()}
    for rule in memory.candidates():
        verdicts = {episodes[case]["verdict"] for case in json.loads(rule["source_episodes"]) if case in episodes}
        if len(verdicts) == 1:
            memory.activate_rule(rule["id"], as_of)
