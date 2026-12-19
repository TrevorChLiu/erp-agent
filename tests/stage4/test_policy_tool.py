"""search_policy 工具和按组生成的配置（spec 4.2、9.1）。"""

import re

import pytest

from deerflow_config import home
from mcp_server import server

from ..stage0.contract import CONVENTION_WORDS, EXPECTED
from ..stage2.conftest import desk  # noqa: F401

SECTIONS = {f"{folder.name}/{path.stem}": path.read_text(encoding="utf-8") for folder in home.PROMPTS.iterdir() if folder.is_dir() for path in folder.glob("*.md")}


@pytest.mark.parametrize("group, has_policy, has_memory", [("G0", False, False), ("G1", True, False), ("G2", True, True)])
def test_each_group_gets_its_tools(desk, start_server, tmp_path, group, has_policy, has_memory):  # noqa: F811
    with start_server(desk.path, group) as running:
        registered = set(running.tools())
    assert ("search_policy" in registered) is has_policy
    assert ("recall_similar_cases" in registered) is has_memory
    home.write_home(tmp_path / "h", tmp_path / "erp.db", "r", group=group, memory_db=tmp_path / "m.db" if has_memory else None)
    assert set(home.allowed_tools(group)) == {"task", *registered}, "配置的允许清单与服务注册的工具一致"
    tools = home.subagent_tools(group)
    assert all(("search_policy" in names) is has_policy for names in tools.values()), "三个子 agent 都能查政策"


def test_groups_add_up(tmp_path):
    """G1 = G0 + 政策，G2 = G1 + 记忆，主体相同。"""
    skills = {}
    for group in home.GROUPS:
        home.write_home(tmp_path / group, tmp_path / "erp.db", "r", group=group, memory_db=tmp_path / "m.db" if group == "G2" else None)
        skills[group] = (tmp_path / group / "skills" / "custom" / home.SKILL / "SKILL.md").read_text(encoding="utf-8")
    assert skills["G2"].startswith(skills["G1"]) and skills["G1"].startswith(skills["G0"])
    assert "search_policy" in skills["G1"] and "search_policy" not in skills["G0"]
    assert "recall_similar_cases" not in skills["G1"]


@pytest.mark.parametrize("name", SECTIONS)
def test_sections_hold_no_standards_or_answers(name):
    text = SECTIONS[name]
    assert not re.findall(r"\d+(?:\.\d+)? ?(?:天|次|张|倍|点|元|%)|\d+:\d\d", text)
    assert not re.findall(r"(?<![A-Za-z0-9])(?:%s)(?![A-Za-z0-9])" % "|".join(EXPECTED), text)
    assert not re.search("|".join(("机关", "拆分", "零驳回", "从未驳回", "同意超标", *CONVENTION_WORDS)), text)


def test_search_through_mcp(desk, start_server):  # noqa: F811
    with start_server(desk.path, "G1") as running:
        found = running.call("search_policy", query="晚上加班打车回家能报销吗")
        found = [found] if isinstance(found, dict) else found
        assert found[0]["ref"] == "差旅政策 3.3" and "加班" in found[0]["text"]
        assert running.call("search_policy", query="年假一共有几天") == []
        assert running.call("search_policy", query=" ")["error"]["code"] == "INVALID_ARGUMENT"


def test_policy_ref_from_search_is_accepted(desk, monkeypatch):  # noqa: F811
    from ..stage2.conftest import finding

    [clause] = server.search_policy(query="住宿超标，有出差申请，审批备注同意超标", k=1)
    assert clause.ref == "差旅政策 3.6"
    decision = finding("OVER_LIMIT_ERROR", "I-0011", policy_ref=clause.ref)
    assert desk.submit("R-0011", "return", decision)["accepted"]
