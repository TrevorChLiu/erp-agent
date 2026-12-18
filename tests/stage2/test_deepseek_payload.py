"""发给 DeepSeek 的内容。需要 DeerFlow，用它的 Python 运行：

    <deer-flow>/backend/.venv/Scripts/python -m pytest tests/stage2/test_deepseek_payload.py
"""

import pytest

pytest.importorskip("deerflow", reason="需要用 DeerFlow 的 Python 运行")

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage  # noqa: E402

from deerflow_config.deepseek import PlainTextDeepSeek  # noqa: E402


def payload(*messages):
    return PlainTextDeepSeek(model="deepseek-flash", api_key="test")._get_request_payload(list(messages))["messages"]


def test_tool_results_stay_readable():
    call = AIMessage("", tool_calls=[{"name": "get_report", "args": {}, "id": "1"}], additional_kwargs={"reasoning_content": "先读单"})
    result = ToolMessage([{"type": "text", "text": '{"purpose": "赴上海拜访客户"}'}], tool_call_id="1")
    sent = payload(HumanMessage("审"), call, result)
    assert sent[-1]["content"] == '{"purpose": "赴上海拜访客户"}'
    assert sent[1]["reasoning_content"] == "先读单", "思考模式下必须把思考内容原样带回，否则接口报 400"


def test_several_blocks_are_joined():
    result = ToolMessage([{"type": "text", "text": "甲"}, {"type": "text", "text": "乙"}], tool_call_id="1")
    call = AIMessage("", tool_calls=[{"name": "get_trips", "args": {}, "id": "1"}])
    assert payload(HumanMessage("审"), call, result)[-1]["content"] == "甲\n乙"
