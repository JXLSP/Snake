"""需要本地 Ollama 的端到端集成测试。

默认被 addopts 的 `-m 'not integration'` 排除；
运行：`uv run pytest -m integration`
"""
import pytest

from codecli.agent.loop import AgentLoop, TextDelta, TurnDone
from codecli.providers.ollama import OllamaProvider

pytestmark = pytest.mark.integration


async def _pick_model(provider: OllamaProvider) -> str | None:
    try:
        models = await provider.list_models()
    except Exception:
        return None
    for preferred in ("llama3.2:1b", "qwen3.5:0.8b", "qwen3:0.6b"):
        if preferred in models:
            return preferred
    return models[0] if models else None


async def test_stream_chat_end_to_end() -> None:
    provider = OllamaProvider()
    model = await _pick_model(provider)
    if model is None:
        pytest.skip("本地 Ollama 未运行或没有模型")
    try:
        loop = AgentLoop(provider, model=model)
        events = [ev async for ev in loop.send("请只回答两个字：收到")]

        assert isinstance(events[-1], TurnDone)
        assert any(isinstance(ev, TextDelta) for ev in events)
        assert events[-1].content.strip() != ""
        assert loop.messages[-1].role == "assistant"
        # M5：include_usage 生效，流末尾拿到真实 token 数
        assert loop.usage is not None
        assert loop.usage.prompt_tokens > 0
        assert loop.usage.completion_tokens > 0
    finally:
        await provider.aclose()
