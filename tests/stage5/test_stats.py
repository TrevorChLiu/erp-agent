"""spec 9.3、9.4：学习曲线和配对 bootstrap。"""

import pytest

from eval import stats


def test_identical_groups_differ_by_nothing():
    found = stats.bootstrap_diff([(1, 1), (0, 0), (1, 1)] * 10)
    assert (found["diff"], found["low"], found["high"]) == (0, 0, 0)


def test_bootstrap_brackets_the_observed_difference_and_is_repeatable():
    pairs = [(0, 1)] * 30 + [(1, 1)] * 50 + [(1, 0)] * 10 + [(0, 0)] * 10
    found = stats.bootstrap_diff(pairs)
    assert found["diff"] == pytest.approx(0.2)
    assert found["low"] < 0.2 < found["high"] and found["low"] > 0, "差距明显时区间不跨 0"
    assert stats.bootstrap_diff(pairs) == found, "固定随机种子，结果可复现"
    assert found["units"] == 100


def test_bootstrap_without_units():
    assert stats.bootstrap_diff([])["diff"] is None


def sequence(length, b_at=(), c_at=(), b_hit=(), c_alarm=()):
    """长度为 length 的一串单，在指定位置（从 1 起）放 B 类或 C 类用例。"""
    return [
        {"b": [int(n in b_hit)] if n in b_at else [], "c": [int(n in c_alarm)] if n in c_at else []}
        for n in range(1, length + 1)
    ]


def test_points_every_25_over_the_last_100():
    points = stats.learning_curve([sequence(130, b_at=(10, 60, 120), b_hit=(10, 120), c_at=(40,), c_alarm=(40,))])
    assert [p["at"] for p in points] == [25, 50, 75, 100, 125]
    assert [p["insufficient"] for p in points] == [True, True, True, False, False]
    assert points[0]["b_recall"] == 1.0 and points[0]["c_false_alarm"] is None
    at_125 = points[-1]
    assert (at_125["b_units"], at_125["b_recall"]) == (2, 0.5), "第 10 张已滑出窗口（26–125）"
    assert at_125["c_units"] == 1 and at_125["c_false_alarm"] == 1.0


def test_curves_pool_the_datasets():
    first = sequence(25, b_at=(5,), b_hit=(5,))
    second = sequence(25, b_at=(5, 6), b_hit=())
    [point] = stats.learning_curve([first, second])
    assert (point["b_units"], point["b_recall"]) == (3, pytest.approx(1 / 3))
