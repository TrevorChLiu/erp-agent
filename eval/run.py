"""完整评测（spec 第 9 节）：一条命令跑 R、G0、G1、G2，输出对比表、置信区间、学习曲线和失败案例。

agent 组要用 DeerFlow 的 Python 运行，在本仓库根目录执行：

    <deer-flow>/backend/.venv/Scripts/python -m eval.run --groups R,G0,G1,G2 --data test
    <deer-flow>/backend/.venv/Scripts/python -m eval.run --groups G1,G2 --data dev --limit 50

每次运行是一个独立的 eval.audit 进程，有自己的 RUN_ID、数据副本和记忆库，可以并行；
各次运行的过程在 data/runs/ 下，汇总写入 eval/results/<name>/。用同一个 --name 重跑会续跑，已审完的单不再调用模型。
"""

import argparse
import json
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from importlib.util import find_spec
from pathlib import Path
from typing import NamedTuple

from deerflow_config.home import GROUPS, WITH_MEMORY, allowed_tools
from erp_core import db
from eval import chart, metrics, report, rules, score, stats
from eval.audit import RECURSION_LIMIT
from eval.provenance import CONFIG_FILES, deerflow_commit, fingerprint, git

REPO = Path(__file__).resolve().parents[1]
TEST_SEEDS = (1001, 1002, 1003)
ALL_GROUPS = ("R", *GROUPS)
COMPARED = (("R", "G0"), ("G0", "G1"), ("G1", "G2"))  # 相邻两组，后者减前者

__all__ = ["CONFIG_FILES", "fingerprint"]


class Run(NamedTuple):
    label: str  # 数据集，如 test-1001
    data: Path
    group: str
    repeat: int
    run_id: str


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description="完整评测")
    parser.add_argument("--groups", default="R,G0,G1,G2", help="逗号分隔，可选 " + "、".join(ALL_GROUPS))
    parser.add_argument("--data", default="test", help="test（三个测试集）、dev，或一个数据集目录")
    parser.add_argument("--name", default=datetime.now().strftime("%Y%m%d-%H%M%S"), help="这次评测的名字，续跑时用同一个")
    parser.add_argument("--limit", type=int, help="每个数据集按提交时间只审前 N 张")
    parser.add_argument("--extra-runs", type=int, default=2, help="测试集 1001 额外重复几次，估计模型的随机性（spec 9.4）")
    parser.add_argument("--parallel", type=int, default=3, help="同时进行几次运行")
    parser.add_argument("--workers", type=int, default=3, help="每次运行同时审几张；G2 总是一张一张审")
    parser.add_argument("--recursion-limit", type=int, default=RECURSION_LIMIT, help="lead 的最大步数，各组相同")
    parser.add_argument("--model", default="deepseek-flash")
    parser.add_argument("--api-base", default="https://api.deepseek.com")
    parser.add_argument("--runs-dir", type=Path, default=REPO / "data" / "runs")
    parser.add_argument("--out", type=Path, default=REPO / "eval" / "results")
    args = parser.parse_args(argv)
    args.groups = [group.strip() for group in args.groups.split(",") if group.strip()]
    if unknown := set(args.groups) - set(ALL_GROUPS):
        parser.error(f"没有这些组：{'、'.join(sorted(unknown))}")
    return args


def datasets(spec):
    if spec == "dev":
        return [("dev", REPO / "data" / "dev")]
    if spec == "test":
        return [(f"test-{seed}", REPO / "data" / f"test-{seed}") for seed in TEST_SEEDS]
    path = Path(spec).resolve()
    return [(path.name, path)]


def plan(groups, chosen, name, repeats=None):
    """每个数据集、每组、每次重复一次运行。R 组没有随机性，只跑一次。"""
    repeats = repeats or {}
    return [
        Run(label, path, group, n, f"{name}-{label}-{group}-{n}")
        for label, path in chosen for group in groups
        for n in range(1, (1 if group == "R" else repeats.get(label, 1)) + 1)
    ]


def check_fingerprint(out, value):
    """一个结果目录只对应一套配置。改了提示词或政策再续跑，结果会混在一起（spec 9.5）。"""
    manifest = Path(out) / "manifest.json"
    if manifest.is_file():
        before = json.loads(manifest.read_text(encoding="utf-8")).get("fingerprint")
        if before and before != value:
            sys.exit(f"{out} 是用另一套配置跑的（{before}），现在的配置是 {value}。换一个 --name 重新评测。")


def leak_problems(folder, group, records):
    """运行时的泄露检查：目录里没有标准答案、只有 G2 有记忆库、没调用白名单外的工具、没查别的单。"""
    folder = Path(folder)
    problems = [f"运行目录里有标准答案：{path.name}" for path in folder.rglob("ground_truth*")]
    if (folder / "memory.db").exists() and group not in WITH_MEMORY:
        problems.append(f"{group} 不该有记忆库")
    allowed = set(allowed_tools(group)) | {"task"} if group != "R" else set()
    for record in records:
        used = {step["call"] for step in record.get("steps", []) if "call" in step}
        if extra := used - allowed:
            problems.append(f"{record['report_id']} 调用了白名单外的工具：{'、'.join(sorted(extra))}")
        if record.get("foreign_reports"):
            problems.append(f"{record['report_id']} 查过别的单：{'、'.join(record['foreign_reports'])}")
    return problems


# ---------------------------------------------------------------- 执行


def run_rules(one, args, folder):
    with db.connect(one.data / "erp.db") as con:
        everything = [row[0] for row in con.execute("SELECT id FROM expense_report ORDER BY submitted_at")]
    reports = everything[: args.limit] if args.limit else everything
    results = rules.run(one.data / "erp.db", reports)
    _write(folder / "results.json", {"results": results})
    _write(folder / "manifest.json", {"run_id": one.run_id, "group": "R", "data": str(one.data), "reports": reports})


def audit_command(one, args):
    """各组用同样的模型、接口和参数，只有 --group 不同（spec 9.1）。"""
    return [
        sys.executable, "-m", "eval.audit", "--data", str(one.data), "--group", one.group, "--run-id", one.run_id,
        "--out-dir", str(args.runs_dir), "--model", args.model, "--api-base", args.api_base, "--workers", str(args.workers),
        "--recursion-limit", str(args.recursion_limit), *(["--limit", str(args.limit)] if args.limit else []),
    ]


def run_agent(one, args, folder):
    command = audit_command(one, args)
    folder.mkdir(parents=True, exist_ok=True)
    with open(folder / "console.log", "a", encoding="utf-8") as log:
        done = subprocess.run(command, cwd=REPO, stdout=log, stderr=subprocess.STDOUT, env={**os.environ, "PYTHONUTF8": "1"})
    return done.returncode


def execute(runs, args):
    """R 组在本进程算完；agent 组各开一个进程，失败的记下来，不影响其他运行。"""
    failed = {}
    for one in runs:
        if one.group == "R":
            run_rules(one, args, args.runs_dir / one.run_id)
    agents = [one for one in runs if one.group != "R"]

    def go(one):
        print(f"开始 {one.run_id}", flush=True)
        code = run_agent(one, args, args.runs_dir / one.run_id)
        print(f"{'完成' if code == 0 else f'失败（{code}）'} {one.run_id}", flush=True)
        return one.run_id, code

    with ThreadPoolExecutor(max(1, args.parallel)) as pool:
        failed = {run_id: code for run_id, code in pool.map(go, agents) if code}
    return failed


# ---------------------------------------------------------------- 汇总


def collect(runs, runs_dir):
    """读各次运行的结果。没跑完的运行（没有 results.json）单独列出，不计入指标。"""
    loaded, missing = [], []
    cache = {}
    for one in runs:
        folder = runs_dir / one.run_id
        saved = folder / "results.json"
        if not saved.is_file():
            missing.append(one.run_id)
            continue
        if one.label not in cache:
            with db.connect(one.data / "erp.db") as con:
                rows = con.execute("SELECT id, approver_id, submitted_at FROM expense_report").fetchall()
            cache[one.label] = (score.load_truth(one.data), {r[0]: r[1] for r in rows}, {r[0]: r[2] for r in rows})
        truth, approvers, submitted = cache[one.label]
        results = json.loads(saved.read_text(encoding="utf-8"))["results"]
        records = [json.loads(p.read_text(encoding="utf-8")) for p in sorted((folder / "traces").glob("*.json"))]
        loaded.append({
            "run": one, "results": results, "truth": truth, "submitted": submitted,
            "outcomes": metrics.outcomes(results, truth, approvers),
            "summary": metrics.summarize(results, truth, approvers),
            "leaks": leak_problems(folder, one.group, records),
        })
    return loaded, missing


def aggregate(loaded):
    """每组每项指标：各次运行比率的均值、最小、最大，以及合并后的分子分母。"""
    by_group = {}
    for entry in loaded:
        by_group.setdefault(entry["run"].group, []).append(entry)
    table = {}
    for group, entries in by_group.items():
        flats = [metrics.flatten(entry["summary"]) for entry in entries]
        row = {}
        for key in flats[0]:
            rates = [r for r in (metrics.rate(flat[key]) for flat in flats) if r is not None]
            pooled = [sum(flat[key][0] for flat in flats), sum(flat[key][1] for flat in flats)]
            row[key] = {
                "mean": sum(rates) / len(rates) if rates else None, "min": min(rates, default=None), "max": max(rates, default=None),
                "pooled": pooled, "runs": len(entries),
            }
        for key in ("input_tokens", "output_tokens", "seconds"):
            values = [entry["summary"]["cost"][key] for entry in entries]
            row[f"cost.{key}"] = {"mean": sum(values) / len(values), "min": min(values), "max": max(values), "runs": len(entries)}
        table[group] = row
    return table


# 配对比较的指标：(名称, 指标, 筛选)。C 类误报率越低越好
COMPARISONS = (
    ("B 类召回率", "b_recall", None),
    ("B 类召回率（简单档）", "b_recall", ("tier", "easy")),
    ("B 类召回率（困难档）", "b_recall", ("tier", "hard")),
    ("B1–B5 严格召回率", "strict_b_recall", None),
    ("C 类误报率", "c_false_alarm", None),
    ("惯例的误报率（C1 困难档、C3、C4）", "c_false_alarm", ("convention", None)),
    ("正常单误报率", "normal_false_alarm", None),
)


def _filtered(outcomes, rule):
    if rule is None:
        return outcomes
    kind, value = rule
    if kind == "tier":
        return [o for o in outcomes if o.tier == value]
    return [o for o in outcomes if (o.code == "C1" and o.tier == "hard") or o.code in ("C3", "C4")]


def compare(loaded):
    """相邻两组的配对 bootstrap。同一数据集、同一次重复的同一张单配成一对；R 组只有一次，与每次重复都配。"""
    runs = {(e["run"].group, e["run"].label, e["run"].repeat): e for e in loaded}
    found = {}
    for first, second in COMPARED:
        rows = []
        for title, metric, rule in COMPARISONS:
            pairs = []
            for (group, label, repeat), entry in runs.items():
                if group != second:
                    continue
                other = runs.get((first, label, 1 if first == "R" else repeat))
                if other is None:
                    continue
                a = metrics.units(_filtered(other["outcomes"], rule), metric)
                b = metrics.units(_filtered(entry["outcomes"], rule), metric)
                pairs += [(a[report], b[report]) for report in sorted(a.keys() & b.keys())]
            rows.append({"title": title, "metric": metric, **stats.bootstrap_diff(pairs)})
        if any(row["units"] for row in rows):
            found[f"{second}-{first}"] = rows
    return found


def curves(loaded):
    """G0、G1、G2 的学习曲线，各数据集的第一次运行合并计算（重复的那几次不算，免得 1001 占的分量过大）。"""
    found = {}
    for group in ("G0", "G1", "G2"):
        sequences = []
        for entry in loaded:
            if entry["run"].group != group or entry["run"].repeat != 1:
                continue
            b, c = metrics.units(entry["outcomes"], "b_recall"), metrics.units(entry["outcomes"], "c_false_alarm")
            order = sorted(entry["results"], key=lambda r: entry["submitted"][r["report_id"]])
            sequences.append([{"b": [b[r["report_id"]]] if r["report_id"] in b else [], "c": [c[r["report_id"]]] if r["report_id"] in c else []} for r in order])
        if sequences:
            found[group] = stats.learning_curve(sequences)
    return found


def main(argv=None):
    args = parse_args(argv)
    if set(args.groups) - {"R"} and find_spec("deerflow") is None:
        sys.exit("agent 组要用 DeerFlow 的 Python 运行：<deer-flow>/backend/.venv/Scripts/python -m eval.run ...")
    chosen = datasets(args.data)
    if missing := [str(path) for _, path in chosen if not (path / "erp.db").is_file()]:
        sys.exit(f"没有找到数据集：{'、'.join(missing)}。先用 erp_core.seed 生成。")
    repeats = {"test-1001": 1 + args.extra_runs} if args.data == "test" else {}
    runs = plan(args.groups, chosen, args.name, repeats)
    out = args.out / args.name
    value = fingerprint()
    check_fingerprint(out, value)
    out.mkdir(parents=True, exist_ok=True)
    manifest = {
        "name": args.name, "fingerprint": value, "commit": git("rev-parse", "HEAD"), "uncommitted_changes": bool(git("status", "--porcelain")),
        "deerflow_commit": deerflow_commit(), "model": args.model, "api_base": args.api_base, "workers": args.workers, "limit": args.limit,
        "recursion_limit": args.recursion_limit,
        "data": args.data, "datasets": {label: str(path) for label, path in chosen}, "groups": args.groups,
        "runs": [{"run_id": one.run_id, "label": one.label, "group": one.group, "repeat": one.repeat} for one in runs],
        "config_files": [path.relative_to(REPO).as_posix() for path in CONFIG_FILES()],
        "started_at": datetime.now().astimezone().isoformat(timespec="seconds"),
    }
    _write(out / "manifest.json", manifest)

    failed = execute(runs, args)
    loaded, missing = collect(runs, args.runs_dir)
    results = {
        "runs": {e["run"].run_id: {"label": e["run"].label, "group": e["run"].group, "repeat": e["run"].repeat, "summary": e["summary"]} for e in loaded},
        "groups": aggregate(loaded), "comparisons": compare(loaded), "curves": curves(loaded),
        "leaks": {e["run"].run_id: e["leaks"] for e in loaded}, "incomplete": missing, "failed": failed,
    }
    _write(out / "metrics.json", results)
    if results["curves"]:
        (out / "learning_curve.svg").write_text(chart.learning_curve_svg(results["curves"]), encoding="utf-8")
    (out / "report.md").write_text(report.render(manifest, results, [g for g in ALL_GROUPS if g in results["groups"]]), encoding="utf-8")
    (out / "failures.md").write_text(report.failures(loaded), encoding="utf-8")
    print(f"评测完成：{out / 'report.md'}")
    if missing:
        print(f"没跑完的运行：{'、'.join(missing)}，用同一个 --name 再执行一次即可续跑。")


def _write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2, default=str), encoding="utf-8")


if __name__ == "__main__":
    main()
