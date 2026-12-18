"""spec 5.1–5.3：政策引擎的每条规则。每个测试用一本内存里的小账，限额都是整数，答案可以心算。"""

import itertools
import sqlite3

import pytest

from erp_core import policy_engine
from erp_core.db import Snapshot

from ..handmade import create_schema, insert, rows

TODAY = "2026-03-20T10:00:00"  # 被审报销单的默认提交时间
LIMITS = [  # 类别、职级、城市等级、参会人类型、口径、限额（元）
    ("lodging", "P1", "tier1", None, "single", 500),
    ("lodging", "P1", "tier2", None, "single", 400),
    ("lodging", "P2", "tier1", None, "single", 800),
    ("airfare", None, None, None, "single", 2000),
    ("meal", None, None, None, "daily", 100),
    ("meal", None, None, None, "monthly", 1000),
    ("ground_transport", None, None, None, "single", 300),
    ("misc", None, None, None, "single", 10000),
    ("entertainment", None, None, "private", "single", 1000),
    ("entertainment", None, None, "official", "single", 500),
]


class Ledger:
    """一名审批人 BOSS、员工 A 和 B，上海是一线城市、杭州是二线城市。"""

    def __init__(self, limits=LIMITS):
        self.con = sqlite3.connect(":memory:")
        self.con.row_factory = sqlite3.Row
        create_schema(self.con)
        self.ids = itertools.count(1)
        insert(self.con, [
            *rows("city", "name tier", ("上海", "tier1"), ("杭州", "tier2")),
            *rows(
                "employee", "id name grade department city manager_id hired_on",
                *((name, name, grade, "销售部", "上海", boss, "2020-01-01")
                  for name, grade, boss in (("BOSS", "M1", None), ("A", "P1", "BOSS"), ("B", "P1", "BOSS"), ("SENIOR", "P2", "BOSS"))),
            ),
            *rows("attendee", "id name organization is_official", ("公职", "甲", "税务局", 1), ("企业", "乙", "公司", 0), ("未知", "丙", "单位", None)),
            *rows(
                "policy_rate", "id category grade_band city_tier attendee_type basis limit_cents warn_pct error_pct policy_ref",
                *((f"PR-{n}", category, grade, tier, guest, basis, round(limit * 100), 10, 20, f"{category}条款")
                  for n, (category, grade, tier, guest, basis, limit) in enumerate(limits)),
            ),
            *rows(
                "policy_param", "key value policy_ref",
                ("receipt_free_limit", 20000, "2.1"), ("cash_limit", 50000, "2.2"), ("entertainment_preapproval_limit", 200000, "5.2"),
            ),
        ])

    def report(self, *items, employee="A", at=TODAY, purpose="日常费用", status="manager_approved"):
        """items 为 expense() 的结果。返回报销单号；条目编号依次为 单号-1、单号-2……"""
        report_id = f"R{next(self.ids)}"
        insert(self.con, rows(
            "expense_report", "id employee_id submitted_at purpose status approver_id", (report_id, employee, at, purpose, status, "BOSS")
        ))
        for number, item in enumerate(items, 1):
            item_id, guests = f"{report_id}-{number}", item.pop("guests")
            if item.pop("receipt"):
                insert(self.con, rows("receipt", "id image_path extracted_json", (f"RC-{item_id}", "-", "{}")))
                item["receipt_id"] = f"RC-{item_id}"
            insert(self.con, [("expense_item", {"id": item_id, "report_id": report_id, **item})])
            insert(self.con, rows("expense_item_attendee", "item_id attendee_id", *((item_id, guest) for guest in guests)))
        return report_id

    def approval(self, report_id, action="approve", at="2026-03-01T00:00:00"):
        insert(self.con, rows("approval_record", "id report_id approver_id action acted_at", (f"AP{next(self.ids)}", report_id, "BOSS", action, at)))

    def check(self, report_id):
        return policy_engine.check_report(Snapshot(self.con, report_id)).model_dump()

    def violations(self, report_id):
        return [(v["item_id"], v["rule"], v["level"]) for v in self.check(report_id)["violations"]]


def expense(category, yuan, date="2026-03-10", *, receipt=True, guests=(), **fields):
    defaults = {"quantity": 1, "currency": "CNY", "payment_method": "personal", "merchant": "商户", "city": "上海", "description": "-"}
    return {"category": category, "amount_cents": round(yuan * 100), "date": date, "receipt": receipt, "guests": guests, **defaults, **fields}


@pytest.fixture
def ledger():
    return Ledger()


# ---------------------------------------------------------------- 限额与两档容差（5.1）

# 限额 100 时的边界：警告线 110，错误线 120，恰好等于不算越线
BOUNDARIES = [(100, None), (110, None), (110.01, "warning"), (120, "warning"), (120.01, "error")]


@pytest.mark.parametrize("percent, level", BOUNDARIES)
def test_single_limit(ledger, percent, level):
    report = ledger.report(expense("lodging", 5 * percent))
    assert ledger.violations(report) == ([(f"{report}-1", "lodging_single_limit", level)] if level else [])


@pytest.mark.parametrize("percent, level", BOUNDARIES)
def test_lodging_is_compared_per_night(ledger, percent, level):
    report = ledger.report(expense("lodging", 5 * percent * 3, quantity=3))
    assert ledger.violations(report) == ([(f"{report}-1", "lodging_single_limit", level)] if level else [])


@pytest.mark.parametrize("percent, level", BOUNDARIES)
def test_daily_total(ledger, percent, level):
    """记在使合计越线的那一条上，前一条没有问题。"""
    report = ledger.report(expense("meal", 50), expense("meal", percent - 50), expense("meal", 30, "2026-03-11"))
    assert ledger.violations(report) == ([(f"{report}-2", "meal_daily_limit", level)] if level else [])


@pytest.mark.parametrize("percent, level", BOUNDARIES)
def test_monthly_total(ledger, percent, level):
    """每天 100，攒到警告线 1100 为止，超出的部分全部放在最后一条。"""
    amounts = [100] * min(11, int(percent // 10))
    rest = round(percent * 10 - sum(amounts), 2)
    amounts += [rest] if rest else []
    report = ledger.report(*(expense("meal", yuan, f"2026-03-{day:02d}") for day, yuan in enumerate(amounts, 1)))
    found = [v for v in ledger.violations(report) if v[1] == "meal_monthly_limit"]
    assert found == ([(f"{report}-{len(amounts)}", "meal_monthly_limit", level)] if level else [])


def test_months_are_separate(ledger):
    march = [expense("meal", 100, f"2026-03-{day:02d}") for day in range(22, 32)]
    april = [expense("meal", 100, f"2026-04-{day:02d}") for day in range(1, 11)]
    assert ledger.violations(ledger.report(*march, *april, at="2026-04-20T10:00:00")) == []


def test_amounts_are_compared_as_integers():
    """限额 333.33 的警告线是 366.663，用浮点数或先取整都会判错。"""
    ledger = Ledger([("misc", None, None, None, "single", 333.33)])
    below, above = ledger.report(expense("misc", 366.66)), ledger.report(expense("misc", 366.67))
    assert ledger.violations(below) == []
    assert ledger.violations(above) == [(f"{above}-1", "misc_single_limit", "warning")]


def test_violation_details(ledger):
    [over] = ledger.check(ledger.report(expense("lodging", 2040, quantity=3)))["violations"]
    assert over == {
        "item_id": "R1-1", "rule": "lodging_single_limit", "level": "error", "amount": 680, "limit": 500, "threshold": 600, "policy_ref": "lodging条款",
    }
    [warned] = ledger.check(ledger.report(expense("meal", 60), expense("meal", 55), employee="B"))["violations"]
    assert (warned["amount"], warned["limit"], warned["threshold"]) == (115, 100, 110), "合计口径的 amount 是累计额"


@pytest.mark.parametrize("employee, city, limit", [("A", "上海", 500), ("A", "杭州", 400), ("SENIOR", "上海", 800)])
def test_limit_depends_on_grade_and_city(ledger, employee, city, limit):
    [violation] = ledger.check(ledger.report(expense("lodging", 5000, city=city), employee=employee))["violations"]
    assert violation["limit"] == limit


@pytest.mark.parametrize("guests, limit", [(("企业",), 1000), (("未知",), 1000), (("公职",), 500), (("企业", "公职"), 500)])
def test_entertainment_limit_depends_on_guests(ledger, guests, limit):
    [violation] = ledger.check(ledger.report(expense("entertainment", 5000, guests=guests)))["violations"]
    assert violation["limit"] == limit


def test_missing_or_ambiguous_limit_is_an_error(ledger):
    """没有限额不能当作合规。"""
    with pytest.raises(policy_engine.PolicyConfigError):
        ledger.check(ledger.report(expense("car_rental", 1)))
    ambiguous = Ledger([*LIMITS, ("misc", "P1", None, None, "single", 500)])
    with pytest.raises(policy_engine.PolicyConfigError):
        ambiguous.check(ambiguous.report(expense("misc", 1)))


# ---------------------------------------------------------------- 合计口径跨报销单


def test_total_includes_earlier_reports_only(ledger):
    ledger.report(expense("meal", 70), at="2026-03-12T10:00:00")
    current = ledger.report(expense("meal", 45))
    ledger.report(expense("meal", 45), at="2026-03-25T10:00:00")
    assert ledger.violations(current) == [(f"{current}-1", "meal_daily_limit", "warning")]  # 115，不是 160


@pytest.mark.parametrize("other", [{"status": "returned"}, {"employee": "B"}])
def test_total_ignores_returned_reports_and_other_people(ledger, other):
    ledger.report(expense("meal", 100), at="2026-03-12T10:00:00", **other)
    assert ledger.violations(ledger.report(expense("meal", 100))) == []


def test_late_submission_of_an_early_expense(ledger):
    """补交日期较早的费用导致超限，应记在补交的单上，而不是早已审过的那张。"""
    ledger.report(*(expense("meal", 100, f"2026-03-{day:02d}") for day in range(5, 15)), at="2026-03-16T10:00:00")
    late = ledger.report(*(expense("meal", 100, f"2026-03-{day:02d}") for day in (1, 2)))
    assert ledger.violations(late) == [(f"{late}-2", "meal_monthly_limit", "warning")]


def test_total_stays_flagged_after_crossing(ledger):
    """额度已经用完之后再花的钱也要命中，不能只抓越线的那一次。"""
    ledger.report(*(expense("meal", 100, f"2026-03-{day:02d}") for day in range(1, 14)), at="2026-03-16T10:00:00")
    after = ledger.report(expense("meal", 20, "2026-03-17"), expense("meal", 20, "2026-03-18"))
    assert ledger.violations(after) == [(f"{after}-1", "meal_monthly_limit", "error")]


def test_warning_then_error_in_one_report(ledger):
    report = ledger.report(expense("meal", 100), expense("meal", 15), expense("meal", 15))
    assert ledger.violations(report) == [(f"{report}-2", "meal_daily_limit", "warning"), (f"{report}-3", "meal_daily_limit", "error")]


# ---------------------------------------------------------------- 其他规则（5.2）


def test_duplicate_in_one_report(ledger):
    report = ledger.report(expense("misc", 50), expense("misc", 50), expense("misc", 50))
    assert ledger.check(report)["duplicates"] == [(f"{report}-2", f"{report}-1"), (f"{report}-3", f"{report}-1")]


def test_duplicate_across_reports_is_found_in_the_later_one(ledger):
    first = ledger.report(expense("misc", 50), at="2026-03-12T10:00:00", status="returned")
    second = ledger.report(expense("misc", 50))
    assert ledger.check(first)["duplicates"] == []
    assert ledger.check(second)["duplicates"] == [(f"{second}-1", f"{first}-1")]


@pytest.mark.parametrize("change", [
    {"yuan": 50.01}, {"date": "2026-03-11"}, {"currency": "USD"}, {"category": "ground_transport"}, {"merchant": "另一家"},
])
def test_all_five_fields_must_match(ledger, change):
    other = {"category": "misc", "yuan": 50, **change}
    assert ledger.check(ledger.report(expense("misc", 50), expense(**other)))["duplicates"] == []


def test_duplicate_needs_the_same_employee(ledger):
    ledger.report(expense("misc", 50), employee="B", at="2026-03-12T10:00:00")
    assert ledger.check(ledger.report(expense("misc", 50)))["duplicates"] == []


def test_missing_receipt(ledger):
    report = ledger.report(expense("misc", 200, receipt=False), expense("misc", 200.01, receipt=False), expense("misc", 300))
    assert ledger.check(report)["missing_receipts"] == [f"{report}-2"]


def test_cash_limit(ledger):
    report = ledger.report(
        expense("misc", 500, payment_method="cash"), expense("misc", 500.01, payment_method="cash"), expense("misc", 600),
    )
    [violation] = ledger.check(report)["violations"]
    assert violation == {
        "item_id": f"{report}-2", "rule": "cash_limit", "level": "warning", "amount": 500.01, "limit": 500, "threshold": 500, "policy_ref": "2.2",
    }


def test_official_attendee(ledger):
    report = ledger.report(*(expense("entertainment", 100 + n, guests=(guest,)) for n, guest in enumerate(("公职", "企业", "未知"))))
    assert ledger.check(report)["review_flags"] == [{"item_id": f"{report}-1", "flag": "official_attendee", "policy_ref": "entertainment条款"}]


def test_one_item_can_break_several_rules(ledger):
    report = ledger.report(expense("lodging", 700, payment_method="cash", receipt=False))
    result = ledger.check(report)
    assert {v["rule"] for v in result["violations"]} == {"lodging_single_limit", "cash_limit"}
    assert result["missing_receipts"] == [f"{report}-1"]


# ---------------------------------------------------------------- 派工提示（5.3）


@pytest.mark.parametrize("items, purpose, context, history, reasons", [
    ([expense("misc", 50)], "日常费用", False, False, []),
    ([expense("meal", 50)], "日常费用", False, False, []),
    ([expense("misc", 300, receipt=False)], "日常费用", True, True, ["has_rule_hit"]),
    ([expense("ground_transport", 50)], "日常费用", True, True, ["has_ground_transport"]),
    ([expense("entertainment", 50, guests=("企业",))], "日常费用", True, True, ["has_entertainment"]),
    ([expense("lodging", 50)], "日常费用", True, False, ["has_travel"]),
    ([expense("airfare", 50)], "日常费用", True, False, ["has_travel"]),
    ([expense("misc", 50)], "拜访老朋友", True, False, ["purpose_mentions_visit"]),
    ([expense("misc", 50)], "出差杂费", True, False, ["purpose_mentions_visit"]),
])
def test_routing_hints(ledger, items, purpose, context, history, reasons):
    hints = ledger.check(ledger.report(*(dict(i) for i in items), purpose=purpose))["routing_hints"]
    assert hints == {"context_check": context, "history_check": history, "reasons": reasons}


@pytest.mark.parametrize("approved, rejected, expected", [(14, 0, False), (15, 0, True), (15, 1, False)])
def test_routing_when_approver_never_rejects(ledger, approved, rejected, expected):
    for action, count in (("approve", approved), ("reject", rejected)):
        for _ in range(count):
            ledger.approval(ledger.report(expense("misc", 1), employee="B", at="2026-02-01T00:00:00"), action)
    hints = ledger.check(ledger.report(expense("misc", 50)))["routing_hints"]
    assert hints["history_check"] is expected
    assert ("approver_never_rejects" in hints["reasons"]) is expected


# ---------------------------------------------------------------- 依赖引擎的统计（4.3）


def test_over_limit_rates(ledger):
    """超标单指至少一条费用的单笔金额超过警告线；缺收据、合计超限都不算。"""
    early = "2026-02-01T00:00:00"
    over = ledger.report(expense("lodging", 560), expense("lodging", 700), at=early)
    fine = ledger.report(expense("lodging", 550), expense("misc", 300, receipt=False), expense("meal", 500), employee="B", at=early)
    for report in (over, fine):
        ledger.approval(report)
    ledger.approval(ledger.report(expense("lodging", 700), at=early), at="2026-03-21T00:00:00")  # 当前时点之后才审批
    insert(ledger.con, rows(
        "approval_record", "id report_id approver_id action acted_at", ("AP-X", ledger.report(expense("misc", 1), at=early), "A", "approve", early),
    ))
    stats = policy_engine.approver_stats(Snapshot(ledger.con, ledger.report(expense("misc", 1))))
    assert stats.over_limit_rate == pytest.approx(1 / 2)
    assert stats.overall_over_limit_rate == pytest.approx(1 / 3)


def test_stats_without_any_approval(ledger):
    stats = policy_engine.approver_stats(Snapshot(ledger.con, ledger.report(expense("misc", 1))))
    assert (stats.reject_rate, stats.over_limit_rate, stats.overall_over_limit_rate) == (0, 0, 0)


def test_history_counts_rule_hits(ledger):
    """每条命中的费用算一次，同时违反两条规则也只算一次。"""
    ledger.report(expense("lodging", 700, receipt=False, payment_method="cash"), expense("lodging", 100), at="2026-03-12T10:00:00")
    ledger.report(expense("misc", 300, receipt=False), at="2026-03-25T10:00:00")  # 以后才提交
    history = policy_engine.employee_history(Snapshot(ledger.con, ledger.report(expense("misc", 50), expense("misc", 50))), months=1)
    assert {(r.category, r.item_count, r.rule_hit_count) for r in history.by_month} == {("lodging", 2, 1), ("misc", 2, 1)}
