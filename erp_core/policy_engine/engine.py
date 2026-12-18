"""对一张报销单执行全部确定性规则（spec 第 5 节）。只陈述事实，不给结论。"""

from ..models import PolicyCheck, ReviewFlag, RoutingHints, Violation
from .limits import Level, Policy, level_of

PERIOD_PREFIX = {"daily": 10, "monthly": 7}  # 日期的前几位相同，就属于同一天或同一个月
DUPLICATE_FIELDS = ("amount_cents", "date", "currency", "category", "merchant")
TRAVEL = {"lodging", "airfare", "car_rental"}
VISIT_WORDS = ("客户", "拜访", "出差")
MIN_APPROVALS = 15  # 审批量达到这么多仍是零驳回，才值得查历史


def check_report(snapshot):
    policy = Policy(snapshot.con)
    visible = snapshot.expenses(snapshot.report["employee_id"])  # 按提交先后排列
    own = [e for e in visible if e["report_id"] == snapshot.report["id"]]
    earlier = [e for e in visible if e["report_id"] != snapshot.report["id"]]

    violations = _over_limits(policy, own, earlier) + _over_cash_limit(policy, own)
    duplicates = _duplicates(visible, own)
    receipt_free = policy.param("receipt_free_limit")["value"]
    missing_receipts = [e["id"] for e in own if not e["receipt_id"] and e["amount_cents"] > receipt_free]
    review_flags = [
        ReviewFlag(item_id=e["id"], flag="official_attendee", policy_ref=_any_rate(policy, e)["policy_ref"])
        for e in own if e["attendee_type"] == "official"
    ]
    has_hit = bool(violations or duplicates or missing_receipts or review_flags)
    return PolicyCheck(
        report_id=snapshot.report["id"],
        violations=violations,
        duplicates=duplicates,
        missing_receipts=missing_receipts,
        review_flags=review_flags,
        routing_hints=_routing_hints(snapshot, own, has_hit),
    )


def _over_limits(policy, own, earlier):
    """单笔限额逐条比较。合计限额从更早的单累计起，记在本单第一条达到该档的费用上。

    之前已经越线的，本单第一条就会命中，所以额度用完后继续花的钱也能发现。
    """
    violations, totals, reported = [], {}, {}
    for expense in own:
        for basis, rate in policy.rates_for(expense).items():
            if basis == "single":
                level, amount = policy.single_level(expense), expense["amount_cents"] / expense["quantity"]
            else:
                period = expense["date"][: PERIOD_PREFIX[basis]]
                key = (expense["category"], basis, period)
                if key not in totals:
                    totals[key] = sum(
                        e["amount_cents"] for e in earlier
                        if e["category"] == expense["category"] and e["date"].startswith(period) and e["report_status"] != "returned"
                    )
                totals[key] += expense["amount_cents"]
                level, amount = level_of(totals[key], rate), totals[key]
                if level <= reported.get(key, Level.OK):
                    continue
                reported[key] = level
            if level > Level.OK:
                tolerance = rate["error_pct"] if level == Level.ERROR else rate["warn_pct"]
                violations.append(Violation(
                    item_id=expense["id"],
                    rule=f"{expense['category']}_{basis}_limit",
                    level=level.name.lower(),
                    amount=_yuan(amount),
                    limit=_yuan(rate["limit_cents"]),
                    threshold=_yuan(rate["limit_cents"] * (100 + tolerance) / 100),
                    policy_ref=rate["policy_ref"],
                ))
    return violations


def _over_cash_limit(policy, own):
    limit = policy.param("cash_limit")
    return [
        Violation(
            item_id=e["id"], rule="cash_limit", level="warning", amount=_yuan(e["amount_cents"]),
            limit=_yuan(limit["value"]), threshold=_yuan(limit["value"]), policy_ref=limit["policy_ref"],
        )
        for e in own if e["payment_method"] == "cash" and e["amount_cents"] > limit["value"]
    ]


def _duplicates(visible, own):
    """本单的费用与更早的费用五项全部相同时，列出 (本单条目, 最早的那一条)。"""
    first, pairs, own_ids = {}, [], {e["id"] for e in own}
    for expense in visible:
        original = first.setdefault(tuple(expense[field] for field in DUPLICATE_FIELDS), expense)
        if original is not expense and expense["id"] in own_ids:
            pairs.append((expense["id"], original["id"]))
    return pairs


def _any_rate(policy, expense):
    return next(iter(policy.rates_for(expense).values()))


def _routing_hints(snapshot, own, has_hit):
    categories = {e["category"] for e in own}
    actions = [a["action"] for a in snapshot.approvals(snapshot.report["approver_id"])]
    facts = {  # 原因 → (是否成立, 是否需要上下文核查, 是否需要历史模式)
        "has_rule_hit": (has_hit, True, True),
        "has_entertainment": ("entertainment" in categories, True, True),
        "has_ground_transport": ("ground_transport" in categories, True, True),
        "has_travel": (bool(categories & TRAVEL), True, False),
        "purpose_mentions_visit": (any(word in snapshot.report["purpose"] for word in VISIT_WORDS), True, False),
        "approver_never_rejects": (len(actions) >= MIN_APPROVALS and "reject" not in actions, False, True),
    }
    return RoutingHints(
        context_check=any(holds and context for holds, context, _ in facts.values()),
        history_check=any(holds and history for holds, _, history in facts.values()),
        reasons=[reason for reason, (holds, _, _) in facts.items() if holds],
    )


def _yuan(cents):
    return round(cents / 100, 2)
