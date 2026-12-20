"""把评测结果写成 Markdown：四组对比表、分档、配对差值、学习曲线、泄露检查和失败案例（spec 9.6、9.7）。"""

from collections import defaultdict

from eval.metrics import C_CLASSES

ROWS = (  # (名称, 指标路径)；空路径为小标题
    ("**B 类（隐藏的违规）**", None),
    ("B 类召回率", "b_recall"),
    ("　B1 行程不符", "recall.B1"), ("　B2 拆分招待", "recall.B2"), ("　B3 频繁招待", "recall.B3"),
    ("　B4 招待公职人员", "recall.B4"), ("　B5 非工作时间用车", "recall.B5"), ("　B6 审批人把关不严", "b6_recall"),
    ("B1–B5 严格召回率（代码和条目也对）", "strict_recall.B"),
    ("**A 类（规则能查出的）**", None),
    ("A1 超标", "recall.A1"), ("A3 重复", "recall.A3"), ("A4 缺收据", "recall.A4"), ("A2 小幅超标备注后通过", "a2_correct"),
    ("**C 类和正常单（越低越好）**", None),
    ("C 类误报率", "c_false_alarm"),
    *((f"　{code}", f"c_false_alarm.{code}") for code in C_CLASSES),
    ("正常单误报率", "normal_false_alarm"),
    ("**整体**", None),
    ("人工升级率", "escalation_rate"), ("证据有效率（首次提交）", "evidence_valid_rate"), ("无效输出率", "invalid_output_rate"),
)
COSTS = (("每张输入 token", "cost.input_tokens"), ("每张输出 token", "cost.output_tokens"), ("每张秒数", "cost.seconds"))


def _strict_b(table, group):
    """B1–B5 的严格召回合计。"""
    cells = [table[group].get(f"strict_recall.B{n}") for n in range(1, 6)]
    cells = [cell for cell in cells if cell]
    pooled = [sum(c["pooled"][0] for c in cells), sum(c["pooled"][1] for c in cells)]
    return {"mean": pooled[0] / pooled[1] if pooled[1] else None, "min": None, "max": None, "pooled": pooled, "runs": 1}


def _rate_cell(cell):
    if not cell or cell["mean"] is None:
        return "—"
    text = f"{cell['mean']:.0%}"
    if cell.get("runs", 1) > 1 and cell["min"] is not None:
        return f"{text}（{cell['min']:.0%}–{cell['max']:.0%}）"
    return f"{text}（{cell['pooled'][0]}/{cell['pooled'][1]}）" if "pooled" in cell else text


def _number_cell(cell, digits=0):
    if not cell:
        return "—"
    text = f"{cell['mean']:,.{digits}f}"
    return f"{text}（{cell['min']:,.{digits}f}–{cell['max']:,.{digits}f}）" if cell["runs"] > 1 else text


def _table(header, rows):
    lines = ["| " + " | ".join(header) + " |", "| " + " | ".join("---" for _ in header) + " |"]
    return lines + ["| " + " | ".join(row) + " |" for row in rows]


def render(manifest, results, groups):
    table = results["groups"]
    lines = [
        f"# 评测报告：{manifest['name']}",
        "",
        f"- 数据：{manifest['data']}（{'、'.join(manifest['datasets'])}）",
        f"- 模型：{manifest['model']}；代码 {manifest['commit']}{'（有未提交的改动）' if manifest['uncommitted_changes'] else ''}；"
        f"DeerFlow {manifest['deerflow_commit'] or '未使用'}；配置指纹 {manifest['fingerprint']}",
        "- 格式：一组只跑一次时为「比率（分子/分母）」，跑多次时为各次的「均值（最小–最大）」",
        "",
        "## 四组对比",
        "",
    ]
    rows = []
    for title, key in ROWS:
        if key is None:
            rows.append([title] + [""] * len(groups))
        elif key == "strict_recall.B":
            rows.append([title] + [_rate_cell(_strict_b(table, group)) for group in groups])
        else:
            rows.append([title] + [_rate_cell(table[group].get(key)) for group in groups])
    rows += [[title] + [_number_cell(table[group].get(key), 1 if "seconds" in key else 0) for group in groups] for title, key in COSTS]
    lines += _table(["指标", *groups], rows)

    lines += ["", "## 分难度档", ""]
    tier_rows = []
    for title, key in (("B 类召回率", "b_recall"), ("C 类误报率", "c_false_alarm")):
        for tier, name in (("easy", "简单档"), ("hard", "困难档")):
            tier_rows.append([f"{title}（{name}）"] + [_rate_cell(table[group].get(f"{key}.{tier}")) for group in groups])
    lines += _table(["指标", *groups], tier_rows)
    lines += ["", "C1 困难档、C3、C4 是没有写进政策的惯例，只能从审计员的裁决里学到，本来就是为检验记忆而设。"]

    lines += ["", "## 配对差值（后一组减前一组，95% 置信区间）", ""]
    if results["comparisons"]:
        for pair, rows_ in results["comparisons"].items():
            lines += [f"### {pair.replace('-', ' − ')}", ""]
            lines += _table(["指标", "差值", "95% 区间", "单数"], [
                [row["title"], *(("—", "—") if row["diff"] is None else (f"{row['diff']:+.1%}", f"{row['low']:+.1%} 至 {row['high']:+.1%}")), str(row["units"])]
                for row in rows_
            ])
            lines.append("")
        lines.append("按报销单配对重抽样 2000 次。召回率的差值为正是变好，误报率的差值为负是变好；区间跨过 0 说明差距不显著。")
    else:
        lines.append("这次没有可以配对比较的两组。")

    lines += ["", "## 学习曲线", ""]
    curves = results["curves"]
    if curves:
        names = list(curves)
        lines += ["![学习曲线](learning_curve.svg)", "", "每 25 张取一个点，统计最近 100 张；前 100 张样本不足。各测试集的第一次运行合并计算。", ""]
        positions = sorted({p["at"] for points in curves.values() for p in points})
        lookup = {name: {p["at"]: p for p in points} for name, points in curves.items()}
        header = ["已审张数", *(f"{n} B 召回" for n in names), *(f"{n} C 误报" for n in names), "样本"]
        point_rows = []
        for at in positions:
            cells = [str(at)]
            for key in ("b_recall", "c_false_alarm"):
                for name in names:
                    point = lookup[name].get(at)
                    cells.append("—" if not point or point[key] is None else f"{point[key]:.0%}")
            any_point = next(lookup[name][at] for name in names if at in lookup[name])
            cells.append("不足" if any_point["insufficient"] else f"B {any_point['b_units']}、C {any_point['c_units']}")
            point_rows.append(cells)
        lines += _table(header, point_rows)
    else:
        lines.append("这次没有 agent 组，不画学习曲线。")

    lines += ["", "## 泄露检查", ""]
    problems = {run_id: found for run_id, found in results["leaks"].items() if found}
    if problems:
        lines += [f"- {run_id}：{'；'.join(found[:5])}" for run_id, found in problems.items()]
    else:
        lines.append("运行时检查全部通过：运行目录里没有标准答案，只有 G2 有记忆库，没有调用白名单外的工具，没有查别的单。")
    lines.append("代码层面的检查（agent 侧代码不提标准答案、查询工具看不到结论和裁决）由 tests/stage5/test_leaks.py 完成。")

    if results["incomplete"] or results["failed"]:
        lines += ["", "## 没跑完的运行", ""]
        lines += [f"- {run_id}" for run_id in results["incomplete"]]
        lines += [f"- {run_id} 进程退出码 {code}，见 data/runs/{run_id}/console.log" for run_id, code in results["failed"].items()]
    lines += ["", "失败案例见 [failures.md](failures.md)。", ""]
    return "\n".join(lines)


def failures(loaded):
    """每组判错的单，以及 G1、G2 在同一张单上的分歧，供人工分析失败原因。"""
    lines = ["# 失败案例", ""]
    wrong_kinds = {
        "recall": "漏判", "a2": "A2 处理不对", "b6": "没指出审批人", "c_false_alarm": "误报", "normal_false_alarm": "误报", "invalid": "无效输出",
    }
    by_group = defaultdict(list)
    for entry in loaded:
        by_group[entry["run"].group].append(entry)
    for group, entries in by_group.items():
        lines += [f"## {group}", ""]
        rows = []
        for entry in entries:
            one, results = entry["run"], {r["report_id"]: r for r in entry["results"]}
            expected = defaultdict(list)
            for row in entry["truth"]:
                expected[row["report_id"]].append(f"{row['anomaly_code']}{'简' if row['tier'] == 'easy' else '难'}→{row['expected_verdict']}")
            for outcome in entry["outcomes"]:
                bad = (outcome.metric in ("recall", "a2", "b6") and not outcome.value) or (
                    outcome.metric in ("c_false_alarm", "normal_false_alarm", "invalid") and outcome.value
                )
                if bad:
                    result = results[outcome.report_id]
                    got = result["verdict"] if result["status"] == "ok" else f"{result['verdict']}（{result['status']}）"
                    rows.append([
                        f"{one.label}#{one.repeat}", outcome.report_id, wrong_kinds[outcome.metric], "、".join(expected[outcome.report_id]) or "正常→pass",
                        got, (result.get("reason") or "").replace("|", "／").replace("\n", " ")[:80],
                    ])
        lines += _table(["运行", "单号", "问题", "标准答案", "结论", "理由（节选）"], rows) if rows else ["没有判错的单。"]
        lines.append("")
    lines += _disagreements(loaded)
    return "\n".join(lines)


DISAGREEMENT_NAMES = {
    "recall": "召回", "strict": "严格召回", "a2": "A2", "b6": "B6",
    "c_false_alarm": "C 类误报", "normal_false_alarm": "正常单误报", "invalid": "无效输出",
}
WORSE_WHEN_SET = {"c_false_alarm", "normal_false_alarm", "invalid"}  # 这些值为 1 是坏事


def _disagreements(loaded):
    """同一张单上，G1、G2 有一项判定一对一错。人工升级不分对错，不算。"""
    runs = {(e["run"].group, e["run"].label, e["run"].repeat): e for e in loaded}
    lines = ["## G2 与 G1 的分歧", ""]
    found = []
    for (group, label, repeat), second in runs.items():
        first = runs.get(("G1", label, repeat))
        if group != "G2" or first is None:
            continue
        right = lambda entry: {  # noqa: E731
            (o.report_id, o.metric, o.code): bool(o.value) != (o.metric in WORSE_WHEN_SET)
            for o in entry["outcomes"] if o.metric in DISAGREEMENT_NAMES
        }
        verdicts = lambda entry: {  # noqa: E731
            r["report_id"]: r["verdict"] if r["status"] == "ok" else f"{r['verdict']}（{r['status']}）" for r in entry["results"]
        }
        a, b = right(first), right(second)
        va, vb = verdicts(first), verdicts(second)
        for key in sorted(a.keys() & b.keys()):
            if a[key] != b[key]:
                report, metric, code = key
                found.append([
                    f"{label}#{repeat}", report, DISAGREEMENT_NAMES[metric] + (f"（{code}）" if code else ""),
                    va.get(report, "—"), vb.get(report, "—"), "G2 对、G1 错" if b[key] else "G2 错、G1 对",
                ])
    if found:
        lines += _table(["运行", "单号", "判定项", "G1 结论", "G2 结论", "分歧"], found)
    else:
        lines.append("G1、G2 都跑过的单上，每一项判定的对错都相同。")
    return lines + [""]
