"""M7 快照测试：SVG 快照锁定主界面视觉基线（pytest-textual-snapshot）。

生成/更新基线：`uv run pytest tests/test_snapshots.py --snapshot-update`
（更新后务必人工过目再提交）。
"""
from __future__ import annotations

from pathlib import Path

from codecli.app import CodeCliApp
from codecli.config import Config
from codecli.ui.chat import ChatScreen

from fakes import FakeProvider, ToolCallProvider, wait_worker


def _app(db: Path, provider=None, workspace: Path | None = None,
         theme: str | None = None) -> CodeCliApp:
    return CodeCliApp(
        config=Config(model="fake-model", db_path=db, theme=theme),
        provider=provider or FakeProvider(),
        workspace=workspace,
    )


async def _booted(pilot) -> None:
    """等启动完成（模型就绪，状态栏不再“正在连接”）。"""
    screen = pilot.app.screen
    assert isinstance(screen, ChatScreen)
    await wait_worker(screen._boot_worker)
    await pilot.pause()


async def _one_turn(pilot) -> None:
    """完成一轮普通对话。"""
    await _booted(pilot)
    screen = pilot.app.screen
    screen.input_box.value = "你好，介绍一下自己"
    await pilot.press("enter")
    await wait_worker(screen._worker)
    await pilot.pause()


async def _one_tool_turn(pilot) -> None:
    """完成一轮工具调用（读文件 + 总结）。"""
    await _booted(pilot)
    screen = pilot.app.screen
    screen.input_box.value = "读一下 hello.txt"
    await pilot.press("enter")
    await wait_worker(screen._worker)
    await pilot.pause()


def test_snapshot_boot(snap_compare, tmp_path: Path) -> None:
    """启动就绪：空会话、状态栏就绪、输入框聚焦。"""
    app = _app(tmp_path / "sessions.db", workspace=tmp_path)
    assert snap_compare(app, run_before=_booted)


def test_snapshot_conversation(snap_compare, tmp_path: Path) -> None:
    """一轮对话：用户消息 + 助手回复（含折叠思考段）+ token 用量。"""
    app = _app(tmp_path / "sessions.db", workspace=tmp_path)
    assert snap_compare(app, run_before=_one_turn)


def test_snapshot_tool_call(snap_compare, tmp_path: Path) -> None:
    """工具调用轮：折叠工具卡片（✓ 状态）+ 最终回复。"""
    (tmp_path / "hello.txt").write_text("hello\n", encoding="utf-8")
    provider = ToolCallProvider(
        arguments='{"path": "hello.txt"}', final_text="文件内容是 hello"
    )
    app = _app(tmp_path / "sessions.db", provider=provider, workspace=tmp_path)
    assert snap_compare(app, run_before=_one_tool_turn)


def test_snapshot_theme(snap_compare, tmp_path: Path) -> None:
    """主题持久化：config.theme=monokai 启动即生效。"""
    app = _app(
        tmp_path / "sessions.db", workspace=tmp_path, theme="monokai"
    )
    assert snap_compare(app, run_before=_one_turn)
