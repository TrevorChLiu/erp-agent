"""需要政策引擎参与的历史统计：员工的规则命中次数、审批人的超标率。"""

from collections import defaultdict

from ..db import Snapshot
from ..models import ApproverStats, EmployeeHistory, MonthlySpend
from .engine import check_report
from .limits import Level, Policy


def employee_history(snapshot, months):
    """最近几个月按月份、类别的费用统计，含本单。每张单的命中按它自己提交时的时点计算。"""
    since = snapshot.months_ago(months)
    employee_id = snapshot.report["employee_id"]
    expenses = [e for e in snapshot.expenses(employee_id) if e["date"] >= since]
    flagged = set()
    for report_id in sorted({e["report_id"] for e in expenses}):
        flagged |= check_report(Snapshot(snapshot.con, report_id)).hit_items()

    groups = defaultdict(list)
    for expense in expenses:
        groups[expense["date"][:7], expense["category"]].append(expense)
    return EmployeeHistory(
        employee_id=employee_id,
        by_month=[
            MonthlySpend(
                month=month,
                category=category,
                item_count=len(group),
                total_amount=sum(e["amount_cents"] for e in group) / 100,
                rule_hit_count=sum(e["id"] in flagged for e in group),
            )
            for (month, category), group in sorted(groups.items())
        ],
    )


def approver_stats(snapshot):
    """截至当前时点的审批、驳回和下属超标情况。本单自己的审批发生在提交之后，不计入。

    超标单指至少一条费用的单笔金额超过警告线；全体包含该审批人自己。
    """
    approver_id = snapshot.report["approver_id"]
    policy = Policy(snapshot.con)
    over_limit = {e["report_id"] for e in snapshot.expenses() if policy.single_level(e) > Level.OK}

    approvals = snapshot.approvals()
    own = [a for a in approvals if a["approver_id"] == approver_id]
    approved = [a["report_id"] for a in own if a["action"] == "approve"]
    all_approved = [a["report_id"] for a in approvals if a["action"] == "approve"]
    return ApproverStats(
        approver_id=approver_id,
        approved_count=len(approved),
        rejected_count=len(own) - len(approved),
        reject_rate=_share(len(own) - len(approved), len(own)),
        over_limit_rate=_share(sum(r in over_limit for r in approved), len(approved)),
        overall_over_limit_rate=_share(sum(r in over_limit for r in all_approved), len(all_approved)),
    )


def _share(part, whole):
    return part / whole if whole else 0
