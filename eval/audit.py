"""用 DeerFlow 批量审单。必须用 DeerFlow 的 Python 运行，在本仓库根目录执行：

    <deer-flow>/backend/.venv/Scripts/python -m eval.audit --data data/dev --sample 30
    <deer-flow>/backend/.venv/Scripts/python -m eval.audit --data data/dev --group G2

API key 放在仓库根目录的 .env 里。结果写入 data/runs/<run_id>/，用同一个 --run-id 重跑会跳过已完成的单。
G2 带记忆：按提交时间一张一张审，每审完一张就模拟审计员裁决并写入记忆（spec 9.3）。
"""

import argparse
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

from dotenv import load_dotenv

from deerflow_config.home import AGENT, GROUPS, KEY_VARIABLE, REPO, SKILL, WITH_MEMORY, write_home
from erp_core import audit, db
from erp_core.memory import Memory
from eval import feedback, score, trace


def parse_args():
    parser = argparse.ArgumentParser(description="用 DeerFlow 批量审单")
    parser.add_argument("--data", type=Path, default=Path("data/dev"), help="数据集目录")
    which = parser.add_mutually_exclusive_group()
    which.add_argument("--reports", nargs="+", metavar="R-0001", help="只审这些单")
    which.add_argument("--sample", type=int, metavar="N", help="抽 N 张，每类异常都覆盖")
    parser.add_argument("--group", default="G0", choices=GROUPS, help="实验组：G0 只有 agent，G1 加政策检索，G2 再加记忆")
    parser.add_argument("--model", default="deepseek-flash")
    parser.add_argument("--api-base", default="https://api.deepseek.com")
    parser.add_argument("--workers", type=int, default=3, help="同时审几张")
    parser.add_argument("--timeout", type=int, default=600, help="单张的时限，秒")
    parser.add_argument("--run-id", default=datetime.now().strftime("%Y%m%d-%H%M%S"))
    return parser.parse_args()


def check_api(api_base, model):
    """先确认 key 有效、模型存在，免得跑到一半才发现。"""
    key = os.environ.get(KEY_VARIABLE)
    if not key:
        sys.exit(f"没有找到 {KEY_VARIABLE}。把 .env.example 复制为 .env，填入 key。")
    request = urllib.request.Request(f"{api_base.rstrip('/')}/models", headers={"Authorization": f"Bearer {key}"})
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            models = [item["id"] for item in json.load(response)["data"]]
    except urllib.error.HTTPError as error:
        sys.exit(f"模型接口返回 {error.code}，请检查 key 和余额。")
    except urllib.error.URLError as error:
        sys.exit(f"连不上模型接口 {api_base}：{error.reason}")
    if model not in models:
        sys.exit(f"接口里没有模型 {model}，可用的有：{'、'.join(models)}")


def latest_decision(erp_db, run_id, report_id):
    with db.connect(erp_db) as con:
        row = con.execute(
            "SELECT * FROM audit_decision WHERE run_id = ? AND report_id = ? AND source = 'agent' ORDER BY rowid DESC LIMIT 1", (run_id, report_id)
        ).fetchone()
    return row and {**json.loads(row["payload_json"]), "verdict": row["verdict"], "reason": row["reason"]}


def audit_one(client, args, report_id, erp_db, folder):
    started, events, error = time.monotonic(), [], None
    try:
        for event in client.stream(f"/{SKILL} {report_id}", thread_id=f"{args.run_id}-{report_id}"):
            if event.type != "values":  # 每步的完整状态，太大，也用不上
                events.append(event)
            if time.monotonic() - started > args.timeout:
                error = f"超过 {args.timeout} 秒"
                break
    except Exception as problem:
        error = f"{type(problem).__name__}: {problem}"
    record = {"report_id": report_id, "seconds": round(time.monotonic() - started, 1), **trace.summarize(events)}
    record["error"] = error = error or record.pop("model_error")

    decision = latest_decision(erp_db, args.run_id, report_id)
    if decision is None:
        status, reason = ("system_error", error) if error else ("invalid_output", f"agent 没有提交结论：{record['answer'][:200]}")
        with db.connect(erp_db, writable=True) as con:
            audit.save_failure(db.Snapshot(con, report_id), args.run_id, status, reason, answer=record["answer"])
        decision = latest_decision(erp_db, args.run_id, report_id)
    record["foreign_reports"] = trace.foreign_reports(record["steps"], report_id)
    record["decision"] = decision
    _write(folder / "traces" / f"{report_id}.json", record)
    return record


def result_of(record):
    decision = record["decision"]
    return {
        "report_id": record["report_id"], "verdict": decision["verdict"], "status": decision["status"], "reason": decision["reason"],
        "audit_actions": decision.get("audit_actions", []), "foreign_reports": record["foreign_reports"],
        "seconds": record["seconds"], **record["usage"],
    }


def main():
    args = parse_args()
    load_dotenv(REPO / ".env")
    erp_db, folder = (args.data / "erp.db").resolve(), (REPO / "data" / "runs" / args.run_id)
    if not erp_db.is_file():
        sys.exit(f"没有找到 {erp_db}，先生成数据集。")
    with db.connect(erp_db) as con:
        everything = [row[0] for row in con.execute("SELECT id FROM expense_report ORDER BY submitted_at")]
    truth = score.load_truth(args.data)
    reports = args.reports or (score.sample(everything, truth, args.sample) if args.sample else everything)
    if unknown := set(reports) - set(everything):
        sys.exit(f"数据集中没有这些单：{'、'.join(sorted(unknown))}")
    memory = None
    if args.group in WITH_MEMORY:  # 记忆依赖先后顺序，只能按提交时间一张一张审
        reports = [report for report in everything if report in set(reports)]
        args.workers, memory = 1, Memory(folder / "memory.db")
        folder.mkdir(parents=True, exist_ok=True)
    check_api(args.api_base, args.model)

    os.environ.update(write_home(
        folder / "home", erp_db, args.run_id, group=args.group, memory_db=memory and memory.path,
        model=args.model, api_base=args.api_base, workers=args.workers,
    ))
    labels = {}
    for row in truth:
        labels.setdefault(row["report_id"], []).append(row)
    _write(folder / "manifest.json", {
        "run_id": args.run_id, "group": args.group, "model": args.model, "api_base": args.api_base, "data": str(args.data), "reports": reports,
        "commit": _git("rev-parse", "HEAD"), "uncommitted_changes": bool(_git("status", "--porcelain")),
        "started_at": datetime.now().astimezone().isoformat(timespec="seconds"),
    })
    # 环境变量就绪之后才能导入，DeerFlow 在导入和创建客户端时读取配置
    from deerflow.client import DeerFlowClient

    def work(report_id):
        saved = folder / "traces" / f"{report_id}.json"
        if saved.is_file():
            record = json.loads(saved.read_text(encoding="utf-8"))
        else:
            client = DeerFlowClient(agent_name=AGENT, subagent_enabled=True, thinking_enabled=True)
            record = audit_one(client, args, report_id, erp_db, folder)
            result = result_of(record)
            print(f"{report_id}  {result['verdict']:8} {result['status']:14} {record['seconds']:6.1f} 秒  {result['reason'][:60]}", flush=True)
        if memory and not feedback.already_ruled(erp_db, args.run_id, report_id):  # 中断重跑时补上没写的裁决
            feedback.give_feedback(erp_db, memory, args.run_id, report_id, labels.get(report_id, []))
        return record

    with ThreadPoolExecutor(args.workers) as pool:
        results = [result_of(record) for record in pool.map(work, reports)]
    tally = score.by_class(results, truth)
    _write(folder / "results.json", {"results": results, "by_class": tally})
    report(results, tally, folder)


def report(results, tally, folder):
    count = len(results)
    print(f"\n类别  判对/总数\n" + "\n".join(f"{code:4}  {right}/{total}" for code, (right, total) in tally.items()))
    failed = [r["report_id"] for r in results if r["status"] != "ok"]
    foreign = [r["report_id"] for r in results if r["foreign_reports"]]
    print(f"\n没有得到合格结论：{len(failed)} 张 {' '.join(failed)}")
    print(f"查询过其他单号：{len(foreign)} 张 {' '.join(foreign)}")
    print(
        f"平均每张：输入 {sum(r['input_tokens'] for r in results) // count} token，"
        f"输出 {sum(r['output_tokens'] for r in results) // count} token，{sum(r['seconds'] for r in results) / count:.0f} 秒"
    )
    print(f"详细过程：{folder}")


def _git(*command):
    return subprocess.run(["git", *command], cwd=REPO, capture_output=True, text=True).stdout.strip()


def _write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2, default=str), encoding="utf-8")


if __name__ == "__main__":
    main()
