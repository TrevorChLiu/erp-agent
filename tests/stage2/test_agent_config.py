"""spec 2.3、6.2、6.5：DeerFlow 配置、子 agent 的工具范围和提示词。"""

import json
import re

import pytest

from deerflow_config import home
from erp_core.audit.decision import ITEM_EFFECTS, REPORT_EFFECTS

from ..stage0.contract import EXPECTED, REPO

SKILL = (REPO / "skills" / "expense-audit" / "SKILL.md").read_text(encoding="utf-8")
PROMPTS = {path.stem: path.read_text(encoding="utf-8") for path in (REPO / "deerflow_config" / "prompts").glob("*.md")}


@pytest.fixture
def generated(tmp_path):
    env = home.write_home(tmp_path / "home", tmp_path / "erp.db", "run-1", workers=4)
    root = tmp_path / "home"
    return {
        "env": env, "root": root,
        "config": json.loads((root / "config.yaml").read_text(encoding="utf-8")),
        "extensions": json.loads((root / "extensions_config.json").read_text(encoding="utf-8")),
        "agent": json.loads((root / "state" / "agents" / "expense-auditor" / "config.yaml").read_text(encoding="utf-8")),
    }


def test_only_audit_tools_are_allowed(generated, desk, start_server):
    allowed = set(generated["config"]["authorization"]["provider"]["config"]["roles"]["user"]["tools"]["allow"])
    with start_server(desk.path) as server:
        assert allowed == {"task", *server.tools()}, "允许清单与 MCP 工具不一致"
    assert generated["config"]["tools"] == [] and generated["agent"]["tool_groups"] == []


def test_subagents_cannot_submit(generated):
    agents = generated["config"]["subagents"]["custom_agents"]
    assert set(agents) == set(PROMPTS) == set(generated["agent"]["allowed_subagents"])
    for name, agent in agents.items():
        assert not {"submit_decision", "task"} & set(agent["tools"]), name
        mentioned = set(re.findall(r"`((?:get|check|submit)_\w+)`", PROMPTS[name]))
        assert mentioned <= set(agent["tools"]), f"{name} 的提示词提到了没有开放的工具"


def test_nothing_carries_over_between_reports(generated):
    config = generated["config"]
    assert config["memory"]["enabled"] is False and generated["agent"]["memory_enabled"] is False
    assert config["database"]["backend"] == "memory"


def test_no_secret_and_no_answers_in_generated_files(generated):
    assert generated["config"]["models"][0]["api_key"] == "$DEEPSEEK_API_KEY"
    for path in generated["root"].rglob("*"):
        if path.is_file():
            assert "ground_truth" not in path.read_text(encoding="utf-8"), path


def test_concurrency_fits_all_subagents(generated):
    assert generated["config"]["subagent_runtime"]["max_running"] == 3 * 4


def test_paths_point_into_the_home(generated):
    assert all(str(generated["root"].resolve()) in value for value in generated["env"].values())
    server = generated["extensions"]["mcpServers"]["erp"]
    assert server["tool_name_prefix"] is False
    assert server["env"]["RUN_ID"] == "run-1"


# ---------------------------------------------------------------- 提示词


@pytest.mark.parametrize("name", ["SKILL", *PROMPTS])
def test_prompts_do_not_reveal_the_test_design(name):
    """不能出现异常编号和难度档，否则等于把评测设计告诉了 agent。"""
    text = SKILL if name == "SKILL" else PROMPTS[name]
    leaks = re.findall(r"(?<![A-Za-z0-9])(?:%s)(?![A-Za-z0-9])" % "|".join(EXPECTED), text)
    assert not leaks and not re.search("ground_truth|埋点|困难档|简单档|测试集|评测", text)


@pytest.mark.parametrize("name", ["SKILL", *PROMPTS])
def test_examples_use_ids_that_do_not_exist(name):
    """示例里的编号如果真实存在，模型可能跑去审那一张。数据里的编号都不以 9 开头。"""
    text = SKILL if name == "SKILL" else PROMPTS[name]
    assert all(number.startswith("9") for number in re.findall(r"\b(?:R|I|T|RC|CT|CAL|AT|EMP)-(\d+)", text))


def test_skill_explains_every_code_with_the_right_effect():
    words = {"退回": "return", "升级": "escalate"}
    rows = dict(re.findall(r"^\| `([A-Z_]+)` \|.*\| ([^|]+) \|$", SKILL, re.M))
    effects = {**REPORT_EFFECTS, **ITEM_EFFECTS}
    assert rows.keys() == effects.keys()
    assert {code: words.get(text, "pass") for code, text in rows.items()} == effects


def test_example_in_skill_is_valid(desk):
    """SKILL.md 里的示例必须符合格式，大模型会照着写。"""
    from erp_core.audit.decision import Decision, expected_verdict

    blocks = re.findall(r"```json\n(.*?)```", SKILL, re.S)
    example = Decision.model_validate(json.loads(blocks[-1]))
    assert expected_verdict(example) == example.verdict
