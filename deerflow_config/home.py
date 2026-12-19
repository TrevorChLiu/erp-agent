"""生成 DeerFlow 的配置目录：模型、工具范围、lead agent、子 agent、skill 和 MCP 服务（spec 2.3）。

全部内容都由本仓库生成，不改动 DeerFlow 的目录，因此每次运行的配置都可以追溯。
"""

import json
import os
import shutil
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
AGENT, SKILL = "expense-auditor", "expense-audit"
KEY_VARIABLE = "DEEPSEEK_API_KEY"

SUBAGENTS = {  # 子 agent → (派工时给 lead 看的说明, 工具白名单)
    "compliance-check": ("合规检查：核实政策规则的命中是否成立，有没有合理依据", ["get_report", "check_report", "get_trips", "get_item"]),
    "context-check": (
        "上下文核查：比对事由、出差、日历、收据和参会人",
        ["get_report", "get_trips", "get_calendar", "get_attendee_history", "get_item"],
    ),
    "history-check": ("历史模式：审批人是否流于形式，员工是否屡次违规", ["get_report", "get_employee", "get_employee_history", "get_approver_stats"]),
}
LEAD_TOOLS = ["task", "submit_decision"]
GROUPS = ("G0", "G1", "G2")  # spec 9.1：只有 agent、加政策检索、再加记忆
WITH_POLICY, WITH_MEMORY = ("G1", "G2"), ("G2",)
# 各组额外开放的工具，lead 可以用全部
POLICY_TOOLS = {name: ["search_policy"] for name in SUBAGENTS}
MEMORY_TOOLS = {"compliance-check": ["get_active_rules"], "history-check": ["recall_similar_cases", "get_entity_profile"]}
PROMPTS = REPO / "deerflow_config" / "prompts"

SOUL = "你是财务审计员，严谨、克制，只依据记录下结论。用中文回答。收到报销单号后，按 expense-audit 技能完成审计。"


def _extras(group):
    """(提示词目录, 额外的工具) 按组叠加：G1 加政策检索，G2 再加记忆。"""
    return [("policy", POLICY_TOOLS)] * (group in WITH_POLICY) + [("memory", MEMORY_TOOLS)] * (group in WITH_MEMORY)


def subagent_tools(group):
    return {name: tools + [t for _, extra in _extras(group) for t in extra.get(name, [])] for name, (_, tools) in SUBAGENTS.items()}


def allowed_tools(group):
    extra = {tool for _, tools in _extras(group) for names in tools.values() for tool in names}
    return sorted({*LEAD_TOOLS, *(tool for tools in subagent_tools(group).values() for tool in tools), *extra})


def prompt(name, group):
    """子 agent 的说明。G1、G2 在末尾按组加上查政策、用历史案例的方法。"""
    return (PROMPTS / f"{name}.md").read_text(encoding="utf-8") + sections(name, group)


def sections(name, group):
    found = [PROMPTS / folder / f"{name}.md" for folder, _ in _extras(group)]
    return "".join(path.read_text(encoding="utf-8") for path in found if path.is_file())


def write_home(target, erp_db, run_id, *, group="G0", memory_db=None, model="deepseek-flash", api_base="https://api.deepseek.com", workers=1):
    """在 target 生成配置，返回启动 DeerFlow 所需的环境变量。API key 只写变量名，不写值。"""
    if group not in GROUPS:
        raise ValueError(f"实验组应为 {'、'.join(GROUPS)} 之一，收到 {group}")
    if (group in WITH_MEMORY) != (memory_db is not None):
        raise ValueError("只有带记忆的实验组需要、并且必须提供 memory_db")
    target = Path(target).resolve()
    _write(target / "config.yaml", _json(_config(target, model, api_base, workers, group)))  # JSON 也是合法的 YAML
    _write(target / "extensions_config.json", _json(_extensions(erp_db, run_id, group, memory_db)))
    agent = target / "state" / "agents" / AGENT
    _write(agent / "config.yaml", _json({
        "name": AGENT, "description": "费用报销审计员", "skills": [SKILL], "allowed_subagents": list(SUBAGENTS),
        "tool_groups": [], "memory_enabled": False,
    }))
    _write(agent / "SOUL.md", SOUL)
    (target / "skills" / "public").mkdir(parents=True, exist_ok=True)
    shutil.copytree(REPO / "skills" / SKILL, target / "skills" / "custom" / SKILL, dirs_exist_ok=True)
    skill = target / "skills" / "custom" / SKILL / "SKILL.md"  # SKILL.md 主体各组相同，G1、G2 在末尾加几节
    skill.write_text(skill.read_text(encoding="utf-8") + sections("lead", group), encoding="utf-8")
    return {
        "DEER_FLOW_PROJECT_ROOT": str(target),
        "DEER_FLOW_HOME": str(target / "state"),
        "DEER_FLOW_CONFIG_PATH": str(target / "config.yaml"),
        "DEER_FLOW_EXTENSIONS_CONFIG_PATH": str(target / "extensions_config.json"),
    }


def _config(target, model, api_base, workers, group):
    def thinking(state):
        return {"extra_body": {"thinking": {"type": state}}}

    return {
        "config_version": 69,
        "log_level": "warning",
        "models": [{
            "name": model,
            "use": "deerflow_config.deepseek:PlainTextDeepSeek",
            "model": model,
            "api_base": api_base,
            "api_key": f"${KEY_VARIABLE}",
            "timeout": 300.0,
            "max_retries": 2,
            "supports_thinking": True,
            "when_thinking_enabled": thinking("enabled"),
            "when_thinking_disabled": thinking("disabled"),
        }],
        # 不加载任何自带工具，再用允许清单兜底：自带的文件、命令和提问工具都不可用
        "tool_groups": [],
        "tools": [],
        "authorization": {
            "enabled": True,
            "fail_closed": True,
            "default_role": "user",
            "provider": {
                "use": "deerflow.authz.rbac:RbacAuthorizationProvider",
                "config": {"roles": {"user": {"tools": {"allow": allowed_tools(group)}}}},
            },
        },
        "sandbox": {"use": "deerflow.sandbox.local:LocalSandboxProvider"},
        # 对话只存内存，自带记忆关闭，否则上一张单的内容会影响下一张
        "database": {"backend": "memory"},
        "memory": {"enabled": False},
        "title": {"enabled": False},
        "summarization": {"enabled": False},
        "skills": {"path": str(target / "skills")},
        "subagent_runtime": {"max_running": len(SUBAGENTS) * workers},
        "subagents": {
            "custom_agents": {
                name: {
                    "description": description,
                    "system_prompt": prompt(name, group),
                    "tools": subagent_tools(group)[name],
                    "skills": [],
                    "thinking_enabled": True,
                    "max_turns": 20,
                    "timeout_seconds": 300,
                }
                for name, (description, _) in SUBAGENTS.items()
            },
        },
    }


def _extensions(erp_db, run_id, group, memory_db):
    python = REPO / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    return {
        "mcpServers": {
            "erp": {
                "enabled": True,
                "type": "stdio",
                "command": str(python),
                "args": ["-m", "mcp_server.server"],
                "cwd": str(REPO),
                "env": {
                    "ERP_DB_PATH": str(Path(erp_db).resolve()), "RUN_ID": run_id, "AUDIT_GROUP": group,
                    **({"MEMORY_DB_PATH": str(Path(memory_db).resolve())} if memory_db else {}),
                },
                "tool_name_prefix": False,  # 否则工具名会变成 erp_get_report
                "description": "报销单、员工、出差、日历和审批记录的查询，政策规则检查，提交审计结论",
            },
        },
        "skills": {},
    }


def _json(value):
    return json.dumps(value, ensure_ascii=False, indent=2)


def _write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
