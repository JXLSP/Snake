"""AgentLoop 单元测试（使用假 Provider，不依赖网络）。"""
from codecli.agent.context import ContextStats
from codecli.agent.loop import (
    AgentLoop,
    ReasoningDelta,
    TextDelta,
    TurnDone,
)
from codecli.providers.base import Message, StreamChunk

from fakes import FakeProvider

OPEN = "<" + "think" + ">"
CLOSE = "<" + "/think" + ">"


async def test_send_yields_events_and_updates_history() -> None:
    provider = FakeProvider(
        [
            StreamChunk(reasoning="想一想"),
            StreamChunk(text="你"),
            StreamChunk(text="好"),
            StreamChunk(finish_reason="stop"),
        ]
    )
    loop = AgentLoop(provider, model="fake-model")

    events = [ev async for ev in loop.send("hi")]

    # 首个事件是上下文统计（M5 起每次请求前产出）
    assert isinstance(events[0], ContextStats)
    assert events[0].dropped_turns == 0
    assert events[0].kept_turns == 1
    assert events[0].budget_tokens > 0
    assert isinstance(events[1], ReasoningDelta)
    assert events[1].text == "想一想"
    assert [e.text for e in events[2:4] if isinstance(e, TextDelta)] == ["你", "好"]
    assert isinstance(events[-1], TurnDone)
    assert events[-1].content == "你好"

    # 历史包含 user/assistant，不含思考内容
    assert loop.messages == [
        Message("user", "hi"),
        Message("assistant", "你好"),
    ]
    # 请求包含 system 提示词
    roles = [m.role for m in provider.requests[0]]
    assert roles == ["system", "user"]


async def test_multi_turn_history_grows() -> None:
    provider = FakeProvider([StreamChunk(text="A"), StreamChunk(finish_reason="stop")])
    loop = AgentLoop(provider, model="fake-model")
    _ = [ev async for ev in loop.send("1")]
    _ = [ev async for ev in loop.send("2")]

    roles = [m.role for m in provider.requests[1]]
    assert roles == ["system", "user", "assistant", "user"]


async def test_inline_think_tags_routed_to_reasoning() -> None:
    provider = FakeProvider(
        [StreamChunk(text=OPEN + "思考中" + CLOSE + "答案")]
    )
    loop = AgentLoop(provider, model="fake-model")
    events = [ev async for ev in loop.send("q")]

    reasoning = "".join(e.text for e in events if isinstance(e, ReasoningDelta))
    text = "".join(e.text for e in events if isinstance(e, TextDelta))
    assert reasoning == "思考中"
    assert text == "答案"
    assert loop.messages[-1].content == "答案"


async def test_interrupt_saves_partial_content() -> None:
    provider = FakeProvider([StreamChunk(text="部分"), StreamChunk(text="回答")])
    loop = AgentLoop(provider, model="fake-model")

    agen = loop.send("hi")
    first = await anext(agen)  # ContextStats（请求前事件）
    assert isinstance(first, ContextStats)
    second = await anext(agen)  # 内置函数 anext (3.10+)
    assert isinstance(second, TextDelta)
    assert second.text == "部分"

    # 模拟任务取消：提前关闭流
    await agen.aclose()
    assert loop.messages == [
        Message("user", "hi"),
        Message("assistant", "部分"),
    ]
