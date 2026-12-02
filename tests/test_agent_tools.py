"""AgentLoop 工具调用循环测试（假 Provider + 真实工具，无网络）。"""
from __future__ import annotations

from pathlib import Path

from codecli.agent.loop import (
    MAX_TOOL_ROUNDS,
    AgentLoop,
    ToolCallEvent,
    ToolResultEvent,
    TurnDone,
)
from codecli.providers.base import Message
from codecli.tools import Sandbox, ToolRegistry, default_tools

from fakes import LoopingToolProvider, ToolCallProvider


def _registry() -> ToolRegistry:
    registry = ToolRegistry()
    for tool in default_tools():
        registry.register(tool)
    return registry


def _make_provider_file(tmp_path: Path) -> None:
    (tmp_path / "hello.txt").write_text("hello\n", encoding="utf-8")


async def _approve_allow(name, args):
    return True


async def _approve_deny(name, args):
    return False


async def test_tool_roundtrip(tmp_path):
    _make_provider_file(tmp_path)
    provider = ToolCallProvider()
    loop = AgentLoop(provider, model="fake-model", registry=_registry(),
                     sandbox=Sandbox(tmp_path))

    events = [ev async for ev in loop.send("读 hello.txt")]

    event_types = [type(e).__name__ for e in events]
    assert "ToolCallEvent" in event_types
    assert "ToolResultEvent" in event_types
    assert isinstance(events[-1], TurnDone)
    assert events[-1].content == "文件内容是 hello"

    # 历史：user → assistant(tool_calls) → tool → assistant(文本)
    roles = [m.role for m in loop.messages]
    assert roles == ["user", "assistant", "tool", "assistant"]
    tool_msg = loop.messages[2]
    assert tool_msg.tool_call_id == "call_1"
    assert "hello" in tool_msg.content
    # assistant 消息携带 tool_calls
    assistant_call_msg = loop.messages[1]
    assert assistant_call_msg.tool_calls[0].name == "read_file"

    # 第二次请求包含工具结果消息
    second_request = provider.requests[1]
    assert any(m.role == "tool" for m in second_request)
    # 第一次请求包含工具 schema
    first_request = provider.requests[0]
    assert any(m.role == "system" for m in first_request)


async def test_write_denied(tmp_path):
    provider = ToolCallProvider(
        tool_name="write_file",
        arguments='{"path": "out.txt", "content": "hi"}',
        final_text="好的，我不写了",
    )
    loop = AgentLoop(provider, model="fake-model", registry=_registry(),
                     sandbox=Sandbox(tmp_path), approver=_approve_deny)

    events = [ev async for ev in loop.send("写入 out.txt")]

    assert not (tmp_path / "out.txt").exists()
    tool_msg = [m for m in loop.messages if m.role == "tool"][0]
    assert "拒绝" in tool_msg.content
    result_events = [e for e in events if isinstance(e, ToolResultEvent)]
    assert result_events and result_events[0].ok is False


async def test_write_approved(tmp_path):
    provider = ToolCallProvider(
        tool_name="write_file",
        arguments='{"path": "out.txt", "content": "hi"}',
        final_text="已写入",
    )
    loop = AgentLoop(provider, model="fake-model", registry=_registry(),
                     sandbox=Sandbox(tmp_path), approver=_approve_allow)

    events = [ev async for ev in loop.send("写入 out.txt")]

    assert (tmp_path / "out.txt").read_text(encoding="utf-8") == "hi"
    result_events = [e for e in events if isinstance(e, ToolResultEvent)]
    assert result_events and result_events[0].ok is True
    assert "已创建" in result_events[0].output


async def test_unknown_tool(tmp_path):
    provider = ToolCallProvider(tool_name="nonexistent_tool", final_text="好的")
    loop = AgentLoop(provider, model="fake-model", registry=_registry(),
                     sandbox=Sandbox(tmp_path))

    events = [ev async for ev in loop.send("调用一个不存在的工具")]

    tool_msg = [m for m in loop.messages if m.role == "tool"][0]
    assert "未知工具" in tool_msg.content
    assert isinstance(events[-1], TurnDone)


async def test_bad_arguments_json(tmp_path):
    _make_provider_file(tmp_path)
    provider = ToolCallProvider(arguments="{bad json")
    loop = AgentLoop(provider, model="fake-model", registry=_registry(),
                     sandbox=Sandbox(tmp_path))

    events = [ev async for ev in loop.send("读文件")]

    tool_msg = [m for m in loop.messages if m.role == "tool"][0]
    assert "JSON" in tool_msg.content
    assert isinstance(events[-1], TurnDone)


async def test_wrapped_arguments_envelope(tmp_path):
    """弱模型把参数包进 function/parameters 信封时自动解开（实测 llama3.2:1b）。"""
    _make_provider_file(tmp_path)
    provider = ToolCallProvider(
        arguments='{"function": "read_file", "parameters": {"path": "hello.txt"}}'
    )
    loop = AgentLoop(provider, model="fake-model", registry=_registry(),
                     sandbox=Sandbox(tmp_path))

    events = [ev async for ev in loop.send("读文件")]

    result_events = [e for e in events if isinstance(e, ToolResultEvent)]
    assert result_events and result_events[0].ok is True
    assert "hello" in result_events[0].output


async def test_tool_rounds_limit(tmp_path):
    _make_provider_file(tmp_path)
    provider = LoopingToolProvider()
    loop = AgentLoop(provider, model="fake-model", registry=_registry(),
                     sandbox=Sandbox(tmp_path))

    events = [ev async for ev in loop.send("一直读文件")]

    assert isinstance(events[-1], TurnDone)
    # 请求数 = 上限轮次 + 最后一轮触发上限
    assert len(provider.requests) == MAX_TOOL_ROUNDS + 1
    # 没有“悬挂”的 tool_calls：assistant(tool_calls) 都有对应 tool 消息
    pending = [
        m.tool_calls
        for m in loop.messages
        if m.role == "assistant" and m.tool_calls
    ]
    tool_ids = {m.tool_call_id for m in loop.messages if m.role == "tool"}
    for calls in pending:
        for call in calls:
            assert call.id in tool_ids


async def test_on_message_hook_records_history(tmp_path):
    """on_message 回调逐条记录写入历史（含工具消息，供持久化使用）。"""
    _make_provider_file(tmp_path)
    provider = ToolCallProvider()
    seen: list[Message] = []
    loop = AgentLoop(
        provider,
        model="fake-model",
        registry=_registry(),
        sandbox=Sandbox(tmp_path),
        on_message=seen.append,
    )

    [ev async for ev in loop.send("读 hello.txt")]

    assert [m.role for m in seen] == ["user", "assistant", "tool", "assistant"]
    assert seen[1].tool_calls and seen[1].tool_calls[0].name == "read_file"
    assert seen[2].tool_call_id == "call_1"
    # 不挂回调时不影响行为
    loop2 = AgentLoop(
        ToolCallProvider(),
        model="fake-model",
        registry=_registry(),
        sandbox=Sandbox(tmp_path),
    )
    events = [ev async for ev in loop2.send("再读一次")]
    assert isinstance(events[-1], TurnDone)


async def test_messages_to_api_tool_shape(tmp_path):
    """Message.to_api 输出 OpenAI 兼容的 tool_calls/tool 结构。"""
    from codecli.providers.base import ToolCall

    msg = Message(
        "assistant", None,
        tool_calls=[ToolCall(id="c1", name="read_file", arguments='{"path":"x"}')],
    )
    data = msg.to_api()
    assert data["content"] is None
    assert data["tool_calls"][0]["type"] == "function"
    assert data["tool_calls"][0]["function"]["name"] == "read_file"

    tool = Message("tool", "结果", tool_call_id="c1")
    data = tool.to_api()
    assert data["role"] == "tool"
    assert data["tool_call_id"] == "c1"
    assert data["content"] == "结果"
