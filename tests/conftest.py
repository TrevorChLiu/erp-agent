import asyncio
import json
import os
import queue
import subprocess
import sys
import threading
from concurrent.futures import Future
from types import SimpleNamespace

import pytest

from .stage0.contract import ALL_SEEDS, REPO
from .stage0.oracle import Oracle, read_db


def build(seed, out, **env):
    """按 spec 3.5 的命令生成一份数据集。"""
    done = subprocess.run(
        [sys.executable, "-m", "erp_core.seed", "--seed", str(seed), "--out", str(out)],
        cwd=REPO, env={**os.environ, "PYTHONUTF8": "1", **env}, capture_output=True, text=True, encoding="utf-8", timeout=300,
    )
    if done.returncode:
        pytest.fail(f"生成数据集失败（种子 {seed}）：{done.stderr.strip()[-800:]}", pytrace=False)
    missing = [name for name in ("erp.db", "ground_truth.db") if not (out / name).is_file()]
    if missing:
        pytest.fail(f"命令执行成功，但没有生成 {missing}", pytrace=False)
    return out


@pytest.fixture(scope="session", params=ALL_SEEDS, ids=lambda seed: f"seed{seed}")
def data(request, tmp_path_factory):
    """一份数据集。开发集和三个测试集都要通过同样的检查。"""
    out = build(request.param, tmp_path_factory.mktemp(f"seed{request.param}"))
    erp, truth = read_db(out / "erp.db"), read_db(out / "ground_truth.db")
    return SimpleNamespace(seed=request.param, dir=out, erp=erp, truth_tables=truth, truth=truth.get("ground_truth", []))


@pytest.fixture(scope="session")
def oracle(data):
    return Oracle(data.erp)


class Server:
    """通过 stdio 连接 mcp_server 的同步客户端，相当于 DeerFlow 的位置。"""

    def __init__(self, env, log_path):
        self.env, self.log_path = env, log_path
        self.requests, self.ready = queue.Queue(), Future()
        self.thread = threading.Thread(target=lambda: asyncio.run(self._run()), daemon=True)

    async def _run(self):
        from mcp import ClientSession, StdioServerParameters
        from mcp.client.stdio import stdio_client

        params = StdioServerParameters(command=sys.executable, args=["-m", "mcp_server.server"], env=self.env, cwd=str(REPO))
        try:
            with open(self.log_path, "w", encoding="utf-8") as log:
                async with stdio_client(params, errlog=log) as (read, write), ClientSession(read, write) as session:
                    await session.initialize()
                    self.ready.set_result(None)
                    while (request := await asyncio.to_thread(self.requests.get)) is not None:
                        method, args, reply = request
                        try:
                            reply.set_result(await getattr(session, method)(*args))
                        except Exception as error:
                            reply.set_exception(error)
        except BaseException as error:
            if not self.ready.done():
                self.ready.set_exception(error)

    def _ask(self, method, *args):
        reply = Future()
        self.requests.put((method, args, reply))
        # by_alias 让 mcp 1.x 和 2.x 返回同样的字段名
        return reply.result(timeout=30).model_dump(by_alias=True)

    def __enter__(self):
        self.thread.start()
        try:
            self.ready.result(timeout=30)
        except BaseException as error:
            log = self.log_path.read_text(encoding="utf-8").strip() if self.log_path.exists() else ""
            pytest.fail(f"MCP 服务启动失败：{log[-800:] or repr(error)}", pytrace=False)
        return self

    def __exit__(self, *_):
        self.requests.put(None)
        self.thread.join(timeout=15)

    def tools(self):
        return {tool["name"]: tool for tool in self._ask("list_tools")["tools"]}

    def call(self, tool, **args):
        result = self._ask("call_tool", tool, args)
        texts = [block["text"] for block in result["content"] if block["type"] == "text"]
        assert not result.get("isError"), f"{tool} 抛出了异常，而不是返回 error 对象：{texts}"
        structured = result.get("structuredContent")
        if structured is not None:
            return structured["result"] if set(structured) == {"result"} else structured
        values = [json.loads(text) for text in texts]
        return values[0] if len(values) == 1 else values


@pytest.fixture(scope="session")
def start_server(tmp_path_factory):
    def start(erp_db, group="G0"):
        work = tmp_path_factory.mktemp("server")
        env = {
            **os.environ, "PYTHONUTF8": "1", "ERP_DB_PATH": str(erp_db), "MEMORY_DB_PATH": str(work / "memory.db"),
            "RUN_ID": "stage0-test", "AUDIT_GROUP": group,
        }
        return Server(env, work / "server.log")

    return start
