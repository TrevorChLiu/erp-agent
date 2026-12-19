"""校验并保存审计结论（spec 6.4）。

大模型可能编造证据、漏掉规则命中或给出与理由不符的结论，所以入库前全部由代码核对。
不合格时说明原因，允许改一次；第二次仍不合格就转人工。
"""

import json
from datetime import datetime
from typing import NamedTuple
from uuid import uuid4

from pydantic import BaseModel, ValidationError

from ..db import QueryError
from ..policy_engine import check_report
from ..policy_rag import load_clauses
from .call_log import failed_submissions, seen_records, tools_used
from .decision import SEVERITY, Decision, effect_of, expected_verdict

MAX_ATTEMPTS = 2
# 这些代码陈述的是规则引擎的结果，必须与引擎一致
ENGINE_CODES = {"OVER_LIMIT_ERROR", "OVER_LIMIT_WARNING", "DUPLICATE", "MISSING_RECEIPT", "APPROVED_EXCEPTION", "LEGIT_REPEAT"}


class SubmitResult(BaseModel):
    accepted: bool
    final: bool  # 为 True 时不要再提交
    errors: list[str] = []


class Hit(NamedTuple):
    """规则引擎的一条命中，以及结论里可以怎样回应它。"""

    what: str
    items: set  # 标在其中任意一条上都可以
    codes: set


def submit_decision(snapshot, log, payload, memory=None):
    report_id = snapshot.report["id"]
    calls = log.calls(report_id)
    errors, evidence, decision = [], [], None
    try:
        decision = Decision.model_validate(payload)
    except ValidationError as error:
        errors = [f"{'.'.join(map(str, e['loc'])) or 'decision'}：{e['msg']}" for e in error.errors()]
    else:
        evidence = [(finding, item, _evidence_problem(snapshot, calls, item)) for finding in decision.findings for item in finding.evidence]
        errors = [f"{finding.code} 的证据无效：{problem}" for finding, _, problem in evidence if problem]
        errors += _check(snapshot, calls, decision)

    final = not errors or failed_submissions(calls) + 1 >= MAX_ATTEMPTS
    if not errors:
        _save_decision(snapshot, log.run_id, decision)
        if memory:  # 写入由代码完成，不依赖 agent 记得去调用
            memory.remember_decision(snapshot, decision, snapshot.as_of)
            memory.mark_used(snapshot.report["id"], decision.precedents, snapshot.as_of)
    elif final:
        save_failure(snapshot, log.run_id, "invalid_output", "结论两次未通过校验，转人工处理", errors=errors, submitted=payload)
    result = SubmitResult(accepted=not errors, final=final, errors=errors)
    log.record("submit_decision", {**payload, "report_id": report_id}, detail={
        **result.model_dump(), "evidence_total": len(evidence), "evidence_valid": sum(not problem for _, _, problem in evidence),
    })
    return result


def save_failure(snapshot, run_id, status, reason, **details):
    """没有得到合格结论的单，一律升级人工，并注明原因，评测时单独统计。"""
    _insert(snapshot, run_id, "escalate", None, reason, {"status": status, **details})


def save_human_ruling(snapshot, run_id, verdict, reason, *, reason_code=None, item_id=None):
    _insert(snapshot, run_id, verdict, reason_code, reason, {"status": "ok", "item_id": item_id}, source="human")


# ---------------------------------------------------------------- 逐项检查，各返回问题列表


def _evidence_problem(snapshot, calls, evidence):
    """证据有问题时返回说明，没有问题返回 None。"""
    if evidence.kind == "record":
        if evidence.id not in seen_records(calls):
            return f"{evidence.id} 不在本次查到的记录里"
    elif evidence.kind == "stat":
        if f"get_{evidence.source}" not in tools_used(calls):
            return f"没有调用过 get_{evidence.source}"
    else:
        try:
            if evidence.source == "trips":
                found = snapshot.get_trips(evidence.date_from, evidence.date_to)
            else:  # 内部会议不算客户拜访
                found = [event for event in snapshot.get_calendar(evidence.date_from, evidence.date_to) if event.customer]
        except QueryError as error:
            return error.message
        if found:
            return f"{evidence.date_from} 至 {evidence.date_to} 其实有记录：{'、'.join(record.id for record in found)}"
    return None


def _check(snapshot, calls, decision):
    own_items = {row["id"] for row in snapshot.expenses(snapshot.report["employee_id"]) if row["report_id"] == snapshot.report["id"]}
    foreign = [f.item_id for f in decision.item_level if f.item_id not in own_items]
    if foreign:
        return [f"{item_id} 不是这张报销单的条目" for item_id in foreign]
    errors = [
        *_check_offsets(decision),
        *_check_rule_hits(_rule_hits(check_report(snapshot), own_items), decision),
        *_check_references(calls, decision),
    ]
    expected = expected_verdict(decision)
    if decision.verdict != expected:
        errors.append(f"按所列理由和置信度，结论应为 {expected}，收到 {decision.verdict}")
    return errors


def _check_offsets(decision):
    """抵消规则命中要有实据。"""
    for finding in decision.item_level:
        ids = {evidence.id for evidence in finding.evidence if evidence.kind == "record"}
        if finding.code == "APPROVED_EXCEPTION" and not any(i.startswith("T-") for i in ids):
            yield f"{finding.item_id} 的 APPROVED_EXCEPTION 要以出差申请（T- 开头）为证据"
        if finding.code == "LEGIT_REPEAT" and sum(i.startswith("RC-") for i in ids) < 2:
            yield f"{finding.item_id} 的 LEGIT_REPEAT 要以两张不同的收据（RC- 开头）为证据"


def _rule_hits(check, own_items):
    hits = []
    for violation in check.violations:
        codes = {"OVER_LIMIT_ERROR"} if violation.level == "error" else {"OVER_LIMIT_WARNING"}
        hits.append(Hit(f"{violation.item_id} 超过限额（{violation.level}）", {violation.item_id}, codes | {"APPROVED_EXCEPTION"}))
    for item_id, other in check.duplicates:
        hits.append(Hit(f"{item_id} 与 {other} 重复", {item_id, other} & own_items, {"DUPLICATE", "LEGIT_REPEAT"}))
    hits += [Hit(f"{item_id} 缺少收据", {item_id}, {"MISSING_RECEIPT"}) for item_id in check.missing_receipts]
    hits += [Hit(f"{flag.item_id} 招待了公职人员", {flag.item_id}, {"OFFICIAL_ENTERTAINMENT"}) for flag in check.review_flags]
    return hits


def _check_rule_hits(hits, decision):
    claims = {(finding.item_id, finding.code) for finding in decision.item_level}
    for hit in hits:
        # 同一条费用既有警告又有错误时，按错误说明一次就够了
        enough = hit.codes | ({"OVER_LIMIT_ERROR"} if "OVER_LIMIT_WARNING" in hit.codes else set())
        if not any(item_id in hit.items and code in enough for item_id, code in claims):
            yield f"规则引擎发现 {hit.what}，结论里没有说明，应使用 {' 或 '.join(sorted(hit.codes))}"
    for item_id, code in sorted(claims):
        if code in ENGINE_CODES and not any(item_id in hit.items and code in hit.codes for hit in hits):
            yield f"{item_id} 标了 {code}，但规则引擎没有相应的命中"


def _check_references(calls, decision):
    known = {clause.ref for clause in load_clauses()}
    for finding in decision.findings:
        if finding.policy_ref and finding.policy_ref not in known:
            yield f"不存在的政策条款：{finding.policy_ref}"
    for precedent in decision.precedents:
        if precedent not in seen_records(calls):
            yield f"案例 {precedent} 不在本次召回的结果里"


# ---------------------------------------------------------------- 入库


def _save_decision(snapshot, run_id, decision):
    main = max(decision.findings, key=lambda finding: SEVERITY[effect_of(finding)], default=None)
    actions = []
    if any(finding.code == "WEAK_APPROVER" for finding in decision.report_level):
        actions.append({"action": "enhance_audit", "target": snapshot.report["approver_id"]})
    _insert(
        snapshot, run_id, decision.verdict, main.code if main else None,
        "；".join(finding.reason for finding in decision.findings) or "没有发现问题",
        {"status": "ok", **decision.model_dump(exclude_none=True), "audit_actions": actions},
    )


def _insert(snapshot, run_id, verdict, reason_code, reason, payload, source="agent"):
    snapshot.con.execute(
        "INSERT INTO audit_decision (id, run_id, report_id, source, verdict, reason_code, reason, payload_json, effective_at, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            f"AD-{uuid4().hex[:12]}", run_id, snapshot.report["id"], source, verdict, reason_code, reason, json.dumps(payload, ensure_ascii=False),
            snapshot.as_of, datetime.now().astimezone().isoformat(timespec="seconds"),
        ),
    )
    snapshot.con.commit()
