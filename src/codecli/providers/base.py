"""Provider 抽象层：统一 LLM 接入协议，与具体后端（Ollama / 云端 API）解耦。"""
from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import AsyncIterator
from dataclasses import dataclass, field


@dataclass
class ToolCall:
    """一次已完成的工具调用（arguments 为 JSON 字符串）。"""

    id: str
    name: str
    arguments: str


@dataclass
class Message:
    """一条对话消息（role: system / user / assistant / tool）。

    assistant 消息可携带 tool_calls；tool 消息通过 tool_call_id
    关联到对应的调用（OpenAI 兼容协议）。
    """

    role: str
    content: str | None = None
    tool_calls: list[ToolCall] = field(default_factory=list)
    tool_call_id: str | None = None

    def to_api(self) -> dict:
        """转换为 OpenAI 兼容 API 的消息字典。"""
        data: dict = {"role": self.role, "content": self.content}
        if self.tool_calls:
            data["tool_calls"] = [
                {
                    "id": call.id,
                    "type": "function",
                    "function": {"name": call.name, "arguments": call.arguments},
                }
                for call in self.tool_calls
            ]
        if self.tool_call_id is not None:
            data["tool_call_id"] = self.tool_call_id
        return data


@dataclass
class ToolCallDelta:
    """工具调用的流式片段（M1 仅透传，M2 消费）。"""

    index: int
    id: str | None = None
    name: str | None = None
    arguments: str | None = None


@dataclass
class UsageInfo:
    """一次请求的真实 token 用量（OpenAI 兼容层 usage 字段）。"""

    prompt_tokens: int = 0
    completion_tokens: int = 0


@dataclass
class StreamChunk:
    """一次流式响应的增量。

    text: 回答正文；reasoning: 思考型模型的思考流
    （Ollama 以 delta.reasoning 扩展字段返回，与正文分离）；
    usage: 流末尾携带的真实 token 用量（需要 include_usage）。
    """

    text: str = ""
    reasoning: str = ""
    tool_calls: list[ToolCallDelta] = field(default_factory=list)
    finish_reason: str | None = None
    usage: UsageInfo | None = None


class ProviderError(Exception):
    """Provider 层错误，message 为可直接展示给用户的中文提示。"""


class BaseProvider(ABC):
    """LLM Provider 抽象。"""

    @abstractmethod
    def stream(
        self,
        messages: list[Message],
        *,
        model: str,
        tools: list[dict] | None = None,
    ) -> AsyncIterator[StreamChunk]:
        """流式对话，逐块产出 StreamChunk。"""

    @abstractmethod
    async def list_models(self) -> list[str]:
        """列出可用模型（同时作为健康检查）。"""

    async def aclose(self) -> None:
        """释放底层连接（默认无操作）。"""
