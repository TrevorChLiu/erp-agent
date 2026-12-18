"""把 DeerFlow 的事件流整理成一次审计的过程记录：谁调用了什么、用了多少 token。"""

import json


def summarize(events):
    """返回 {"steps": [...], "usage": {...}, "answer": 最后的文字回答, "model_error": 模型接口的错误}。

    end 事件的用量只算了 lead，子 agent 的用量在各自的任务事件里，需要相加。
    """
    steps, texts, seen, subagents, task_usage = [], {}, set(), {}, {}
    usage, model_error = {"input_tokens": 0, "output_tokens": 0}, None

    def call(agent, calls):
        for item in calls or []:
            if item["id"] not in seen:
                seen.add(item["id"])
                steps.append({"agent": agent, "call": item["name"], "args": item["args"]})
                if item["name"] == "task":
                    subagents[item["id"]] = item["args"].get("subagent_type")

    for event in events:
        data = event.data
        if event.type == "messages-tuple" and data["type"] == "ai":
            texts[data["id"]] = texts.get(data["id"], "") + _text(data.get("content"))
            call("lead", data.get("tool_calls"))
            extra = data.get("additional_kwargs") or {}
            if extra.get("deerflow_error_fallback"):  # DeerFlow 把接口错误伪装成一条普通回答
                model_error = f"模型接口出错：{extra.get('error_detail') or extra.get('error_reason')}"
        elif event.type == "messages-tuple" and data["type"] == "tool":
            steps.append({"agent": "lead", "result": data.get("name"), "content": _text(data.get("content"))})
        elif event.type == "custom" and str(data.get("type", "")).startswith("task_"):
            agent = subagents.get(data["task_id"]) or data.get("description") or data["task_id"]
            subagents.setdefault(data["task_id"], agent)
            if data.get("usage"):
                task_usage[data["task_id"]] = data["usage"]  # 累计值，保留最后一次
            message = data.get("message") or {}
            if message.get("type") == "ai":
                call(agent, message.get("tool_calls"))
            elif message.get("type") == "tool":
                steps.append({"agent": agent, "result": message.get("name"), "content": _text(message.get("content"))})
            elif data["type"] not in ("task_started", "task_running"):
                steps.append({"agent": agent, "finished": data["type"], "content": _text(data.get("result") or data.get("error"))})
        elif event.type == "end":
            usage = {key: (data.get("usage") or {}).get(key, 0) for key in usage}
    for spent in task_usage.values():
        usage = {key: usage[key] + spent.get(key, 0) for key in usage}
    answers = [text for text in texts.values() if text.strip()]
    return {"steps": steps, "usage": usage, "answer": answers[-1] if answers else "", "model_error": model_error}


def foreign_reports(steps, report_id):
    """工具参数里出现的、不是正在审的单号。出现就说明 agent 可能看到了不该看的数据（spec 4.1）。"""
    used = set()
    for step in steps:
        args = step.get("args") or {}
        decision = args.get("decision")
        used |= {args.get("report_id"), decision.get("report_id") if isinstance(decision, dict) else None}
    return sorted(value for value in used - {None, report_id} if isinstance(value, str))


def _text(content):
    if isinstance(content, list):
        return "".join(part.get("text", "") if isinstance(part, dict) else str(part) for part in content)
    return content if isinstance(content, str) else json.dumps(content, ensure_ascii=False) if content else ""
