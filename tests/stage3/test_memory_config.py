"""按实验组生成的 DeerFlow 配置（spec 9.1）：记忆只对 G2 开放，SKILL.md 主体各组相同。"""

import json
import re

import pytest

from deerflow_config import home

from ..stage0.contract import CONVENTION_WORDS, EXPECTED
from ..stage2.conftest import desk  # noqa: F401

MEMORY_TOOLS = {"recall_similar_cases", "get_entity_profile", "get_active_rules"}
EXTRAS = {path.stem: path.read_text(encoding="utf-8") for path in (home.PROMPTS / "memory").glob("*.md")}


def generate(tmp_path, group):
    root = tmp_path / group
    home.write_home(root, tmp_path / "erp.db", "run-1", group=group, memory_db=tmp_path / "memory.db" if group == "G2" else None)
    return {
        "config": json.loads((root / "config.yaml").read_text(encoding="utf-8")),
        "extensions": json.loads((root / "extensions_config.json").read_text(encoding="utf-8")),
        "skill": (root / "skills" / "custom" / home.SKILL / "SKILL.md").read_text(encoding="utf-8"),
    }


def allowed(generated):
    return set(generated["config"]["authorization"]["provider"]["config"]["roles"]["user"]["tools"]["allow"])


@pytest.mark.parametrize("group", ["G0", "G1", "G2"])
def test_allowed_tools_match_what_the_server_registers(tmp_path, desk, start_server, group):  # noqa: F811
    with start_server(desk.path, group) as server:
        assert allowed(generate(tmp_path, group)) == {"task", *server.tools()}


def test_memory_only_in_g2(tmp_path):
    g0, g2 = generate(tmp_path, "G0"), generate(tmp_path, "G2")
    assert not allowed(g0) & MEMORY_TOOLS and MEMORY_TOOLS <= allowed(g2)
    assert "MEMORY_DB_PATH" not in g0["extensions"]["mcpServers"]["erp"]["env"]
    env = g2["extensions"]["mcpServers"]["erp"]["env"]
    assert (env["AUDIT_GROUP"], env["MEMORY_DB_PATH"]) == ("G2", str((tmp_path / "memory.db").resolve()))
    tools = {name: set(agent["tools"]) for name, agent in g2["config"]["subagents"]["custom_agents"].items()}
    assert {"recall_similar_cases", "get_entity_profile"} <= tools["history-check"]
    assert "get_active_rules" in tools["compliance-check"]
    assert not MEMORY_TOOLS & tools["context-check"]


def test_skill_body_is_the_same_for_every_group(tmp_path):
    g0, g2 = generate(tmp_path, "G0"), generate(tmp_path, "G2")
    assert g2["skill"].startswith(g0["skill"]) and g2["skill"] != g0["skill"]
    assert "recall_similar_cases" not in g0["skill"] and "precedents" in g2["skill"]


def test_prompts_only_mention_tools_they_can_use(tmp_path):
    for group in ("G0", "G2"):
        for name, agent in generate(tmp_path, group)["config"]["subagents"]["custom_agents"].items():
            mentioned = set(re.findall(r"`((?:get|check|submit|recall)_\w+)`", agent["system_prompt"]))
            assert mentioned <= set(agent["tools"]), (group, name)


@pytest.mark.parametrize("name", EXTRAS)
def test_memory_instructions_hold_no_standards_or_answers(name):
    text = EXTRAS[name]
    assert not re.findall(r"\d+(?:\.\d+)? ?(?:天|次|张|倍|点|元|%)", text)
    assert not re.findall(r"(?<![A-Za-z0-9])(?:%s)(?![A-Za-z0-9])" % "|".join(EXPECTED), text)
    assert not [word for word in CONVENTION_WORDS if word in text]


def test_bad_combinations_are_refused(tmp_path):
    with pytest.raises(ValueError):
        home.write_home(tmp_path / "a", tmp_path / "erp.db", "r", group="G2")
    with pytest.raises(ValueError):
        home.write_home(tmp_path / "b", tmp_path / "erp.db", "r", group="G0", memory_db=tmp_path / "m.db")
    with pytest.raises(ValueError):
        home.write_home(tmp_path / "c", tmp_path / "erp.db", "r", group="G7")
