"""spec 9.4、9.6：一条命令跑完多组多数据集，可以续跑。"""

import json
import os
import sqlite3
import subprocess
import sys
from collections import Counter
from importlib.util import find_spec

import pytest

from eval import audit, run

from ..conftest import build
from ..handmade import create_db, rows
from ..stage0.contract import REPO
from ..stage2.conftest import RECORDS


def test_test_sets_run_three_seeds_and_repeat_the_first():
    datasets = run.datasets("test")
    assert [label for label, _ in datasets] == ["test-1001", "test-1002", "test-1003"]
    runs = run.plan(["R", "G1", "G2"], datasets, "x", repeats={"test-1001": 3})
    assert Counter(r.group for r in runs) == {"R": 3, "G1": 5, "G2": 5}, "R 组没有随机性，不必重复"
    assert sorted(r.repeat for r in runs if r.group == "G2" and r.label == "test-1001") == [1, 2, 3]
    assert len({r.run_id for r in runs}) == len(runs), "每次运行有独立的 RUN_ID"


def test_dev_set_runs_once_per_group():
    datasets = run.datasets("dev")
    assert datasets == [("dev", REPO / "data" / "dev")]
    assert [r.group for r in run.plan(["G1", "G2"], datasets, "x")] == ["G1", "G2"]


def test_each_run_gets_a_copy_of_the_business_data_only(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    create_db(source / "erp.db", [*RECORDS, *rows(
        "audit_decision", "id run_id report_id source verdict reason_code reason payload_json effective_at created_at",
        ("AD-1", "old", "R-0011", "human", "pass", None, "旧的裁决", "{}", "2026-03-20", "2026-12-01"),
    )])
    (source / "ground_truth.db").write_bytes(b"answers")
    copy = audit.prepare_data(source, tmp_path / "run")
    assert copy == tmp_path / "run" / "data" / "erp.db"
    assert not list((tmp_path / "run").rglob("ground_truth*")), "运行目录里不能有标准答案"
    with sqlite3.connect(copy) as con:
        assert con.execute("SELECT count(*) FROM audit_decision").fetchone()[0] == 0, "不带入以前的结论"
        con.execute("INSERT INTO audit_decision (id, run_id, report_id, source, verdict, reason, payload_json, effective_at, created_at) "
                    "VALUES ('AD-2', 'run', 'R-0011', 'agent', 'pass', '', '{}', '', '')")
    audit.prepare_data(source, tmp_path / "run")
    with sqlite3.connect(copy) as con:
        assert con.execute("SELECT count(*) FROM audit_decision").fetchone()[0] == 1, "续跑时不覆盖已有的副本"


def test_fingerprint_follows_the_configuration(tmp_path):
    files = [tmp_path / "a.md", tmp_path / "b.md"]
    for path in files:
        path.write_text("原文", encoding="utf-8")
    before = run.fingerprint(files)
    files[1].write_text("改过", encoding="utf-8")
    assert run.fingerprint(files) != before
    covered = {path.relative_to(REPO).as_posix() for path in run.CONFIG_FILES()}
    assert {"skills/expense-audit/SKILL.md", "erp_core/policy_rag/policy.md", "deerflow_config/home.py"} <= covered
    assert any(name.startswith("deerflow_config/prompts/memory/") for name in covered)


def test_a_results_folder_keeps_one_configuration(tmp_path):
    run.check_fingerprint(tmp_path, "a")  # 新目录
    (tmp_path / "manifest.json").write_text(json.dumps({"fingerprint": "a"}), encoding="utf-8")
    run.check_fingerprint(tmp_path, "a")
    with pytest.raises(SystemExit, match="配置"):
        run.check_fingerprint(tmp_path, "b")


def eval_run(*args, cwd=REPO):
    return subprocess.run(
        [sys.executable, "-m", "eval.run", *args], cwd=cwd, capture_output=True, text=True, encoding="utf-8",
        env={**os.environ, "PYTHONUTF8": "1"}, timeout=600,
    )


def test_rules_only_end_to_end(tmp_path):
    data = build(42, tmp_path / "data")
    done = eval_run("--groups", "R", "--data", str(data), "--name", "t", "--runs-dir", str(tmp_path / "runs"), "--out", str(tmp_path / "results"))
    assert done.returncode == 0, done.stderr[-2000:]
    out = tmp_path / "results" / "t"
    assert {"metrics.json", "report.md", "failures.md", "manifest.json"} <= {p.name for p in out.iterdir()}
    found = json.loads((out / "metrics.json").read_text(encoding="utf-8"))
    with sqlite3.connect(data / "ground_truth.db") as con:
        easy_b4 = con.execute("SELECT count(*) FROM ground_truth WHERE anomaly_code = 'B4' AND tier = 'easy'").fetchone()[0]
    assert found["groups"]["R"]["b_recall"]["pooled"][0] == easy_b4
    manifest = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["fingerprint"] and manifest["runs"] and "commit" in manifest and "deerflow_commit" in manifest
    report = (out / "report.md").read_text(encoding="utf-8")
    assert "B 类召回率" in report and "泄露检查" in report


@pytest.mark.skipif(find_spec("deerflow") is not None, reason="装了 DeerFlow 的环境不检查这一条")
def test_agent_groups_need_deerflow(tmp_path):
    done = eval_run("--groups", "G0", "--data", str(tmp_path / "none"), "--name", "t", "--runs-dir", str(tmp_path / "runs"), "--out", str(tmp_path / "results"))
    assert done.returncode != 0 and "DeerFlow" in done.stderr


O = __import__("eval.metrics", fromlist=["Outcome"]).Outcome


def entry(group, label, repeat, outcomes, results=(), submitted=None):
    return {
        "run": run.Run(label, REPO, group, repeat, f"{group}-{label}-{repeat}"), "outcomes": list(outcomes),
        "results": list(results), "submitted": submitted or {},
    }


def row(found, pair, title):
    return next(r for r in found[pair] if r["title"] == title)


def test_comparison_pairs_the_same_report_in_the_same_repeat():
    hit, miss = O("R-1", "recall", 1, "B1", "easy"), O("R-1", "recall", 0, "B1", "easy")
    found = run.compare([entry("G1", "t", 1, [miss]), entry("G1", "t", 2, [hit]), entry("G2", "t", 1, [hit]), entry("G2", "t", 2, [hit])])
    b = row(found, "G2-G1", "B 类召回率")
    assert (b["diff"], b["units"]) == (0.5, 2), "第 1 次 0→1，第 2 次 1→1"


def test_rules_only_pairs_with_every_repeat():
    found = run.compare([
        entry("R", "t", 1, [O("R-1", "recall", 0, "B1", "easy")]),
        entry("G0", "t", 1, [O("R-1", "recall", 1, "B1", "easy")]), entry("G0", "t", 2, [O("R-1", "recall", 1, "B1", "easy")]),
    ])
    b = row(found, "G0-R", "B 类召回率")
    assert (b["diff"], b["units"]) == (1.0, 2)


def test_convention_row_counts_only_unwritten_conventions():
    alarms = [O("R-1", "c_false_alarm", 1, "C1", "easy"), O("R-2", "c_false_alarm", 1, "C1", "hard"), O("R-3", "c_false_alarm", 1, "C3", "hard")]
    found = run.compare([entry("G1", "t", 1, alarms), entry("G2", "t", 1, alarms)])
    assert row(found, "G2-G1", "惯例的误报率（C1 困难档、C3、C4）")["units"] == 2
    assert row(found, "G2-G1", "C 类误报率")["units"] == 3


def test_curves_use_the_first_run_in_submission_order():
    reports = [f"R-{n:03d}" for n in range(1, 126)]
    submitted = {report: f"2026-01-01T{n:05d}" for n, report in enumerate(reports)}
    results = [{"report_id": report} for report in reversed(reports)]  # 结果的顺序与提交顺序相反
    first = entry("G2", "t", 1, [O("R-001", "recall", 1, "B1", "easy")], results, submitted)
    again = entry("G2", "t", 2, [O(report, "recall", 1, "B1", "easy") for report in reports], results, submitted)
    points = {p["at"]: p for p in run.curves([first, again])["G2"]}
    assert points[25]["b_units"] == 1, "重复的那次不算"
    assert points[125]["b_units"] == 0, "按提交时间，R-001 是第 1 张，已滑出最近 100 张"


def test_disagreements_cover_every_judgement():
    """R-0039 那种分歧：正常单 G1 通过、G2 无效输出，B、C 两类之外的差别也要列出来。"""
    from eval import report

    def results(*rows):
        return [{"report_id": r, "verdict": v, "status": s, "reason": ""} for r, v, s in rows]

    g1 = entry("G1", "t", 1, [
        O("R-1", "normal_false_alarm", 0), O("R-1", "invalid", 0), O("R-1", "escalated", 0),
        O("R-2", "recall", 1, "B1", "easy"), O("R-2", "strict", 0, "B1", "easy"),
        O("R-3", "c_false_alarm", 1, "C3", "hard"),
    ], results(("R-1", "pass", "ok"), ("R-2", "escalate", "ok"), ("R-3", "return", "ok")))
    g2 = entry("G2", "t", 1, [
        O("R-1", "normal_false_alarm", 1), O("R-1", "invalid", 1), O("R-1", "escalated", 1),
        O("R-2", "recall", 1, "B1", "easy"), O("R-2", "strict", 1, "B1", "easy"),
        O("R-3", "c_false_alarm", 1, "C3", "hard"),
    ], results(("R-1", "escalate", "system_error"), ("R-2", "escalate", "ok"), ("R-3", "return", "ok")))
    for one in (g1, g2):
        one["truth"] = []
    text = report.failures([g1, g2]).split("## G2 与 G1 的分歧")[1]
    assert "| R-1 | 正常单误报 | pass | escalate（system_error） | G2 错、G1 对 |" in text
    assert "| R-1 | 无效输出 |" in text
    assert "| R-2 | 严格召回（B1） | escalate | escalate | G2 对、G1 错 |" in text
    assert "R-3" not in text, "两组都错不算分歧"
    assert "升级" not in text, "人工升级不分对错"
    same = report.failures([g1, {**g1, "run": g2["run"]}]).split("## G2 与 G1 的分歧")[1]
    assert "对错都相同" in same


def test_memory_runs_stop_at_the_first_error():
    done = []

    def work(report_id):
        if report_id == "R-2":
            raise RuntimeError("记忆写入失败")
        done.append(report_id)
        return report_id

    with pytest.raises(RuntimeError):
        audit.run_all(work, ["R-1", "R-2", "R-3"], serial=True, workers=1)
    assert done == ["R-1"], "出错之后不能接着审 R-3"
    assert audit.run_all(lambda r: r, ["R-1", "R-2"], serial=False, workers=2) == ["R-1", "R-2"]


def test_groups_differ_only_in_the_group_flag():
    """spec 9.1：各组用同样的模型和参数，包括 lead 的步数上限。"""
    args = run.parse_args(["--groups", "G1,G2", "--data", "dev", "--limit", "50"])
    commands = [run.audit_command(one, args) for one in run.plan(args.groups, run.datasets("dev"), "x")]
    strip = lambda command: [part for part in command if part not in ("G1", "G2") and "-G1-" not in part and "-G2-" not in part]  # noqa: E731
    assert strip(commands[0]) == strip(commands[1])
    assert commands[0][commands[0].index("--recursion-limit") + 1] == str(audit.RECURSION_LIMIT) and audit.RECURSION_LIMIT > 100


class _Broken:
    """模型接口直接报错的客户端。"""

    def __init__(self, message):
        self.message = message

    def stream(self, *args, **kwargs):
        raise RuntimeError(self.message)


@pytest.mark.parametrize("code", ["401", "402"])
def test_fatal_model_errors_stop_without_recording(tmp_path, code):
    """余额不足、key 失效时再试也不会好：立即停下，不记失败、不写过程，充值后续跑会重审这张单。"""
    from types import SimpleNamespace

    args = SimpleNamespace(run_id="r", timeout=60, recursion_limit=200)
    with pytest.raises(audit.ModelUnavailable):
        audit.audit_one(_Broken(f"Error code: {code} - Insufficient Balance"), args, "R-0011", tmp_path / "erp.db", tmp_path / "run")
    assert not (tmp_path / "run").exists() and not (tmp_path / "erp.db").exists()
