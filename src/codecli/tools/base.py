"""Tool 协议与注册表：模型可调用工具的抽象。"""
from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from codecli.tools.sandbox import Sandbox


@dataclass
class ToolResult:
    """工具执行结果（output 为回传给模型的文本）。"""

    ok: bool
    output: str
    error: str | None = None

    @classmethod
    def success(cls, output: str) -> ToolResult:
        return cls(ok=True, output=output)

    @classmethod
    def failure(cls, error: str) -> ToolResult:
        return cls(ok=False, output=f"错误：{error}", error=error)


class ToolError(Exception):
    """工具/沙箱错误（信息面向模型与用户）。"""


Approver = Callable[[str, dict[str, Any]], Awaitable[bool]]
"""审批回调：(工具名, 参数) -> 是否允许执行。由 UI 实现（弹窗）。"""


@dataclass
class ToolContext:
    """工具执行上下文。"""

    sandbox: "Sandbox"


class Tool(ABC):
    """一个可被模型调用的工具。

    类属性：
        name: 工具名（模型调用时的函数名）
        description: 给模型看的说明
        parameters: OpenAI function calling 的 JSON Schema
        requires_approval: 是否需要用户确认后才执行
    """

    name: str = ""
    description: str = ""
    parameters: dict = {}
    requires_approval: bool = False

    @abstractmethod
    async def run(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        """执行工具。参数异常时抛 ToolError，由 AgentLoop 转为失败结果。"""


class ToolRegistry:
    """工具注册表：负责注册、查找与导出 OpenAI tools schema。"""

    def __init__(self) -> None:
        self._tools: dict[str, Tool] = {}

    def register(self, tool: Tool) -> None:
        if not tool.name:
            raise ValueError("工具必须有 name。")
        self._tools[tool.name] = tool

    def get(self, name: str) -> Tool | None:
        return self._tools.get(name)

    def schemas(self) -> list[dict]:
        """导出 OpenAI 兼容的 tools 参数。"""
        return [
            {
                "type": "function",
                "function": {
                    "name": tool.name,
                    "description": tool.description,
                    "parameters": tool.parameters,
                },
            }
            for tool in self._tools.values()
        ]

    def __iter__(self):
        return iter(self._tools.values())

    def __len__(self) -> int:
        return len(self._tools)
