"""run_command 工具单元测试（真实子进程，命令全部本地无害）。"""
from __future__ import annotations

import sys
import time

import pytest

from codecli.tools import RunCommandTool, Sandbox, ToolContext, ToolError, is_whitelisted
from codecli.tools.shell import DEFAULT_TIMEOUT, MAX_TIMEOUT


@pytest.fixture
def ctx(tmp_path):
    return ToolContext(sandbox=Sandbox(tmp_path))


def _py(code: str) -> str:
    """构造跨平台的 python -c 命令。"""
    return f'python -c "{code}"'


# --------------------------------------------------------------------- 白名单


def test_whitelist_exact_and_prefix():
    assert is_whitelisted("git status", ["git status"])
    assert is_whitelisted("git status --short", ["git status"])
    assert is_whitelisted("GIT STATUS", ["git status"])
    assert not is_whitelisted("git status", [])  # 空白名单不命中
    assert not is_whitelisted("git", ["git status"])  # 前缀必须完整
    assert not is_whitelisted("gitx status", ["git status"])  # 非词边界
    assert not is_whitelisted("", ["git"])
    assert not is_whitelisted("git status", ["", "  "])


def test_whitelist_rejects_injection():
    """前缀之后的参数含命令分隔符时不命中，必须回到弹窗。"""
    assert not is_whitelisted("git status; Remove-Item x", ["git status"])
    assert not is_whitelisted("git status && python evil.py", ["git status"])
    assert not is_whitelisted("git status | python evil.py", ["git status"])
    assert not is_whitelisted("git status `rm`", ["git status"])
    assert not is_whitelisted("git status\nrm -rf /", ["git status"])
    # 无分隔符的参数后缀可以命中
    assert is_whitelisted("git status -sb", ["git status"])


def test_whitelist_multiple_entries():
    assert is_whitelisted("dir src", ["git status", "dir"])
    assert not is_whitelisted("git push", ["git status", "dir"])


# --------------------------------------------------------------------- 执行


async def test_run_command_basic_output(ctx):
    result = await RunCommandTool().run({"command": _py("print('hello from cmd')")}, ctx)
    assert result.ok
    assert "hello from cmd" in result.output


async def test_run_command_cwd_is_workspace(ctx, tmp_path):
    result = await RunCommandTool().run({"command": _py("import os; print(os.getcwd())")}, ctx)
    assert result.ok
    assert str(tmp_path.resolve()).lower() in result.output.lower()


async def test_run_command_exit_code(ctx):
    result = await RunCommandTool().run({"command": _py("import sys; sys.exit(3)")}, ctx)
    assert not result.ok
    assert "exit code 3" in result.output


async def test_run_command_stderr_captured(ctx):
    result = await RunCommandTool().run(
        {"command": _py("import sys; sys.stderr.write('err-note')")}, ctx
    )
    assert result.ok
    assert "[stderr]" in result.output
    assert "err-note" in result.output


async def test_run_command_timeout_kills_tree(ctx):
    t0 = time.monotonic()
    result = await RunCommandTool().run(
        {"command": _py("import time; time.sleep(30)"), "timeout": 2}, ctx
    )
    elapsed = time.monotonic() - t0
    assert not result.ok
    assert "超时" in result.output
    assert elapsed < 20  # 进程树被杀，不会等满 30 秒


async def test_run_command_output_truncated(ctx):
    result = await RunCommandTool().run({"command": _py("print('x' * 50000)")}, ctx)
    assert result.ok
    assert "截断" in result.output
    assert len(result.output) < 11_000  # head + tail + 标记


@pytest.mark.skipif(sys.platform != "win32", reason="PowerShell 专属")
async def test_run_command_unicode_output(ctx):
    result = await RunCommandTool().run({"command": "Write-Output '你好命令'"}, ctx)
    assert result.ok
    assert "你好命令" in result.output


async def test_run_command_bad_args(ctx):
    with pytest.raises(ToolError):
        await RunCommandTool().run({}, ctx)
    with pytest.raises(ToolError):
        await RunCommandTool().run({"command": "   "}, ctx)
    with pytest.raises(ToolError):
        await RunCommandTool().run({"command": 123}, ctx)
    with pytest.raises(ToolError):
        await RunCommandTool().run({"command": "x" * 5000}, ctx)


def test_run_command_requires_approval():
    assert RunCommandTool().requires_approval is True


def test_timeout_clamp():
    assert RunCommandTool._timeout({}) == DEFAULT_TIMEOUT
    assert RunCommandTool._timeout({"timeout": 9999}) == MAX_TIMEOUT
    assert RunCommandTool._timeout({"timeout": 0}) == 1
    assert RunCommandTool._timeout({"timeout": -5}) == 1
    assert RunCommandTool._timeout({"timeout": "abc"}) == DEFAULT_TIMEOUT
    assert RunCommandTool._timeout({"timeout": "10"}) == 10
