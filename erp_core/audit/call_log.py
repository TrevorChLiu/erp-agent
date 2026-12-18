"""工具调用日志（spec 4.1）：每次审计查过什么、返回了哪些记录。

用途是核对证据：只有本次运行中为这张单查到过的记录，才能写进结论。
日志与 erp.db 放在同一目录，但分开存，业务数据不受影响。
"""

import json
import re
import sqlite3
from contextlib import closing
from datetime import datetime
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS tool_call (
    id         INTEGER PRIMARY KEY,
    run_id     TEXT NOT NULL,
    report_id  TEXT,          -- 没有这个参数的工具为空
    tool       TEXT NOT NULL,
    args       TEXT NOT NULL, -- JSON
    record_ids TEXT NOT NULL, -- JSON，返回内容里出现的全部记录编号
    error      TEXT,          -- 错误码
    detail     TEXT,          -- JSON，只有 submit_decision 使用
    called_at  TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_tool_call ON tool_call (run_id, report_id);
"""
RECORD_ID = re.compile(r"\b(?:EMP|CAL|RC|CT|AT|ep|pr|R|I|T)-\d+\b")


class CallLog:
    def __init__(self, path, run_id):
        self.path, self.run_id = path, run_id

    @classmethod
    def beside(cls, erp_db, run_id):
        return cls(Path(erp_db).with_name("audit_log.db"), run_id)

    def _connect(self):
        con = sqlite3.connect(self.path, timeout=30)  # 多个子 agent 会同时写
        con.row_factory = sqlite3.Row
        con.executescript(SCHEMA)
        return closing(con)

    def record(self, tool, args, *, result_json="", error=None, detail=None):
        ids = sorted(set(RECORD_ID.findall(result_json)))
        row = (
            self.run_id, args.get("report_id"), tool, json.dumps(args, ensure_ascii=False, default=str), json.dumps(ids), error,
            json.dumps(detail, ensure_ascii=False) if detail else None, datetime.now().astimezone().isoformat(timespec="seconds"),
        )
        with self._connect() as con:
            con.execute(
                "INSERT INTO tool_call (run_id, report_id, tool, args, record_ids, error, detail, called_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)", row
            )
            con.commit()

    def calls(self, report_id=None):
        with self._connect() as con:
            return con.execute(
                "SELECT * FROM tool_call WHERE run_id = :run AND (:report IS NULL OR report_id = :report) ORDER BY id",
                {"run": self.run_id, "report": report_id},
            ).fetchall()


def seen_records(calls):
    """查到过的全部记录编号。失败的调用没有返回记录，自然不在其中。"""
    return {record_id for call in calls for record_id in json.loads(call["record_ids"])}


def tools_used(calls):
    return {call["tool"] for call in calls if not call["error"]}


def failed_submissions(calls):
    """最近一次定论之后，连续提交失败了几次。"""
    count = 0
    for call in calls:
        if call["tool"] == "submit_decision" and call["detail"]:
            count = 0 if json.loads(call["detail"])["final"] else count + 1
    return count
