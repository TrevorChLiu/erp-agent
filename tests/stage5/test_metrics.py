"""spec 9.2：各项指标的定义。用手写的标准答案和结论，不经过模型。"""

import pytest

from eval import metrics

from ..stage0.contract import EXPECTED


def label(report_id, code, tier="easy", item="I-1"):
    verdict, finding = EXPECTED[code]
    return {
        "report_id": report_id, "item_id": None if code == "B6" else item, "anomaly_code": code, "tier": tier,
        "expected_verdict": verdict, "expected_finding_code": finding, "human_reason": "理由",
    }


def result(report_id, verdict="pass", *findings, status="ok", actions=(), evidence=(0, 0), tokens=(0, 0), seconds=0.0):
    return {
        "report_id": report_id, "verdict": verdict, "status": status, "reason": "", "foreign_reports": [],
        "findings": [{"item_id": item, "code": code} for item, code in findings],
        "audit_actions": [{"action": "enhance_audit", "target": target} for target in actions],
        "evidence_total": evidence[0], "evidence_valid": evidence[1],
        "input_tokens": tokens[0], "output_tokens": tokens[1], "seconds": seconds,
    }


APPROVERS = {f"R-{n}": "EMP-9" for n in range(1, 40)}


def summary(results, truth):
    return metrics.summarize(results, truth, APPROVERS)


def test_recall_by_class_and_tier():
    truth = [label("R-1", "A1", "easy"), label("R-2", "A1", "hard")]
    found = summary([result("R-1", "return"), result("R-2", "pass")], truth)
    assert found["recall"]["A1"] == {"all": [1, 2], "easy": [1, 1], "hard": [0, 1]}


def test_invalid_output_counts_as_wrong():
    truth = [label("R-1", "B1")]
    found = summary([result("R-1", "escalate", status="invalid_output")], truth)
    assert found["recall"]["B1"]["all"] == [0, 1], "没有合格结论，结论碰巧一致也不算"
    assert found["invalid_output_rate"] == [1, 1]


def test_strict_recall_needs_the_code_on_the_item():
    truth = [label("R-1", "B5", item="I-1"), label("R-2", "B5", item="I-2"), label("R-3", "A3", item="I-3")]
    found = summary([
        result("R-1", "escalate", ("I-1", "OFF_HOURS_RIDE")),
        result("R-2", "escalate", ("I-9", "OFF_HOURS_RIDE")),  # 条目不对
        result("R-3", "return", ("I-4", "DUPLICATE")),  # 重复的两条，标在另一条上也可以
    ], truth)
    assert found["strict_recall"]["B5"]["all"] == [1, 2]
    assert found["strict_recall"]["A3"]["all"] == [1, 1]
    assert found["recall"]["B5"]["all"] == [2, 2]


def test_a2_needs_pass_and_the_warning():
    truth = [label(f"R-{n}", "A2") for n in (1, 2, 3)]
    found = summary([
        result("R-1", "pass", ("I-1", "OVER_LIMIT_WARNING")),
        result("R-2", "pass"),
        result("R-3", "return", ("I-1", "OVER_LIMIT_WARNING")),
    ], truth)
    assert found["a2_correct"] == [1, 3]


def test_b6_needs_the_action_on_the_approver_and_only_counts_reports_without_other_cases():
    truth = [label("R-1", "B6"), label("R-2", "B6"), label("R-3", "B6"), label("R-4", "B6"), label("R-4", "A1")]
    found = summary([
        result("R-1", "pass", actions=["EMP-9"]),
        result("R-2", "pass", actions=["EMP-1"]),  # 指错了人
        result("R-3", "pass"),
        result("R-4", "return", actions=["EMP-9"]),
    ], truth)
    assert found["b6_recall"] == [1, 3]


def test_b_recall_merges_b1_to_b5_with_b6():
    truth = [label("R-1", "B1", "easy"), label("R-2", "B2", "hard"), label("R-3", "B6", "hard")]
    found = summary([result("R-1", "escalate"), result("R-2", "pass"), result("R-3", "pass", actions=["EMP-9"])], truth)
    assert found["b_recall"] == {"all": [2, 3], "easy": [1, 1], "hard": [1, 2]}


def test_c_false_alarms():
    truth = [label("R-1", "C3", "easy"), label("R-2", "C4", "hard"), label("R-3", "C1", "hard")]
    found = summary([
        result("R-1", "return"), result("R-2", "pass"), result("R-3", "escalate", status="system_error"),
    ], truth)
    assert found["c_false_alarm"]["all"] == [2, 3]
    assert found["c_false_alarm"]["C3"] == [1, 1] and found["c_false_alarm"]["C4"] == [0, 1]
    assert (found["c_false_alarm"]["easy"], found["c_false_alarm"]["hard"]) == ([1, 1], [1, 2])


def test_normal_reports_include_those_only_marked_b6():
    truth = [label("R-3", "B6")]
    found = summary([result("R-1", "pass"), result("R-2", "return"), result("R-3", "pass")], truth)
    assert found["normal_false_alarm"] == [1, 3]


def test_escalation_evidence_and_cost():
    found = summary([
        result("R-1", "escalate", evidence=(4, 3), tokens=(1000, 100), seconds=10),
        result("R-2", "pass", evidence=(2, 2), tokens=(3000, 300), seconds=30),
    ], [])
    assert found["escalation_rate"] == [1, 2]
    assert found["evidence_valid_rate"] == [5, 6], "按首次提交的证据条数合计"
    assert found["cost"] == {"input_tokens": 2000, "output_tokens": 200, "seconds": 20.0}


def test_outcomes_feed_the_paired_comparison():
    truth = [label("R-1", "B1"), label("R-2", "C1")]
    found = metrics.outcomes([result("R-1", "escalate"), result("R-2", "return")], truth, APPROVERS)
    assert metrics.units(found, "b_recall") == {"R-1": 1}
    assert metrics.units(found, "c_false_alarm") == {"R-2": 1}


@pytest.mark.parametrize("pair, expected", [([1, 4], 0.25), ([0, 0], None)])
def test_rate(pair, expected):
    assert metrics.rate(pair) == expected
