"""R 组：只用政策引擎下结论，作为基线（spec 9.1）。不调用模型。

有错误线超标、重复或缺收据为 return；否则有需要复核的标记为 escalate；否则为 pass。
"""

import time

from erp_core import db, policy_engine


def decide(snapshot):
    started = time.monotonic()
    check = policy_engine.check_report(snapshot)
    findings = [{"item_id": v.item_id, "code": "OVER_LIMIT_ERROR" if v.level == "error" else "OVER_LIMIT_WARNING"} for v in check.violations]
    findings += [{"item_id": own, "code": "DUPLICATE"} for own, _ in check.duplicates]
    findings += [{"item_id": item_id, "code": "MISSING_RECEIPT"} for item_id in check.missing_receipts]
    findings += [{"item_id": flag.item_id, "code": "OFFICIAL_ENTERTAINMENT"} for flag in check.review_flags]
    codes = {finding["code"] for finding in findings}
    if codes & {"OVER_LIMIT_ERROR", "DUPLICATE", "MISSING_RECEIPT"}:
        verdict = "return"
    elif check.review_flags:
        verdict = "escalate"
    else:
        verdict = "pass"
    return {
        "report_id": snapshot.report["id"], "verdict": verdict, "status": "ok", "reason": "、".join(sorted(codes)) or "没有命中",
        "findings": findings, "audit_actions": [], "foreign_reports": [],
        "seconds": round(time.monotonic() - started, 3), "input_tokens": 0, "output_tokens": 0, "evidence_total": 0, "evidence_valid": 0,
    }


def run(erp_db, report_ids):
    with db.connect(erp_db) as con:
        return [decide(db.Snapshot(con, report_id)) for report_id in report_ids]
