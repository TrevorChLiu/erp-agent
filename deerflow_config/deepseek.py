"""DeepSeek 模型类，只能在 DeerFlow 的环境里导入。

MCP 工具的结果是内容块列表。langchain-deepseek 会把整个列表再编码成一层 JSON，其中的中文全部变成
\\uXXXX 转义，模型很难读懂，token 也会增加。这里在发送前还原成普通文本。
"""

from deerflow.models.patched_deepseek import PatchedChatDeepSeek
from langchain_core.messages import ToolMessage


class PlainTextDeepSeek(PatchedChatDeepSeek):
    def _get_request_payload(self, input_, *, stop=None, **kwargs):
        messages = [_plain(message) for message in self._convert_input(input_).to_messages()]
        return super()._get_request_payload(messages, stop=stop, **kwargs)


def _plain(message):
    content = message.content
    if isinstance(message, ToolMessage) and isinstance(content, list) and all(
        isinstance(block, str) or block.get("type") == "text" for block in content
    ):
        text = "\n".join(block if isinstance(block, str) else block["text"] for block in content)
        return message.model_copy(update={"content": text})
    return message
