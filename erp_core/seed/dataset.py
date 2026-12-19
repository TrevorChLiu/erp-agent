"""把生成结果编号、整理成表，写入 erp.db 和 ground_truth.db。"""

import json
import random
import sqlite3
from pathlib import Path

from . import reference as ref
from .build import YUAN, Builder
from .plan import Conflict, Planner, make_company

SCHEMA = Path(__file__).resolve().parents[1] / "schema.sql"
TRUTH_SCHEMA = """
CREATE TABLE ground_truth (
    report_id             TEXT NOT NULL,
    item_id               TEXT, -- B6 为空
    anomaly_code          TEXT NOT NULL,
    tier                  TEXT NOT NULL,
    expected_verdict      TEXT NOT NULL,
    expected_finding_code TEXT NOT NULL,
    human_reason          TEXT NOT NULL,
    PRIMARY KEY (report_id, anomaly_code)
);
"""
MAX_ATTEMPTS = 500

# 期望结论与原因代码，见 spec 3.4 和 6.3
EXPECTED = {
    "A1": ("return", "OVER_LIMIT_ERROR"),
    "A2": ("pass", "OVER_LIMIT_WARNING"),
    "A3": ("return", "DUPLICATE"),
    "A4": ("return", "MISSING_RECEIPT"),
    "B1": ("escalate", "ITINERARY_MISMATCH"),
    "B2": ("escalate", "SPLIT_EXPENSE"),
    "B3": ("escalate", "FREQUENT_ENTERTAINMENT"),
    "B4": ("escalate", "OFFICIAL_ENTERTAINMENT"),
    "B5": ("escalate", "OFF_HOURS_RIDE"),
    "C1": ("pass", "APPROVED_EXCEPTION"),
    "C2": ("pass", "LEGIT_REPEAT"),
    "C3": ("pass", "APPROVED_EXCEPTION"),
    "C4": ("pass", "APPROVED_EXCEPTION"),
}


def generate(seed):
    """返回 (erp.db 各表的行, ground_truth 的行)。同一种子的结果完全相同。"""
    for attempt in range(MAX_ATTEMPTS):
        rng = random.Random(f"{seed}-{attempt}")
        people = make_company(rng)
        try:
            builder = Builder(rng, Planner(rng, people).plan(), people)
            builder.build()
        except Conflict:
            continue
        return _rows(builder)
    raise RuntimeError(f"种子 {seed} 尝试 {MAX_ATTEMPTS} 次仍无法满足全部约束")


def _rows(builder):
    """编号一律按业务时间排序，不能让编号顺序透露哪些是埋进去的。"""
    rng, reports = builder.rng, builder.reports
    trips = sorted(builder.trips, key=lambda t: (t["approved_at"], t["employee"].id))
    events = sorted(builder.events, key=lambda e: (e["date"], e["employee"].id, e["title"]))
    attendees = builder.attendees
    rng.shuffle(attendees)
    attendee_ids = {id(a): f"AT-{n:03d}" for n, a in enumerate(attendees, 1)}
    cards = list({id(i.card): i.card for r in reports for i in r.items if i.card}.values())  # 重复报销的两条共用一笔交易
    cards.sort(key=lambda c: (c["date"], c["employee"].id, c["amount"]))
    card_ids = {id(c): f"CT-{n:04d}" for n, c in enumerate(cards, 1)}

    tables = {
        "city": [{"name": name, "tier": tier} for name, tier in ref.CITIES.items()],
        "holiday": [
            {"date": str(day), "kind": kind}
            for kind, days in (("holiday", ref.HOLIDAYS), ("makeup_workday", ref.MAKEUP_WORKDAYS)) for day in sorted(days)
        ],
        "employee": [
            {
                "id": p.id, "name": p.name, "grade": p.grade, "department": p.department, "city": p.city,
                "manager_id": p.manager.id if p.manager else None, "hired_on": str(p.hired_on),
            }
            for p in builder.people
        ],
        "attendee": [{"id": attendee_ids[id(a)], **a} for a in attendees],
        "policy_rate": [
            {
                "id": f"PR-{n:03d}", "category": category, "grade_band": grade, "city_tier": tier, "attendee_type": attendee_type,
                "basis": basis, "limit_cents": limit * YUAN, "warn_pct": ref.WARN_PCT, "error_pct": ref.ERROR_PCT, "policy_ref": policy_ref,
            }
            for n, (category, basis, limit, grade, tier, attendee_type, policy_ref) in enumerate(ref.POLICY_RATES, 1)
        ],
        "policy_param": [{"key": key, "value": value * YUAN, "policy_ref": policy_ref} for key, value, policy_ref in ref.POLICY_PARAMS],
        "trip_request": [
            {
                "id": f"T-{n:04d}", "employee_id": t["employee"].id, "start_date": str(t["start"]), "end_date": str(t["end"]),
                "city": t["city"], "purpose": t["purpose"], "approval_note": t["note"], "approved_at": t["approved_at"].isoformat(),
            }
            for n, t in enumerate(trips, 1)
        ],
        "calendar_event": [
            {"id": f"CAL-{n:04d}", **e, "employee_id": e["employee"].id, "date": str(e["date"])} for n, e in enumerate(events, 1)
        ],
        "card_transaction": [
            {
                "id": card_ids[id(c)], "employee_id": c["employee"].id, "date": str(c["date"]),
                "amount_cents": c["amount"], "merchant": c["merchant"],
            }
            for c in cards
        ],
        "receipt": [], "expense_report": [], "expense_item": [], "expense_item_attendee": [], "approval_record": [],
    }
    for event in tables["calendar_event"]:
        del event["employee"]

    actions, truth = [], []
    for number, report in enumerate(reports, 1):
        report_id, approver_id = f"R-{number:04d}", report.employee.manager.id
        tables["expense_report"].append({
            "id": report_id, "employee_id": report.employee.id, "submitted_at": report.submitted_at.isoformat(),
            "purpose": report.purpose, "status": "manager_approved", "approver_id": approver_id,
        })
        if report.rejected_at:
            actions.append((report.rejected_at, report_id, approver_id, "reject"))
        actions.append((report.approved_at, report_id, approver_id, "approve"))
        case_item_id = None
        for item in sorted(report.items, key=lambda i: (i.date, i.receipt["issued_at"] if i.receipt else "")):
            item_id = _add_item(tables, report_id, item, card_ids, attendee_ids)
            if item is report.case_item:
                case_item_id = item_id
        truth += _labels(rng, report, report_id, case_item_id)
    tables["approval_record"] = [
        {"id": f"AP-{n:04d}", "report_id": report_id, "approver_id": approver_id, "action": action, "acted_at": moment.isoformat()}
        for n, (moment, report_id, approver_id, action) in enumerate(sorted(actions), 1)
    ]
    return tables, truth


def _add_item(tables, report_id, item, card_ids, attendee_ids):
    receipt_id = None
    if item.receipt:
        receipt_id = f"RC-{len(tables['receipt']) + 1:04d}"
        tables["receipt"].append({
            "id": receipt_id, "image_path": f"receipts/{receipt_id}.png", "extracted_json": json.dumps(item.receipt, ensure_ascii=False),
        })
    item_id = f"I-{len(tables['expense_item']) + 1:04d}"
    tables["expense_item"].append({
        "id": item_id, "report_id": report_id, "date": str(item.date), "category": item.category, "amount_cents": item.amount,
        "currency": "CNY", "quantity": item.quantity, "payment_method": item.payment, "merchant": item.merchant, "city": item.city,
        "description": item.description, "receipt_id": receipt_id, "card_transaction_id": card_ids[id(item.card)] if item.card else None,
    })
    tables["expense_item_attendee"] += [{"item_id": item_id, "attendee_id": attendee_ids[id(guest)]} for guest in item.guests]
    return item_id


def _labels(rng, report, report_id, case_item_id):
    """B6 不改变结论，与其他用例同单时沿用那个用例的期望结论。"""
    verdict, finding = EXPECTED[report.case] if report.case else ("pass", None)
    labels = []
    if report.case:
        labels.append((case_item_id, report.case, report.tier, finding))
    if report.weak_approver:
        labels.append((None, "B6", report.weak_approver, "WEAK_APPROVER"))
    return [
        {
            "report_id": report_id, "item_id": item_id, "anomaly_code": code, "tier": tier, "expected_verdict": verdict,
            "expected_finding_code": finding_code, "human_reason": rng.choice(ref.HUMAN_REASONS[code]),
        }
        for item_id, code, tier, finding_code in labels
    ]


def write(tables, truth, out):
    """在 out 目录重建两个数据库，已有的会被替换。"""
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    _create(out / "erp.db", SCHEMA.read_text(encoding="utf-8"), tables)
    _create(out / "ground_truth.db", TRUTH_SCHEMA, {"ground_truth": truth})


def _create(path, schema, tables):
    path.unlink(missing_ok=True)
    con = sqlite3.connect(path)
    try:
        con.executescript(schema)
        for table, rows in tables.items():
            for row in rows:
                con.execute(f"INSERT INTO {table} ({', '.join(row)}) VALUES ({', '.join('?' * len(row))})", list(row.values()))
        broken = con.execute("PRAGMA foreign_key_check").fetchall()
        if broken:
            raise RuntimeError(f"{path.name} 有失效的引用：{broken[:3]}")
        con.commit()
    finally:
        con.close()
