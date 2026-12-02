"""工具层：Tool 协议、路径沙箱、文件工具、命令工具与注册表。"""

from codecli.tools.base import (
    Approver,
    Tool,
    ToolContext,
    ToolError,
    ToolRegistry,
    ToolResult,
)
from codecli.tools.fs import (
    GlobTool,
    GrepTool,
    ListDirTool,
    ReadFileTool,
    WriteFileTool,
)
from codecli.tools.sandbox import Sandbox
from codecli.tools.shell import RunCommandTool, is_whitelisted

__all__ = [
    "Approver",
    "GlobTool",
    "GrepTool",
    "ListDirTool",
    "ReadFileTool",
    "RunCommandTool",
    "Sandbox",
    "Tool",
    "ToolContext",
    "ToolError",
    "ToolRegistry",
    "ToolResult",
    "WriteFileTool",
    "default_tools",
    "is_whitelisted",
]


def default_tools() -> list[Tool]:
    """默认工具集：5 个文件工具 + run_command（M3）。"""
    return [
        ReadFileTool(),
        WriteFileTool(),
        ListDirTool(),
        GlobTool(),
        GrepTool(),
        RunCommandTool(),
    ]
