"""配对 bootstrap 和学习曲线（spec 9.3、9.4）。"""

import random

BOOTSTRAP_ROUNDS = 2000
STEP, WINDOW = 25, 100


def bootstrap_diff(pairs, rounds=BOOTSTRAP_ROUNDS, seed=0):
    """pairs 为同一张单在两组的结果 (a, b)，各为 0 或 1。返回 b − a 的均值和 95% 区间。

    按单重抽样，两组同进同出，单与单之间的难度差异不会算进组间差距。随机种子固定，结果可复现。
    """
    if not pairs:
        return {"diff": None, "low": None, "high": None, "units": 0}
    gaps = [b - a for a, b in pairs]
    rng, size = random.Random(seed), len(gaps)
    means = sorted(sum(rng.choices(gaps, k=size)) / size for _ in range(rounds))
    return {"diff": sum(gaps) / size, "low": means[int(rounds * 0.025)], "high": means[int(rounds * 0.975) - 1], "units": size}


def learning_curve(sequences, step=STEP, window=WINDOW):
    """每处理 step 张取一个点，统计最近 window 张的 B 类召回率和 C 类误报率。

    sequences 为各数据集按提交时间排好的单，每张是 {"b": [0/1...], "c": [0/1...]}。同一位置上，各数据集的分子分母相加。
    """
    longest = max((len(one) for one in sequences), default=0)
    points = []
    for at in range(step, longest + 1, step):
        recent = [report for one in sequences for report in one[max(0, at - window) : at]]
        b = [hit for report in recent for hit in report["b"]]
        c = [alarm for report in recent for alarm in report["c"]]
        points.append({
            "at": at, "insufficient": at < window,
            "b_units": len(b), "b_recall": sum(b) / len(b) if b else None,
            "c_units": len(c), "c_false_alarm": sum(c) / len(c) if c else None,
        })
    return points
