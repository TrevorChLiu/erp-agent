"""按类别统计判对多少（阶段 2 的初步评分，完整指标在阶段 5）。"""

import sqlite3
from collections import defaultdict
from itertools import zip_longest

NORMAL = "正常"


def load_truth(data_dir):
    con = sqlite3.connect(f"{(data_dir / 'ground_truth.db').resolve().as_uri()}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    try:
        return [dict(row) for row in con.execute("SELECT * FROM ground_truth ORDER BY report_id, anomaly_code")]
    finally:
        con.close()


def sample(report_ids, truth, count):
    """抽 count 张，各类轮流取，简单档和困难档交替，保证每类都有。"""
    tiers = defaultdict(lambda: {"easy": [], "hard": []})
    labelled = {row["report_id"] for row in truth}
    alone = {row["report_id"] for row in truth} - {row["report_id"] for row in truth if row["anomaly_code"] != "B6"}
    for row in truth:
        if row["anomaly_code"] != "B6" or row["report_id"] in alone:
            tiers[row["anomaly_code"]][row["tier"]].append(row["report_id"])
    groups = [[r for pair in zip_longest(g["easy"], g["hard"]) for r in pair if r] for _, g in sorted(tiers.items())]
    groups.append([r for r in report_ids if r not in labelled][::7])  # 正常单隔几张取一张，避免全在开头
    rounds = [r for layer in zip_longest(*groups) for r in layer if r]
    return sorted(rounds[:count])


def is_correct(row, result):
    """B6 不影响结论，看有没有建议加强审计该审批人；其余看结论是否与期望一致。"""
    if result["status"] != "ok":
        return False
    if row["anomaly_code"] == "B6":
        return any(action["action"] == "enhance_audit" for action in result["audit_actions"])
    return result["verdict"] == row["expected_verdict"]


def by_class(results, truth):
    """{类别: (判对, 总数)}。只标了 B6 的单，结论也要正确，计入正常单。"""
    labels = defaultdict(list)
    for row in truth:
        labels[row["report_id"]].append(row)
    tally = defaultdict(lambda: [0, 0])
    for result in results:
        rows = labels[result["report_id"]]
        if all(row["anomaly_code"] == "B6" for row in rows):
            rows = [*rows, {"anomaly_code": NORMAL, "expected_verdict": "pass"}]
        for row in rows:
            tally[row["anomaly_code"]][0] += is_correct(row, result)
            tally[row["anomaly_code"]][1] += 1
    return {code: tuple(tally[code]) for code in sorted(tally)}
