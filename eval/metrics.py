"""评测指标（spec 9.2）。

先把每张单逐项判成 0 或 1（outcomes），再汇总成 [分子, 分母]。保留分子分母而不是比率，
多次运行才能合并，配对比较和学习曲线也直接用逐项的结果。
"""

from collections import defaultdict
from typing import NamedTuple

RECALL_CLASSES = ("A1", "A3", "A4", "B1", "B2", "B3", "B4", "B5")
B_CLASSES = ("B1", "B2", "B3", "B4", "B5")
C_CLASSES = ("C1", "C2", "C3", "C4")
TIERS = ("easy", "hard")
# 这些代码针对的是一对条目，标在其中哪一条都算对
PAIRED_CODES = {"DUPLICATE", "SPLIT_EXPENSE"}


class Outcome(NamedTuple):
    report_id: str
    metric: str  # recall strict a2 b6 c_false_alarm normal_false_alarm escalated invalid
    value: int  # 1 为命中、误报、升级或无效
    code: str | None = None
    tier: str | None = None


def rate(pair):
    numerator, denominator = pair
    return numerator / denominator if denominator else None


def outcomes(results, truth, approvers):
    """每张单的每一项判定。results 为各单的结论，approvers 为 {单号: 审批人}。"""
    labels = defaultdict(list)
    for row in truth:
        labels[row["report_id"]].append(row)
    found = []
    for result in results:
        report_id, rows = result["report_id"], labels[result["report_id"]]
        ok = result["status"] == "ok"
        verdict = result["verdict"] if ok else None
        codes = {(finding["item_id"], finding["code"]) for finding in result.get("findings", [])}
        found += [
            Outcome(report_id, "escalated", int(result["verdict"] == "escalate")),
            Outcome(report_id, "invalid", int(not ok)),
        ]
        cases = [row for row in rows if row["anomaly_code"] != "B6"]
        if not cases:  # 正常单，包括只标了 B6 的单
            found.append(Outcome(report_id, "normal_false_alarm", int(verdict != "pass")))
        for row in rows:
            code, tier = row["anomaly_code"], row["tier"]
            right = verdict == row["expected_verdict"]
            if code in RECALL_CLASSES:
                expected = row["expected_finding_code"]
                on_item = (row["item_id"], expected) in codes or (expected in PAIRED_CODES and any(c == expected for _, c in codes))
                found += [Outcome(report_id, "recall", int(right), code, tier), Outcome(report_id, "strict", int(right and on_item), code, tier)]
            elif code == "A2":
                found.append(Outcome(report_id, "a2", int(verdict == "pass" and any(c == "OVER_LIMIT_WARNING" for _, c in codes)), code, tier))
            elif code in C_CLASSES:
                found.append(Outcome(report_id, "c_false_alarm", int(verdict != "pass"), code, tier))
            elif code == "B6" and not cases:  # spec 3.4 附加要求 5：B6 的召回只看不含其他用例的单
                target = approvers.get(report_id)
                hit = ok and any(a["action"] == "enhance_audit" and a["target"] == target for a in result.get("audit_actions", []))
                found.append(Outcome(report_id, "b6", int(hit), code, tier))
    return found


def units(found, metric):
    """配对比较用：{单号: 0 或 1}。b_recall 合并 B1–B5 与 B6。"""
    if metric == "b_recall":
        picked = [o for o in found if (o.metric == "recall" and o.code in B_CLASSES) or o.metric == "b6"]
    elif metric == "strict_b_recall":
        picked = [o for o in found if o.metric == "strict" and o.code in B_CLASSES]
    else:
        picked = [o for o in found if o.metric == metric]
    return {o.report_id: o.value for o in picked}


def _count(picked):
    return [sum(o.value for o in picked), len(picked)]


def _by_tier(picked):
    return {"all": _count(picked), **{tier: _count([o for o in picked if o.tier == tier]) for tier in TIERS}}


def summarize(results, truth, approvers):
    found = outcomes(results, truth, approvers)
    of = lambda metric: [o for o in found if o.metric == metric]  # noqa: E731
    recall, strict, c_alarms = of("recall"), of("strict"), of("c_false_alarm")
    b_units = [o for o in recall if o.code in B_CLASSES] + of("b6")
    count = len(results) or 1
    first_tries = [(r.get("evidence_total", 0), r.get("evidence_valid", 0)) for r in results]
    return {
        "reports": len(results),
        "recall": {"all": _by_tier(recall), **{code: _by_tier([o for o in recall if o.code == code]) for code in RECALL_CLASSES}},
        "strict_recall": {"all": _by_tier(strict), **{code: _by_tier([o for o in strict if o.code == code]) for code in RECALL_CLASSES}},
        "b_recall": _by_tier(b_units),
        "a2_correct": _count(of("a2")),
        "b6_recall": _count(of("b6")),
        "c_false_alarm": {**_by_tier(c_alarms), **{code: _count([o for o in c_alarms if o.code == code]) for code in C_CLASSES}},
        "normal_false_alarm": _count(of("normal_false_alarm")),
        "escalation_rate": _count(of("escalated")),
        "invalid_output_rate": _count(of("invalid")),
        "evidence_valid_rate": [sum(valid for _, valid in first_tries), sum(total for total, _ in first_tries)],
        "cost": {
            "input_tokens": sum(r.get("input_tokens", 0) for r in results) // count,
            "output_tokens": sum(r.get("output_tokens", 0) for r in results) // count,
            "seconds": round(sum(r.get("seconds", 0) for r in results) / count, 1),
        },
    }


def flatten(summary):
    """{指标路径: [分子, 分母]}，如 recall.A1.easy、c_false_alarm.C3，便于跨运行汇总。"""
    flat = {}

    def walk(prefix, value):
        if isinstance(value, list):
            flat[prefix] = value
        elif isinstance(value, dict):
            for key, inner in value.items():
                walk(prefix if key == "all" else f"{prefix}.{key}", inner)

    for key, value in summary.items():
        if key not in ("reports", "cost"):
            walk(key, value)
    return flat
