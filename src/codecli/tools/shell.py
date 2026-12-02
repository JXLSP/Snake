"""命令执行工具：run_command。

安全约定（对应 docs/PLAN.md 安全设计）：
- requires_approval：每次执行前需用户确认；命令前缀命中白名单可免弹窗；
- 超时：默认 30 秒（可由参数调整，上限 300），超时强杀整个进程树；
- 输出：stdout/stderr 合并返回，过长输出头尾截断保留；
- cwd 固定为工作区根，stdin 关闭（交互命令立即报错而非挂死）。
"""
from __future__ import annotations

import asyncio
import contextlib
import os
import signal
import sys
from collections.abc import Iterable
from typing import Any

from codecli.tools.base import Tool, ToolContext, ToolError, ToolResult

DEFAULT_TIMEOUT = 30
MAX_TIMEOUT = 300
MAX_COMMAND_LENGTH = 4000
MAX_OUTPUT_CHARS = 10_000
OUTPUT_HEAD = 7_000
OUTPUT_TAIL = 2_500

_META_CHARS = set(";|&><`()\n\r")
"""命令分隔符/操作符：前缀之后的参数若含这些字符则一律不视为白名单命中。"""


def is_whitelisted(command: str, prefixes: Iterable[str]) -> bool:
    """前缀白名单匹配（大小写不敏感）。

    仅当命令等于白名单条目、或为其加空格参数的后缀，且参数部分不含
    ``;`` ``|`` ``&`` 等分隔符时才命中——防止 ``git status; rm -rf``
    这类注入借前缀匹配绕过确认。
    """
    cmd = command.strip().lower()
    if not cmd:
        return False
    for raw in prefixes:
        prefix = str(raw).strip().lower()
        if not prefix:
            continue
        if cmd == prefix or cmd.startswith(prefix + " "):
            rest = cmd[len(prefix):].strip()
            if any(ch in _META_CHARS for ch in rest):
                continue
            return True
    return False


class RunCommandTool(Tool):
    name = "run_command"
    description = (
        "在工作区执行一条命令（Windows 为 PowerShell，其他平台为 sh）。"
        "返回 stdout/stderr 合并输出与退出码，过长输出自动截断。执行前需用户确认。"
    )
    parameters = {
        "type": "object",
        "properties": {
            "command": {"type": "string", "description": "要执行的完整命令"},
            "timeout": {"type": "integer", "description": "超时秒数（默认 30，最大 300）"},
        },
        "required": ["command"],
    }
    requires_approval = True

    async def run(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        command = args.get("command")
        if not isinstance(command, str) or not command.strip():
            raise ToolError("缺少参数 command（非空字符串）。")
        if len(command) > MAX_COMMAND_LENGTH:
            raise ToolError(f"命令超过 {MAX_COMMAND_LENGTH} 字符上限。")
        return await self._execute(command.strip(), self._timeout(args), ctx)

    @staticmethod
    def _timeout(args: dict[str, Any]) -> int:
        try:
            value = int(args.get("timeout", DEFAULT_TIMEOUT))
        except (TypeError, ValueError):
            return DEFAULT_TIMEOUT
        return max(1, min(value, MAX_TIMEOUT))

    async def _execute(
        self, command: str, timeout: int, ctx: ToolContext
    ) -> ToolResult:
        if sys.platform == "win32":
            # 强制 PowerShell 输出 UTF-8（防中文乱码）；并透传原生命令退出码
            # （PS 5.1 的 -Command 不会自动传播，非零会被吞成 1）
            wrapped = (
                "[Console]::OutputEncoding=[System.Text.Encoding]::UTF8; "
                + command
                + "; exit $LASTEXITCODE"
            )
            argv = [
                "powershell.exe",
                "-NoProfile",
                "-NonInteractive",
                "-ExecutionPolicy",
                "Bypass",
                "-Command",
                wrapped,
            ]
        else:
            argv = ["/bin/sh", "-c", command]

        env = dict(os.environ)
        env.setdefault("PYTHONIOENCODING", "utf-8")  # 子进程里的 python 也输出 UTF-8
        extra: dict[str, Any] = {}
        if sys.platform != "win32":
            extra["start_new_session"] = True  # 超时可整组杀掉

        try:
            proc = await asyncio.create_subprocess_exec(
                *argv,
                cwd=ctx.sandbox.root,
                env=env,
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                **extra,
            )
        except OSError as exc:
            return ToolResult.failure(f"无法启动命令：{exc}")

        timed_out = False
        try:
            stdout_b, stderr_b = await asyncio.wait_for(proc.communicate(), timeout)
        except asyncio.TimeoutError:
            timed_out = True
            await self._kill_tree(proc)
            try:
                stdout_b, stderr_b = await asyncio.wait_for(proc.communicate(), 5.0)
            except asyncio.TimeoutError:
                stdout_b, stderr_b = b"", b""
        except asyncio.CancelledError:
            # 用户中断：尽力杀掉进程树（直接 kill，无法再安全 await）
            with contextlib.suppress(OSError):
                proc.kill()
            raise

        stdout = stdout_b.decode("utf-8", "replace").strip()
        stderr = stderr_b.decode("utf-8", "replace").strip()
        returncode = proc.returncode

        sections: list[str] = []
        if stdout:
            sections.append(stdout)
        if stderr:
            sections.append("[stderr]\n" + stderr)
        if timed_out:
            sections.append(f"[超时 {timeout} 秒，已强杀进程树]")
        if returncode:
            sections.append(f"[exit code {returncode}]")
        output = "\n".join(sections) or "（无输出）"
        if len(output) > MAX_OUTPUT_CHARS:
            omitted = len(output) - OUTPUT_HEAD - OUTPUT_TAIL
            output = (
                output[:OUTPUT_HEAD]
                + f"\n…（中间截断 {omitted} 字符）…\n"
                + output[-OUTPUT_TAIL:]
            )
        ok = returncode == 0 and not timed_out
        return ToolResult(ok=ok, output=output)

    @staticmethod
    async def _kill_tree(proc: asyncio.subprocess.Process) -> None:
        """强杀进程树：Windows 用 taskkill /T（管道持有者可能是孙进程）。"""
        if sys.platform == "win32":
            try:
                killer = await asyncio.create_subprocess_exec(
                    "taskkill",
                    "/F",
                    "/T",
                    "/PID",
                    str(proc.pid),
                    stdout=asyncio.subprocess.DEVNULL,
                    stderr=asyncio.subprocess.DEVNULL,
                )
                await killer.wait()
                return
            except OSError:
                pass
            with contextlib.suppress(OSError):
                proc.kill()
        else:
            with contextlib.suppress(OSError):
                os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
