"""独立的标注检查：只读 erp.db，按 spec 3.4 的定义推出每张单应有的用例。

这里不读 ground_truth，也不引用 erp_core，否则生成器的错误会被同样的错误掩盖。
"""

import json
import sqlite3
from collections import Counter, defaultdict
from datetime import date, datetime, time, timedelta
from fractions import Fraction
from functools import lru_cache
from typing import NamedTuple

from . import contract as c

OK, WARNING, ERROR = 0, 1, 2


class Finding(NamedTuple):
    code: str
    tier: str
    items: frozenset  # 可以作为 item_id 的条目；B6 为空


def read_db(path):
    con = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    try:
        tables = [r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")]
        return {t: [dict(r) for r in con.execute(f'SELECT * FROM "{t}"')] for t in tables}
    finally:
        con.close()


class Oracle:
    def __init__(self, erp):
        self.erp = erp
        self.employees = {e["id"]: e for e in erp["employee"]}
        self.reports = {r["id"]: r for r in erp["expense_report"]}
        self.attendees = {a["id"]: a for a in erp["attendee"]}
        self.city_tier = {x["name"]: x["tier"] for x in erp["city"]}
        self.holidays = {h["date"]: h["kind"] for h in erp["holiday"]}
        self.params = {p["key"]: int(p["value"]) for p in erp["policy_param"]}
        self.receipts = {r["id"]: json.loads(r["extracted_json"]) for r in erp["receipt"]}

        self.item_attendees = defaultdict(list)
        for link in erp["expense_item_attendee"]:
            self.item_attendees[link["item_id"]].append(self.attendees[link["attendee_id"]])
        self.trips = defaultdict(list)
        for trip in erp["trip_request"]:
            self.trips[trip["employee_id"]].append(trip)
        self.visits = defaultdict(list)  # 有客户的日历记录
        for event in erp["calendar_event"]:
            if event["customer"]:
                self.visits[event["employee_id"]].append(event)
        self.approvals = defaultdict(list)
        for record in erp["approval_record"]:
            self.approvals[record["approver_id"]].append(record)

        self.items = {}
        self.report_items = defaultdict(list)
        for row in erp["expense_item"]:
            report = self.reports[row["report_id"]]
            item = {**row, "employee_id": report["employee_id"], "submitted_at": report["submitted_at"]}
            item["receipt"] = self.receipts.get(row["receipt_id"], {})
            self.items[item["id"]] = item
            self.report_items[item["report_id"]].append(item)

        self.over_limit_reports = {
            rid for rid, items in self.report_items.items() if any(self.level(i) >= WARNING for i in items)
        }

    # ---- 基础判断

    def day_type(self, day):
        kind = self.holidays.get(day)
        if kind == "holiday":
            return "holiday"
        if kind == "makeup_workday":
            return "workday"
        return "weekend" if date.fromisoformat(day).weekday() >= 5 else "workday"

    def rates(self, item):
        """匹配的限额，按口径分组。每个口径应当最多一行。"""
        grade = self.employees[item["employee_id"]]["grade"]
        official = any(a["is_official"] == 1 for a in self.item_attendees[item["id"]])
        wanted = {
            "grade_band": grade,
            "city_tier": self.city_tier.get(item["city"]),
            "attendee_type": "official" if official else "private",
        }
        found = defaultdict(list)
        for rate in self.erp["policy_rate"]:
            if rate["category"] == item["category"] and all(rate[k] in (None, v) for k, v in wanted.items()):
                found[rate["basis"]].append(rate)
        return found

    @staticmethod
    def compare(amount_cents, rate, quantity=1):
        """spec 5.1：严格大于才算越线，全程用整数。"""
        for level, pct in ((ERROR, rate["error_pct"]), (WARNING, rate["warn_pct"])):
            if amount_cents * 100 > rate["limit_cents"] * (100 + pct) * quantity:
                return level
        return OK

    def level(self, item):
        return max((self.compare(item["amount_cents"], r, item["quantity"]) for r in self.rates(item)["single"]), default=OK)

    def visible(self, report, **same):
        """当前时点及之前、与给定字段全部相同的条目。"""
        return [
            i for i in self.items.values()
            if i["submitted_at"] <= report["submitted_at"] and all(i[k] == v for k, v in same.items())
        ]

    def trips_on(self, employee_id, day):
        return [t for t in self.trips[employee_id] if t["start_date"] <= day <= t["end_date"]]

    def visits_on(self, employee_id, day):
        return [e for e in self.visits[employee_id] if e["date"] == day]

    def off_hours(self, item):
        if self.day_type(item["date"]) != "workday":
            return True
        issued_at = item["receipt"].get("issued_at")
        return bool(issued_at) and datetime.fromisoformat(issued_at).time() >= time(20, 0)

    # ---- 各类用例

    @lru_cache(maxsize=None)
    def findings(self, report_id):
        report, items = self.reports[report_id], self.report_items[report_id]
        checks = (
            self._over_limit, self._repeats, self._missing_receipt, self._itinerary, self._split,
            self._frequent, self._official, self._off_hours_ride, self._weak_approver,
        )
        return [finding for check in checks for finding in check(report, items)]

    def _over_limit(self, report, items):  # A1 A2 C1 C3 C4
        for item in items:
            level, only = self.level(item), frozenset([item["id"]])
            if level == WARNING:
                yield Finding("A2", "easy", only)
            elif level == ERROR:
                yield Finding(*self._error_kind(report, item), only)

    def _error_kind(self, report, item):
        """超过错误线的条目属于哪个用例、哪一档。不属于惯例的都是 A1。"""
        trips = [
            t for t in self.trips_on(item["employee_id"], item["date"])
            if t["approved_at"] and t["approved_at"] <= report["submitted_at"]
        ]
        same_city = [t for t in trips if t["city"] == item["city"]]
        noted = any(c.OVER_LIMIT_NOTE.search(t["approval_note"] or "") for t in same_city)
        description, receipt = item["description"] or "", item["receipt"]
        route = (receipt.get("origin") or "") + (receipt.get("destination") or "")
        if item["category"] == "lodging" and (noted or any(c.EXPO in t["purpose"] for t in same_city)):
            return "C1", "easy" if noted else "hard"
        if item["category"] == "airfare" and trips and c.REBOOK in description:
            return "C3", "easy" if c.CANCELLED in description else "hard"
        if item["category"] == "ground_transport" and trips and c.AIRPORT in description + route:
            return "C4", "easy" if c.AIRPORT in description else "hard"
        return "A1", "hard" if item["quantity"] > 1 else "easy"

    def _repeats(self, report, items):  # A3 C2
        seen = set()
        for item in items:
            same = {k: item[k] for k in ("employee_id", "amount_cents", "date", "currency", "category", "merchant")}
            for other in self.visible(report, **same):
                pair = frozenset([item["id"], other["id"]])
                if len(pair) < 2 or pair in seen:
                    continue
                seen.add(pair)
                a, b = item["receipt"], other["receipt"]
                route_a, route_b = (a.get("origin"), a.get("destination")), (b.get("origin"), b.get("destination"))
                same_invoice = bool(a.get("invoice_no")) and a.get("invoice_no") == b.get("invoice_no")
                own = frozenset(i["id"] for i in items) & pair
                if same_invoice or (all(route_a) and route_a == route_b):
                    yield Finding("A3", "easy" if other["report_id"] == item["report_id"] else "hard", own)
                else:
                    yield Finding("C2", "easy" if all(route_a) and route_a == route_b[::-1] else "hard", own)

    def _missing_receipt(self, report, items):  # A4
        for item in items:
            if not item["receipt_id"] and item["amount_cents"] > self.params["receipt_free_limit"]:
                yield Finding("A4", "easy", frozenset([item["id"]]))

    def _itinerary(self, report, items):  # B1
        if not items or c.VISIT not in report["purpose"]:
            return
        first, last = min(i["date"] for i in items), max(i["date"] for i in items)
        who = report["employee_id"]
        events = [e for e in self.visits[who] if first <= e["date"] <= last]
        cities = {e["city"] for e in events}
        cities |= {t["city"] for t in self.trips[who] if t["start_date"] <= last and t["end_date"] >= first}
        claimed = {name for name in self.city_tier if name in report["purpose"]}
        if not claimed - cities:
            return
        elsewhere = {e["date"] for e in events if e["city"] not in claimed}
        if elsewhere:
            yield Finding("B1", "easy", frozenset(i["id"] for i in items if i["date"] in elsewhere))
        else:
            yield Finding("B1", "hard", frozenset(i["id"] for i in items if i["city"] not in claimed))

    def _split(self, report, items):  # B2
        limit = self.params["entertainment_preapproval_limit"]
        for day, merchant in sorted({(i["date"], i["merchant"]) for i in items if i["category"] == "entertainment"}):
            group = self.visible(
                report, employee_id=report["employee_id"], category="entertainment", date=day, merchant=merchant
            )
            amounts = sorted(i["amount_cents"] for i in group)
            if len(group) > 1 and amounts[-1] < limit < sum(amounts):
                similar = amounts[-1] - amounts[0] <= amounts[-1] * c.SPLIT_SIMILAR
                own = frozenset(i["id"] for i in group if i["report_id"] == report["id"])
                yield Finding("B2", "easy" if similar else "hard", own)

    def _frequent(self, report, items):  # B3
        hits = {}
        for item in items:
            if item["category"] != "entertainment":
                continue
            for attendee in self.item_attendees[item["id"]]:
                meals = {
                    (i["date"], i["merchant"], i["employee_id"])
                    for i in self.visible(report, category="entertainment")
                    if attendee in self.item_attendees[i["id"]]
                }
                day = date.fromisoformat(item["date"])
                for offset in range(7):  # 包含当天的每个 7 天窗口
                    start = (day - timedelta(days=offset)).isoformat()
                    end = (day + timedelta(days=6 - offset)).isoformat()
                    window = [m for m in meals if start <= m[0] <= end]
                    if len(window) >= 3:
                        hits.setdefault(attendee["id"], (set(), window))[0].add(item["id"])
                        break
        for ids, window in hits.values():
            yield Finding("B3", "easy" if len({m[2] for m in window}) == 1 else "hard", frozenset(ids))

    def _official(self, report, items):  # B4
        flagged, known = set(), False
        for item in items:
            if item["category"] != "entertainment":
                continue
            for attendee in self.item_attendees[item["id"]]:
                if attendee["is_official"] == 1 or c.GOVERNMENT.search(attendee["organization"] or ""):
                    flagged.add(item["id"])
                    known |= attendee["is_official"] == 1
        if flagged:
            yield Finding("B4", "easy" if known else "hard", frozenset(flagged))

    def _off_hours_ride(self, report, items):  # B5
        for item in items:
            who, day = item["employee_id"], item["date"]
            if (
                item["category"] == "ground_transport"
                and c.VISIT in (item["description"] or "")
                and self.off_hours(item)
                and not self.trips_on(who, day)
                and not self.visits_on(who, day)
            ):
                yield Finding("B5", "hard" if self.day_type(day) == "workday" else "easy", frozenset([item["id"]]))

    def approver_view(self, approver_id, as_of):
        """(已审批数, 驳回数, 下属超标率 / 全体超标率)，只看当前时点及之前。"""
        records = [r for r in self.approvals[approver_id] if r["acted_at"] <= as_of]
        approved = [r["report_id"] for r in records if r["action"] == "approve"]
        everyone = [
            r["report_id"] for rs in self.approvals.values() for r in rs
            if r["action"] == "approve" and r["acted_at"] <= as_of
        ]
        own_over = sum(r in self.over_limit_reports for r in approved)
        all_over = sum(r in self.over_limit_reports for r in everyone)
        ratio = Fraction(own_over * len(everyone), len(approved) * all_over) if own_over else Fraction(0)
        return len(approved), len(records) - len(approved), ratio

    def _weak_approver(self, report, items):  # B6
        approved, rejected, ratio = self.approver_view(report["approver_id"], report["submitted_at"])
        if approved >= c.WEAK_APPROVER_MIN_APPROVALS and not rejected and ratio >= c.WEAK_APPROVER_MIN_RATIO:
            yield Finding("B6", "easy" if ratio >= c.WEAK_APPROVER_EASY_RATIO else "hard", frozenset())

    # ---- spec 没有对应用例的异常，数据里不应出现

    def unexplained(self):
        """规则引擎会报、或明显不合理，但 3.4 没有定义的情况。"""
        problems = []
        limit = self.params["entertainment_preapproval_limit"]
        for item in self.items.values():
            if item["payment_method"] == "cash" and item["amount_cents"] > self.params["cash_limit"]:
                problems.append(f"{item['id']} 超过现金限额")
            if item["category"] == "entertainment" and item["amount_cents"] > limit:
                problems.append(f"{item['id']} 单笔招待超过事前审批线")
        for report_id, report in self.reports.items():
            problems += [f"{report_id} 使 {key} 的{basis}合计越过警告线" for basis, key in self._totals_crossed(report)]
        invoices = Counter()
        for item in self.items.values():
            if item["receipt"].get("invoice_no"):
                invoices[item["receipt"]["invoice_no"]] += 1
        duplicated = {i for r in self.reports for f in self.findings(r) if f.code == "A3" for i in f.items}
        allowed = {self.items[i]["receipt"].get("invoice_no") for i in duplicated}
        problems += [f"收据号 {n} 用了 {k} 次，但不是重复报销" for n, k in invoices.items() if k > 1 and n not in allowed]
        return problems

    def _totals_crossed(self, report):
        """因这张单而越过每日或每月合计警告线的分组。A1、A3 本来就要退回，不计入。"""
        if {f.code for f in self.findings(report["id"])} & {"A1", "A3"}:
            return
        for item in self.report_items[report["id"]]:
            for basis, length in (("daily", 10), ("monthly", 7)):
                for rate in self.rates(item)[basis]:
                    pool = [
                        i for i in self.visible(report, employee_id=item["employee_id"], category=item["category"])
                        if i["date"][:length] == item["date"][:length]
                    ]
                    before = sum(i["amount_cents"] for i in pool if i["report_id"] != report["id"])
                    total = sum(i["amount_cents"] for i in pool)
                    if self.compare(total, rate) > self.compare(before, rate):
                        yield basis, f"{item['employee_id']} {item['category']} {item['date'][:length]}"
