"""测试用的假 Provider 与工具函数。"""
from __future__ import annotations

import asyncio

from codecli.providers.base import BaseProvider, StreamChunk, ToolCallDelta, UsageInfo

FAKE_USAGE = UsageInfo(prompt_tokens=42, completion_tokens=7)
"""假 usage：prompt 42 / completion 7，供状态栏与 loop.usage 断言。"""


class FakeProvider(BaseProvider):
    """可脚本化的假 Provider（默认流式输出固定内容）。"""

    def __init__(self, chunks: list[StreamChunk] | None = None) -> None:
        self.chunks = chunks or [
            StreamChunk(reasoning="思考中"),
            StreamChunk(text="你好，"),
            StreamChunk(text="世界"),
            StreamChunk(finish_reason="stop"),
            StreamChunk(usage=FAKE_USAGE),
        ]
        self.requests: list[list] = []

    async def list_models(self) -> list[str]:
        return ["fake-model"]

    async def stream(self, messages, *, model, tools=None):
        self.requests.append(list(messages))
        for chunk in self.chunks:
            await asyncio.sleep(0)  # 让出事件循环，模拟真实流
            yield chunk


class SlowProvider(FakeProvider):
    """输出第一段后挂起的慢 Provider，用于测试中断。"""

    async def stream(self, messages, *, model, tools=None):
        self.requests.append(list(messages))
        yield StreamChunk(text="前半")
        await asyncio.sleep(3600)


class ToolCallProvider(FakeProvider):
    """第一轮流式返回一次 tool_calls，之后返回固定文本。"""

    def __init__(
        self,
        *,
        tool_name: str = "read_file",
        arguments: str = '{"path": "hello.txt"}',
        final_text: str = "文件内容是 hello",
    ) -> None:
        super().__init__()
        self.tool_name = tool_name
        self.arguments = arguments
        self.final_text = final_text
        self.tool_rounds = 1

    async def stream(self, messages, *, model, tools=None):
        self.requests.append(list(messages))
        if self.tool_rounds > 0:
            self.tool_rounds -= 1
            yield StreamChunk(
                tool_calls=[
                    ToolCallDelta(
                        index=0, id="call_1", name=self.tool_name,
                        arguments=self.arguments,
                    )
                ]
            )
            yield StreamChunk(finish_reason="tool_calls")
            return
        yield StreamChunk(text=self.final_text)
        yield StreamChunk(finish_reason="stop")
        yield StreamChunk(usage=FAKE_USAGE)


class RepeatingToolProvider(FakeProvider):
    """每次 send() 的第 1 个请求返回 tool_calls，第 2 个返回固定文本。

    与 ToolCallProvider（只触发一次）相对，用于多轮工具场景
    （如白名单：同一命令连发两轮）。
    """

    def __init__(
        self,
        *,
        tool_name: str = "read_file",
        arguments: str = '{"path": "hello.txt"}',
        final_text: str = "完成",
    ) -> None:
        super().__init__()
        self.tool_name = tool_name
        self.arguments = arguments
        self.final_text = final_text

    async def stream(self, messages, *, model, tools=None):
        self.requests.append(list(messages))
        if len(self.requests) % 2 == 1:
            yield StreamChunk(
                tool_calls=[
                    ToolCallDelta(
                        index=0,
                        id=f"call_{len(self.requests)}",
                        name=self.tool_name,
                        arguments=self.arguments,
                    )
                ]
            )
            yield StreamChunk(finish_reason="tool_calls")
            return
        yield StreamChunk(text=self.final_text)
        yield StreamChunk(finish_reason="stop")


class LoopingToolProvider(FakeProvider):
    """每轮都返回 tool_calls（用于测试轮次上限）。"""

    async def stream(self, messages, *, model, tools=None):
        self.requests.append(list(messages))
        call_id = f"call_{len(self.requests)}"
        yield StreamChunk(
            tool_calls=[
                ToolCallDelta(index=0, id=call_id, name="read_file",
                              arguments='{"path": "hello.txt"}')
            ]
        )
        yield StreamChunk(finish_reason="tool_calls")


async def wait_worker(worker) -> None:
    """等待 worker 结束（取消/失败均不抛错）。"""
    if worker is None:
        return
    try:
        await worker.wait()
    except Exception:
        pass
