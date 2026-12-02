"""需要本地 Ollama 的工具调用端到端集成测试。

默认被 addopts 的 `-m 'not integration'` 排除；
运行：`uv run pytest -m integration`
"""
from __future__ import annotations

import pytest

from codecli.agent.loop import AgentLoop, ToolCallEvent, ToolResultEvent, TurnDone
from codecli.providers.ollama import OllamaProvider
from codecli.tools import Sandbox, ToolRegistry, default_tools

pytestmark = pytest.mark.integration

SENTINEL = "MAGIC42"


async def _pick_model(provider: OllamaProvider) -> str | None:
    try:
        models = await provider.list_models()
    except Exception:
        return None
    for preferred in ("qwen3.5:0.8b", "llama3.2:1b", "qwen3:0.6b"):
        if preferred in models:
            return preferred
    return models[0] if models else None


def _registry() -> ToolRegistry:
    registry = ToolRegistry()
    for tool in default_tools():
        registry.register(tool)
    return registry


async def test_run_command_end_to_end(tmp_path) -> None:
    """真实模型：指示其调用 run_command，验证命令输出回填历史。"""
    provider = OllamaProvider()
    model = await _pick_model(provider)
    if model is None:
        pytest.skip("本地 Ollama 未运行或没有模型")

    async def _allow(name: str, args: dict) -> bool:
        return True  # 集成测试自动放行

    loop = AgentLoop(
        provider,
        model=model,
        registry=_registry(),
        sandbox=Sandbox(tmp_path),
        approver=_allow,
    )
    try:
        events: list = []
        for _attempt in range(2):
            loop.messages.clear()
            events = [
                ev
                async for ev in loop.send(
                    "请调用 run_command 工具执行命令：echo SENTINEL43"
                    "（必须用工具执行，不要直接回答）。"
                )
            ]
            if any(isinstance(ev, ToolCallEvent) for ev in events):
                break

        assert any(isinstance(ev, ToolCallEvent) for ev in events), (
            f"{model} 多次尝试均未发起工具调用（本地小模型能力受限）"
        )
        tool_msgs = [m for m in loop.messages if m.role == "tool"]
        assert any("SENTINEL43" in (m.content or "") for m in tool_msgs)
        assert isinstance(events[-1], TurnDone)
    finally:
        await provider.aclose()


async def test_tool_calling_end_to_end(tmp_path) -> None:
    """真实模型：指示其调用 read_file，验证 tool 消息与哨兵内容回填。"""
    (tmp_path / "hello.txt").write_text(f"sentinel:{SENTINEL}\n", encoding="utf-8")
    provider = OllamaProvider()
    model = await _pick_model(provider)
    if model is None:
        pytest.skip("本地 Ollama 未运行或没有模型")

    loop = AgentLoop(
        provider, model=model, registry=_registry(), sandbox=Sandbox(tmp_path)
    )
    try:
        # 本地 1B 级模型偶发不调用工具，最多重试 2 次
        events: list = []
        for _attempt in range(2):
            loop.messages.clear()
            events = [
                ev
                async for ev in loop.send(
                    "请调用 read_file 工具读取 hello.txt 的内容"
                    "（必须用工具读取，不要凭空猜测）。"
                )
            ]
            if any(isinstance(ev, ToolCallEvent) for ev in events):
                break

        assert any(isinstance(ev, ToolCallEvent) for ev in events), (
            f"{model} 多次尝试均未发起工具调用（本地小模型能力受限）"
        )
        assert isinstance(events[-1], TurnDone)

        # 历史中存在 role=tool 的消息，且包含哨兵内容
        tool_msgs = [m for m in loop.messages if m.role == "tool"]
        assert tool_msgs, "历史中缺少 role=tool 消息"
        assert any(SENTINEL in (m.content or "") for m in tool_msgs)

        # 不存在悬挂的 tool_calls（每个调用都有对应 tool 消息）
        answered = {m.tool_call_id for m in tool_msgs}
        for m in loop.messages:
            for call in m.tool_calls:
                assert call.id in answered

        # 工具结果事件成功发出
        result_events = [e for e in events if isinstance(e, ToolResultEvent)]
        assert result_events
        assert result_events[0].ok is True
    finally:
        await provider.aclose()
