"""Agent 主循环：流式对话 + 工具调用循环。

流程：用户输入 → 流式回复；
若回复包含 tool_calls，则执行工具（写操作先经审批）、把结果回填历史，
再次调用模型，直到纯文本回复或达到轮次上限。

中断（任务取消）时，已生成的正文与已完成的工具结果都会保留在历史中，
未应答的 tool_calls 会补上占位结果，避免历史出现“悬挂”的调用。
"""
from __future__ import annotations

import json
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from codecli.agent.context import ContextStats, build_request
from codecli.agent.prompts import build_system_prompt
from codecli.agent.thinking import ThinkFilter
from codecli.providers.base import BaseProvider, Message, ToolCall, UsageInfo
from codecli.tools.base import (
    Approver,
    Tool,
    ToolContext,
    ToolError,
    ToolRegistry,
    ToolResult,
)
from codecli.tools.sandbox import Sandbox

MAX_TOOL_ROUNDS = 8
"""单条用户消息内，工具调用轮次上限（防止模型无限循环调用）。"""


def _unwrap_envelope(args: dict[str, Any]) -> dict[str, Any]:
    """解开弱模型常见的参数信封。

    小模型偶尔会把参数再包一层 OpenAI schema 形态的信封，如
    ``{"function": "read_file", "parameters": {...}}`` 或
    ``{"name": ..., "arguments": {...}}``（实测 llama3.2:1b 会出现），
    这里剥出内层真实参数；正常参数原样返回。
    """
    if set(args) == {"function", "parameters"} and isinstance(
        args.get("parameters"), dict
    ):
        return dict(args["parameters"])
    if set(args) == {"name", "arguments"} and isinstance(args.get("arguments"), dict):
        return dict(args["arguments"])
    return args


@dataclass
class ReasoningDelta:
    """思考流增量。"""

    text: str


@dataclass
class TextDelta:
    """回答正文增量。"""

    text: str


@dataclass
class ToolCallEvent:
    """即将执行一次工具调用（UI 渲染工具卡片）。"""

    call_id: str
    name: str
    arguments: dict[str, Any]


@dataclass
class ToolResultEvent:
    """一次工具调用执行完毕。"""

    call_id: str
    name: str
    ok: bool
    output: str


@dataclass
class TurnDone:
    """一轮对话完成（content 为剥离思考后的完整正文）。"""

    content: str


AgentEvent = (
    ReasoningDelta
    | TextDelta
    | ToolCallEvent
    | ToolResultEvent
    | ContextStats
    | TurnDone
)


class AgentLoop:
    """驱动“输入 → (流式回复 ⇄ 工具调用) → 最终回复”的循环，并维护会话历史。

    历史中不保留思考内容（思考是模型的一次性过程，回传会污染后续轮次）。
    每次请求前按 context_window 裁剪历史（旧轮合并为摘要），历史本身不动。
    """

    def __init__(
        self,
        provider: BaseProvider,
        model: str,
        *,
        registry: ToolRegistry | None = None,
        sandbox: Sandbox | None = None,
        approver: Approver | None = None,
        on_message: Callable[[Message], None] | None = None,
        context_window: int = 4096,
        project_tree: str | None = None,
    ) -> None:
        self.provider = provider
        self.model = model
        self.registry = registry
        if registry is not None and sandbox is None:
            sandbox = Sandbox(Path.cwd())
        self.sandbox = sandbox
        self.approver = approver
        self.on_message = on_message
        """历史写入回调（如 SQLite 持久化）；每追加一条消息即触发。"""
        self.context_window = context_window
        """请求的 token 预算窗口（客户端裁剪用；本地服务端实际即 4096）。"""
        self.project_tree = project_tree
        """注入 system 提示词的项目结构树（None 表示不注入）。"""
        self.usage: UsageInfo | None = None
        """最近一次请求的**真实** token 用量（流末尾 usage chunk）。"""
        self.messages: list[Message] = []

    async def send(self, user_text: str) -> AsyncIterator[AgentEvent]:
        """发送一条用户消息，流式产出事件直到本轮结束。"""
        self._append(Message("user", user_text))
        rounds = 0
        while True:
            content_parts: list[str] = []
            think = ThinkFilter()
            calls_acc: dict[int, dict[str, Any]] = {}
            completed = False
            try:
                request, stats = build_request(
                    self._system_text(),
                    self.messages,
                    context_window=self.context_window,
                )
                yield stats  # ContextStats：本轮请求的裁剪情况
                async for chunk in self.provider.stream(
                    request, model=self.model, tools=self._tool_schemas()
                ):
                    if chunk.usage is not None:
                        self.usage = chunk.usage
                    if chunk.reasoning:
                        yield ReasoningDelta(chunk.reasoning)
                    if chunk.text:
                        for is_thinking, part in think.feed(chunk.text):
                            if is_thinking:
                                yield ReasoningDelta(part)
                            else:
                                content_parts.append(part)
                                yield TextDelta(part)
                    for delta in chunk.tool_calls:
                        slot = calls_acc.setdefault(
                            delta.index, {"id": None, "name": None, "arguments": ""}
                        )
                        if delta.id and not slot["id"]:
                            slot["id"] = delta.id
                        if delta.name and not slot["name"]:
                            slot["name"] = delta.name
                        if delta.arguments:
                            slot["arguments"] += delta.arguments
                for is_thinking, part in think.flush():
                    if is_thinking:
                        yield ReasoningDelta(part)
                    else:
                        content_parts.append(part)
                        yield TextDelta(part)
                completed = True
            finally:
                if not completed:
                    # 被取消或出错：保留本轮已生成的正文
                    partial = "".join(content_parts)
                    if partial.strip():
                        self._append(Message("assistant", partial))

            calls = [
                ToolCall(
                    id=str(slot["id"] or f"call_{index}"),
                    name=str(slot["name"] or ""),
                    arguments=str(slot["arguments"]),
                )
                for index, slot in sorted(calls_acc.items())
            ]
            if calls:
                content = "".join(content_parts)
                self._append(
                    Message(
                        "assistant",
                        content if content.strip() else None,
                        tool_calls=calls,
                    )
                )
                rounds += 1
                if rounds > MAX_TOOL_ROUNDS:
                    for call in calls:
                        self._append(
                            Message(
                                "tool",
                                "工具调用轮次已达上限，请直接给出结论。",
                                tool_call_id=call.id,
                            )
                        )
                        yield ToolResultEvent(
                            call.id, call.name, False, "达到工具调用轮次上限"
                        )
                    yield TurnDone("")
                    return

                answered: set[str] = set()
                try:
                    for call in calls:
                        yield ToolCallEvent(
                            call.id, call.name, self._display_arguments(call.arguments)
                        )
                        result = await self._execute(call)
                        self._append(
                            Message("tool", result.output, tool_call_id=call.id)
                        )
                        answered.add(call.id)
                        yield ToolResultEvent(
                            call.id, call.name, result.ok, result.output
                        )
                finally:
                    # 中断时为未应答的调用补占位结果，避免悬挂的 tool_calls
                    for call in calls:
                        if call.id not in answered:
                            self._append(
                                Message(
                                    "tool",
                                    "用户中断，本次调用未执行。",
                                    tool_call_id=call.id,
                                )
                            )
                continue

            content = "".join(content_parts)
            if content.strip():
                self._append(Message("assistant", content))
            yield TurnDone(content)
            return

    # ------------------------------------------------------------------ 内部

    def _append(self, message: Message) -> None:
        """写入历史；挂载了回调（持久化）时同步触发。"""
        self.messages.append(message)
        if self.on_message is not None:
            self.on_message(message)

    def _system_text(self) -> str:
        """构造 system 提示词文本（基础 + 工具规范 + 项目树）。"""
        tools: list[Tool] = list(self.registry) if self.registry else []
        workspace = str(self.sandbox.root) if self.sandbox else None
        return build_system_prompt(
            tools=tools,
            workspace=workspace,
            project_tree=self.project_tree,
        )

    def _tool_schemas(self) -> list[dict] | None:
        if self.registry is None:
            return None
        return self.registry.schemas()

    @staticmethod
    def _parse_arguments(raw: str) -> dict[str, Any] | None:
        """解析并规范化工具参数（含信封解包）；失败返回 None。"""
        try:
            args = json.loads(raw) if raw.strip() else {}
        except json.JSONDecodeError:
            return None
        if not isinstance(args, dict):
            return None
        return _unwrap_envelope(args)

    @staticmethod
    def _display_arguments(raw: str) -> dict[str, Any]:
        """解析 arguments 供 UI 展示（解析失败时降级为 _raw）。"""
        args = AgentLoop._parse_arguments(raw)
        return args if args is not None else {"_raw": raw}

    async def _execute(self, call: ToolCall) -> ToolResult:
        assert self.registry is not None
        tool = self.registry.get(call.name)
        if tool is None:
            return ToolResult.failure(f"未知工具：{call.name}")
        args = self._parse_arguments(call.arguments)
        if args is None:
            return ToolResult.failure(
                f"参数解析失败（需要 JSON 对象）：{call.arguments[:200]}"
            )

        if tool.requires_approval and self.approver is not None:
            allowed = await self.approver(call.name, args)
            if not allowed:
                return ToolResult.failure("用户拒绝了本次操作。")

        assert self.sandbox is not None
        ctx = ToolContext(sandbox=self.sandbox)
        try:
            return await tool.run(args, ctx)
        except ToolError as exc:
            return ToolResult.failure(str(exc))
        except Exception as exc:  # 工具内部异常不能打断循环
            return ToolResult.failure(f"{exc.__class__.__name__}: {exc}")
