"""Ollama Provider：OpenAI 兼容协议（/v1）+ 原生 /api/tags。

走 OpenAI 兼容协议的好处：将来切换云端 API（DeepSeek/Qwen 等）
只需换 base_url，业务代码零改动。
"""
from __future__ import annotations

import contextlib
from collections.abc import AsyncIterator

import httpx
from openai import APIConnectionError, APIStatusError, AsyncOpenAI, NotFoundError

from codecli.providers.base import (
    BaseProvider,
    Message,
    ProviderError,
    StreamChunk,
    ToolCallDelta,
    UsageInfo,
)


class OllamaProvider(BaseProvider):
    """通过 Ollama 的 OpenAI 兼容接口对话。

    思考型模型（qwen3 系列等）的思考内容走 ``delta.reasoning`` 扩展字段，
    正文走 ``delta.content``，便于 UI 分别渲染。
    """

    def __init__(self, host: str = "http://localhost:11434") -> None:
        self._host = host.rstrip("/")
        self._client = AsyncOpenAI(
            base_url=f"{self._host}/v1",
            api_key="ollama",  # Ollama 不校验，SDK 要求非空
            timeout=httpx.Timeout(connect=3.0, read=600.0, write=30.0, pool=3.0),
        )
        self._http = httpx.AsyncClient(timeout=httpx.Timeout(3.0))

    async def list_models(self) -> list[str]:
        """GET /api/tags，同时作为健康检查。"""
        try:
            resp = await self._http.get(f"{self._host}/api/tags")
            resp.raise_for_status()
            data = resp.json()
        except httpx.HTTPError as exc:
            raise ProviderError(
                f"无法连接 Ollama（{self._host}）。请确认已运行 `ollama serve`。"
            ) from exc
        return [m["name"] for m in data.get("models", [])]

    async def stream(
        self,
        messages: list[Message],
        *,
        model: str,
        tools: list[dict] | None = None,
    ) -> AsyncIterator[StreamChunk]:
        request: dict = {
            "model": model,
            "messages": [m.to_api() for m in messages],
            "stream": True,
            # 流末尾附加一个只含 usage 的空 chunk（真实 token 数）
            "stream_options": {"include_usage": True},
        }
        if tools:
            request["tools"] = tools
        try:
            completion = await self._client.chat.completions.create(**request)
        except APIConnectionError as exc:
            raise ProviderError(
                f"无法连接 Ollama（{self._host}），请先运行 `ollama serve`。"
            ) from exc
        except NotFoundError as exc:
            raise ProviderError(
                f"模型 {model} 不存在。请 `ollama pull {model}` 或用 /model 切换。"
            ) from exc
        except APIStatusError as exc:
            raise ProviderError(
                f"Ollama 返回错误 {exc.status_code}: {exc.message}"
            ) from exc

        try:
            async for chunk in completion:
                # usage 只出现在流末尾那个 choices 为空的 chunk 上，必须先判
                usage = getattr(chunk, "usage", None)
                if usage is not None:
                    yield StreamChunk(
                        usage=UsageInfo(
                            prompt_tokens=usage.prompt_tokens or 0,
                            completion_tokens=usage.completion_tokens or 0,
                        )
                    )
                if not chunk.choices:
                    continue
                choice = chunk.choices[0]
                delta = choice.delta
                yield StreamChunk(
                    text=delta.content or "",
                    reasoning=getattr(delta, "reasoning", None) or "",
                    tool_calls=[
                        ToolCallDelta(
                            index=tc.index,
                            id=tc.id,
                            name=tc.function.name if tc.function else None,
                            arguments=tc.function.arguments if tc.function else None,
                        )
                        for tc in (delta.tool_calls or [])
                    ],
                    finish_reason=choice.finish_reason,
                )
        finally:
            # 提前中断/取消时也要干净地关闭底层流，避免句柄泄漏
            with contextlib.suppress(Exception):
                await completion.close()

    async def aclose(self) -> None:
        await self._http.aclose()
        await self._client.close()
