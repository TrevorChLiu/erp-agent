"""三层记忆（spec 第 7 节）：情景记忆存案例，语义记忆存实体画像，程序记忆存从裁决中归纳的规则。

所有时间都是业务时间，即被审报销单的提交时间，由调用方传入，这样评测时可以按时间顺序回放，也能做时间穿越测试。
只读取当前时点之前写入的记忆，不会看到未来的裁决。
"""

import json
import sqlite3
from contextlib import closing
from datetime import datetime, timedelta

from .. import models
from .similarity import cosine, vector
from .situation import describe_item, describe_report, entities_of

SCHEMA = """
CREATE TABLE IF NOT EXISTS episodic_memory (
    id                TEXT PRIMARY KEY,   -- ep-0001
    report_ids        TEXT NOT NULL,      -- JSON，合并后会有多张
    employee_id       TEXT NOT NULL,
    entity_ids        TEXT NOT NULL,      -- JSON，如 employee:EMP-001、merchant:御景轩
    category          TEXT NOT NULL,      -- 费用类别，整单的发现为 report
    item_id           TEXT,
    agent_code        TEXT,               -- agent 给的原因代码
    agent_verdict     TEXT,               -- agent 的结论
    finding_code      TEXT,               -- 最终的原因代码：有人工裁决时以人工为准
    verdict           TEXT NOT NULL,      -- 最终结论
    situation_summary TEXT NOT NULL,
    embedding         TEXT NOT NULL,      -- JSON，见 similarity.py
    rationale         TEXT NOT NULL,
    source            TEXT NOT NULL CHECK (source IN ('agent', 'human_confirmed', 'human_override')),
    weight            REAL NOT NULL,
    occurrences       INTEGER NOT NULL DEFAULT 1,
    created_at        TEXT NOT NULL,
    updated_at        TEXT NOT NULL,
    last_used_at      TEXT,
    use_count         INTEGER NOT NULL DEFAULT 0,
    superseded_by     TEXT
);
CREATE TABLE IF NOT EXISTS risk_tag (
    entity          TEXT NOT NULL,        -- 如 employee:EMP-001
    code            TEXT NOT NULL,
    since           TEXT NOT NULL,
    valid_until     TEXT NOT NULL,
    source_episodes TEXT NOT NULL,        -- JSON
    PRIMARY KEY (entity, code)
);
CREATE TABLE IF NOT EXISTS report_seen (  -- 每张审过的单，用于计数
    report_id TEXT PRIMARY KEY,
    entities  TEXT NOT NULL,
    flagged   INTEGER NOT NULL,
    as_of     TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS procedural_memory (
    id              TEXT PRIMARY KEY,     -- pr-0001
    category        TEXT NOT NULL,
    finding_code    TEXT NOT NULL,        -- agent 给的原因代码
    verdict         TEXT NOT NULL,        -- 审计员改判的结论
    rule_text       TEXT NOT NULL,
    source_episodes TEXT NOT NULL,
    status          TEXT NOT NULL CHECK (status IN ('candidate', 'active', 'retired')),
    hit_count       INTEGER NOT NULL DEFAULT 0,
    overturn_count  INTEGER NOT NULL DEFAULT 0,
    created_at      TEXT NOT NULL,
    activated_at    TEXT
);
CREATE TABLE IF NOT EXISTS rule_citation (  -- 哪张单的结论依据了哪条规则
    rule_id   TEXT NOT NULL,
    report_id TEXT NOT NULL,
    PRIMARY KEY (rule_id, report_id)
);
CREATE TABLE IF NOT EXISTS id_counter (  -- 已用过的最大编号。合并会删案例，按条数编号会撞号
    tbl   TEXT PRIMARY KEY,
    value INTEGER NOT NULL
);
"""

# 初始值，可在开发集上调整
WEIGHTS = {"agent": 0.3, "human_confirmed": 0.7, "human_override": 1.0}
SAME_SITUATION = 0.92  # 达到这个相似度视为同一种情况：合并，或用新裁决替代旧的
HALF_LIFE_DAYS, DECAY_FLOOR = 90, 0.2
TAG_WINDOW_DAYS, TAG_MIN_CASES, TAG_VALID_DAYS = 90, 2, 90
RULE_MIN_OVERRIDES, RULE_MAX_OVERTURNS = 3, 2
FLAGGING = {"return", "escalate"}


class Memory:
    def __init__(self, path):
        self.path = path

    def _connect(self):
        con = sqlite3.connect(self.path, timeout=30)
        con.row_factory = sqlite3.Row
        con.executescript(SCHEMA)
        return closing(con)

    # ---------------------------------------------------------------- 写入

    def remember_decision(self, snapshot, decision, as_of):
        """agent 的结论通过校验后调用。没有发现的单只计数；有发现的，每条发现记一个案例。"""
        report = snapshot.get_report()
        trips, events = _context(snapshot)
        items = {item.id: item for item in report.items}
        with self._connect() as con:
            con.execute(
                "INSERT OR REPLACE INTO report_seen VALUES (?, ?, ?, ?)",
                (report.id, json.dumps(entities_of(report)), int(decision.verdict in FLAGGING), as_of),
            )
            for finding in decision.findings:
                item = items.get(getattr(finding, "item_id", None))
                self._new_episode(
                    con, report, item, trips, events, as_of, code=finding.code, verdict=decision.verdict, rationale=finding.reason,
                    source="agent", agent_code=finding.code, agent_verdict=decision.verdict,
                )
            con.commit()

    def record_human_feedback(self, snapshot, verdict, reason, as_of, *, reason_code=None, item_id=None):
        """审计员的裁决。与 agent 一致为确认，不一致为推翻；agent 漏掉的，补一个案例。返回受影响的案例编号。"""
        report = snapshot.get_report()
        trips, events = _context(snapshot)
        items = {item.id: item for item in report.items}
        with self._connect() as con:
            cases = [row for row in self._episodes(con) if report.id in json.loads(row["report_ids"]) and not row["superseded_by"]]
            if not cases and verdict in FLAGGING:  # agent 没发现，审计员发现了
                item = items.get(item_id)
                cases = [con.execute("SELECT * FROM episodic_memory WHERE id = ?", (self._new_episode(
                    con, report, item, trips, events, as_of, code=reason_code or "OTHER", verdict=verdict, rationale=reason,
                    source="agent", agent_code=None, agent_verdict="pass",
                ),)).fetchone()]
            touched = []
            for case in cases:
                source = "human_confirmed" if case["agent_verdict"] == verdict else "human_override"
                code = reason_code if source == "human_override" and reason_code else case["finding_code"]
                con.execute(
                    "UPDATE episodic_memory SET verdict = ?, finding_code = ?, rationale = ?, source = ?, weight = ?, updated_at = ? WHERE id = ?",
                    (verdict, code, reason, source, WEIGHTS[source], as_of, case["id"]),
                )
                touched.append(self._settle(con, case["id"], as_of))
            con.execute(
                "INSERT OR REPLACE INTO report_seen VALUES (?, ?, ?, ?)",
                (report.id, json.dumps(entities_of(report)), int(verdict in FLAGGING), as_of),
            )
            self._overturned_rules(con, report.id, verdict)
            con.commit()
        return [case for case in touched if case]

    def mark_used(self, report_id, precedents, as_of):
        """结论里引用了的案例和规则才算被使用，只是召回不算。"""
        with self._connect() as con:
            con.executemany("INSERT OR IGNORE INTO rule_citation VALUES (?, ?)", [(p, report_id) for p in precedents if p.startswith("pr-")])
            for precedent in precedents:
                con.execute("UPDATE episodic_memory SET last_used_at = ?, use_count = use_count + 1 WHERE id = ?", (as_of, precedent))
                con.execute("UPDATE procedural_memory SET hit_count = hit_count + 1 WHERE id = ?", (precedent,))
            con.commit()

    def activate_rule(self, rule_id, as_of):
        """候选规则必须经人确认才生效。"""
        with self._connect() as con:
            con.execute("UPDATE procedural_memory SET status = 'active', activated_at = ? WHERE id = ? AND status = 'candidate'", (as_of, rule_id))
            con.commit()

    def _new_episode(self, con, report, item, trips, events, as_of, *, code, verdict, rationale, source, agent_code, agent_verdict):
        summary = describe_item(report, item, trips, events) if item else describe_report(report)
        episode_id = _next_id(con, "episodic_memory", "ep")
        con.execute(
            "INSERT INTO episodic_memory (id, report_ids, employee_id, entity_ids, category, item_id, agent_code, agent_verdict, finding_code, "
            "verdict, situation_summary, embedding, rationale, source, weight, created_at, updated_at) VALUES "
            "(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                episode_id, json.dumps([report.id]), report.employee_id, json.dumps(entities_of(report, item)),
                item.category if item else "report", item.id if item else None, agent_code, agent_verdict, code, verdict,
                summary, json.dumps(vector(summary), ensure_ascii=False), rationale, source, WEIGHTS[source], as_of, as_of,
            ),
        )
        return episode_id

    def _settle(self, con, episode_id, as_of):
        """人工裁决后：与已有的同一种情况合并，或替代结论相反的旧案例；再更新风险标签和候选规则。"""
        case = con.execute("SELECT * FROM episodic_memory WHERE id = ?", (episode_id,)).fetchone()
        mine = json.loads(case["embedding"])
        for old in self._episodes(con):
            if old["id"] == case["id"] or old["superseded_by"] or old["source"] == "agent" or old["created_at"] > as_of:
                continue
            same = (old["employee_id"], old["category"], old["finding_code"]) == (case["employee_id"], case["category"], case["finding_code"])
            if not same or cosine(mine, json.loads(old["embedding"])) < SAME_SITUATION:
                continue
            if old["verdict"] == case["verdict"]:  # 合并：只增加旧案例的次数
                reports = json.loads(old["report_ids"]) + json.loads(case["report_ids"])
                con.execute(
                    "UPDATE episodic_memory SET occurrences = occurrences + 1, report_ids = ?, updated_at = ?, "
                    "weight = max(weight, ?), source = CASE WHEN weight >= ? THEN source ELSE ? END WHERE id = ?",
                    (json.dumps(reports), as_of, case["weight"], case["weight"], case["source"], old["id"]),
                )
                con.execute("DELETE FROM episodic_memory WHERE id = ?", (case["id"],))
                episode_id = old["id"]
                break
            con.execute("UPDATE episodic_memory SET superseded_by = ? WHERE id = ?", (case["id"], old["id"]))  # 新裁决为准
        self._update_tags(con, episode_id, as_of)
        self._propose_rule(con, episode_id, as_of)
        return episode_id

    def _update_tags(self, con, episode_id, as_of):
        """风险标签只来自人工确认的问题：同一实体在窗口期内出现足够多次同类问题。"""
        case = con.execute("SELECT * FROM episodic_memory WHERE id = ?", (episode_id,)).fetchone()
        if case["verdict"] not in FLAGGING or not case["finding_code"]:
            return
        since = _shift(as_of, -TAG_WINDOW_DAYS)
        for entity in json.loads(case["entity_ids"]):
            if entity.startswith("merchant:") or (entity.startswith("approver:") != (case["finding_code"] == "WEAK_APPROVER")):
                continue  # 审批人只为审批问题负责，员工和客人只为费用问题负责
            evidence = [
                row for row in self._episodes(con)
                if entity in json.loads(row["entity_ids"]) and row["finding_code"] == case["finding_code"]
                and row["verdict"] in FLAGGING and row["source"] != "agent" and not row["superseded_by"] and since <= row["updated_at"] <= as_of
            ]
            if sum(row["occurrences"] for row in evidence) >= TAG_MIN_CASES:
                con.execute(
                    "INSERT INTO risk_tag VALUES (?, ?, ?, ?, ?) ON CONFLICT (entity, code) DO UPDATE SET valid_until = excluded.valid_until, "
                    "source_episodes = excluded.source_episodes, since = CASE WHEN risk_tag.valid_until < excluded.since THEN excluded.since ELSE risk_tag.since END",
                    (entity, case["finding_code"], as_of, _shift(as_of, TAG_VALID_DAYS), json.dumps([row["id"] for row in evidence])),
                )

    def _propose_rule(self, con, episode_id, as_of):
        """同一类别、同一原因代码被推翻到同一结论达到次数，且没有相反的人工裁决时，生成候选规则。"""
        case = con.execute("SELECT * FROM episodic_memory WHERE id = ?", (episode_id,)).fetchone()
        if case["source"] != "human_override" or not case["agent_code"]:
            return
        key = (case["category"], case["agent_code"])
        rulings = [
            row for row in self._episodes(con)
            if (row["category"], row["agent_code"]) == key and row["source"] != "agent" and not row["superseded_by"]
        ]
        overrides = [row for row in rulings if row["source"] == "human_override" and row["verdict"] == case["verdict"]]
        contrary = [row for row in rulings if row["verdict"] != case["verdict"]]
        exists = con.execute(
            "SELECT 1 FROM procedural_memory WHERE category = ? AND finding_code = ? AND verdict = ? AND status != 'retired'", (*key, case["verdict"])
        ).fetchone()
        if exists or contrary or sum(row["occurrences"] for row in overrides) < RULE_MIN_OVERRIDES:
            return
        rule_id = _next_id(con, "procedural_memory", "pr")
        examples = "；".join(f"{row['id']}：{row['situation_summary']}，理由：{row['rationale']}" for row in overrides[:5])
        text = f"类别为{case['category']}、agent 判为 {case['agent_code']} 的情况，审计员已 {len(overrides)} 次改判为 {case['verdict']}。案例：{examples}"
        con.execute(
            "INSERT INTO procedural_memory (id, category, finding_code, verdict, rule_text, source_episodes, status, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, 'candidate', ?)",
            (rule_id, *key, case["verdict"], text, json.dumps([row["id"] for row in overrides]), as_of),
        )

    def _overturned_rules(self, con, report_id, verdict):
        """依据某条规则作出的结论被推翻，累计到次数就停用。"""
        cited = con.execute(
            "SELECT p.* FROM procedural_memory p JOIN rule_citation c ON c.rule_id = p.id WHERE p.status = 'active' AND c.report_id = ?", (report_id,)
        ).fetchall()
        for row in cited:
            if verdict != row["verdict"]:
                count = row["overturn_count"] + 1
                status = "retired" if count >= RULE_MAX_OVERTURNS else "active"
                con.execute("UPDATE procedural_memory SET overturn_count = ?, status = ? WHERE id = ?", (count, status, row["id"]))

    # ---------------------------------------------------------------- 读取

    def recall(self, snapshot, k=5, item_id=None):
        """每条费用只与同类别的案例比较，整单层面的案例与整单比较。得分 = 相似度 × 权重 × 衰减。

        各条费用轮流取：先取每条最相似的一个，再取第二个……这样单里条目多的类别不会占满名额。
        指定 item_id 时只找这一条费用的先例。
        """
        report, as_of = snapshot.get_report(), snapshot.as_of
        trips, events = _context(snapshot)
        targets = [(item.category, vector(describe_item(report, item, trips, events))) for item in report.items if item_id in (None, item.id)]
        if item_id is None:
            targets.append(("report", vector(describe_report(report))))
        elif not targets:
            raise ValueError(f"{item_id} 不是 {report.id} 的条目")
        rankings = [[] for _ in targets]
        with self._connect() as con:
            episodes = self._episodes(con)
        for row in episodes:
            if row["superseded_by"] or row["created_at"] > as_of or report.id in json.loads(row["report_ids"]):
                continue
            mine = json.loads(row["embedding"])
            decay = max(DECAY_FLOOR, 0.5 ** (_days(row["last_used_at"] or row["updated_at"], as_of) / HALF_LIFE_DAYS))
            for (category, query), ranking in zip(targets, rankings, strict=True):
                if row["category"] == category:
                    ranking.append((cosine(query, mine) * row["weight"] * decay, row))
        scored = _take_turns(rankings)
        return [
            models.RecalledCase(
                id=row["id"], category=row["category"], finding_code=row["finding_code"], verdict=row["verdict"],
                situation=row["situation_summary"], rationale=row["rationale"], decided_by=_decided_by(row["source"]),
                occurrences=row["occurrences"], same_employee=row["employee_id"] == report.employee_id, score=round(score, 3),
            )
            for score, row in scored[:k]
        ]

    def profile(self, as_of, entity):
        """实体画像：有效的风险标签、审过几张单、被标出过几张、被容忍过的例外。"""
        with self._connect() as con:
            tags = con.execute(
                "SELECT * FROM risk_tag WHERE entity = ? AND since <= ? AND valid_until >= ? ORDER BY code", (entity, as_of, as_of)
            ).fetchall()
            seen = [row for row in con.execute("SELECT * FROM report_seen WHERE as_of < ?", (as_of,)) if entity in json.loads(row["entities"])]
            tolerated = {}
            for row in self._episodes(con):
                if entity in json.loads(row["entity_ids"]) and row["source"] == "human_override" and row["verdict"] == "pass" and row["updated_at"] < as_of:
                    tolerated[row["agent_code"]] = tolerated.get(row["agent_code"], 0) + row["occurrences"]
        kind, _, key = entity.partition(":")
        return models.EntityProfile(
            entity_type=kind, entity_id=key,
            risk_tags=[models.RiskTag(code=t["code"], since=t["since"], valid_until=t["valid_until"]) for t in tags],
            reports_seen=len(seen), reports_flagged=sum(row["flagged"] for row in seen),
            tolerated_exceptions=[models.Tolerated(code=code, times=times) for code, times in sorted(tolerated.items()) if code],
        )

    def active_rules(self, snapshot):
        categories = {item.category for item in snapshot.get_report().items} | {"report"}
        with self._connect() as con:
            rows = con.execute(
                "SELECT * FROM procedural_memory WHERE status = 'active' AND activated_at <= ? ORDER BY id", (snapshot.as_of,)
            ).fetchall()
        return [models.Rule(id=row["id"], rule=row["rule_text"]) for row in rows if row["category"] in categories]

    def candidates(self):
        return [rule for rule in self.rules() if rule["status"] == "candidate"]

    def rules(self):
        with self._connect() as con:
            return con.execute("SELECT * FROM procedural_memory ORDER BY id").fetchall()

    def episodes(self):
        with self._connect() as con:
            return self._episodes(con)

    @staticmethod
    def _episodes(con):
        return con.execute("SELECT * FROM episodic_memory ORDER BY id").fetchall()


def _next_id(con, table, prefix):
    """只增不减的编号，删掉的不再使用。旧的记忆库没有计数时，从现有的最大编号接着数。"""
    row = con.execute("SELECT value FROM id_counter WHERE tbl = ?", (table,)).fetchone()
    last = row[0] if row else con.execute(f"SELECT coalesce(max(CAST(substr(id, 4) AS INTEGER)), 0) FROM {table}").fetchone()[0]
    con.execute("INSERT OR REPLACE INTO id_counter VALUES (?, ?)", (table, last + 1))
    return f"{prefix}-{last + 1:04d}"


def _take_turns(rankings):
    """每份排名各出第一名，按得分排好；再各出第二名……同一案例只取一次。"""
    for ranking in rankings:
        ranking.sort(key=lambda pair: (-pair[0], pair[1]["id"]))
    taken, seen = [], set()
    for depth in range(max(map(len, rankings), default=0)):
        layer = sorted((ranking[depth] for ranking in rankings if depth < len(ranking)), key=lambda pair: (-pair[0], pair[1]["id"]))
        for score, row in layer:
            if row["id"] not in seen:
                seen.add(row["id"])
                taken.append((score, row))
    return taken


def _context(snapshot):
    """当时可见的全部出差申请和日历。"""
    return snapshot.get_trips("0001-01-01", "9999-12-31"), snapshot.get_calendar("0001-01-01", "9999-12-31")


def _decided_by(source):
    return {"agent": "agent", "human_confirmed": "审计员确认", "human_override": "审计员改判"}[source]


def _shift(moment, days):
    return (datetime.fromisoformat(moment) + timedelta(days=days)).isoformat()


def _days(start, end):
    return max((datetime.fromisoformat(end) - datetime.fromisoformat(start)).total_seconds() / 86400, 0)
