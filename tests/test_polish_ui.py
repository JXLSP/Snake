"""M6 体验打磨 UI 集成测试：输入历史、主题、/retry 回滚、自动重连、智能滚动。"""
from __future__ import annotations

import asyncio
import time
from pathlib import Path

import pytest

import codecli.ui.chat as chat_mod
from codecli.app import CodeCliApp
from codecli.config import Config
from codecli.providers.base import ProviderError
from codecli.storage import SessionStore
from codecli.ui.chat import ChatScreen
from codecli.ui.widgets import AssistantMessage, SystemNotice, UserMessage

from fakes import FakeProvider, wait_worker


class FlakyProvider(FakeProvider):
    """前 n 次 stream 抛 ProviderError，之后恢复正常（测 /retry）。"""

    def __init__(self, failures: int = 1) -> None:
        super().__init__()
        self.failures = failures

    async def stream(self, messages, *, model, tools=None):
        self.requests.append(list(messages))
        if self.failures > 0:
            self.failures -= 1
            raise ProviderError("模拟连接失败")
        async for chunk in super().stream(messages, model=model, tools=tools):
            yield chunk


class FlakyBootProvider(FakeProvider):
    """前 n 次 list_models 抛 ProviderError，之后成功（测自动重连）。"""

    def __init__(self, failures: int = 2) -> None:
        super().__init__()
        self.failures = failures

    async def list_models(self) -> list[str]:
        if self.failures > 0:
            self.failures -= 1
            raise ProviderError("Ollama 未启动")
        return ["fake-model"]


def _app(db: Path, provider=None, workspace: Path | None = None,
         theme: str | None = None) -> CodeCliApp:
    return CodeCliApp(
        config=Config(model="fake-model", db_path=db, theme=theme),
        provider=provider or FakeProvider(),
        workspace=workspace,
    )


async def _booted(pilot, app) -> ChatScreen:
    await pilot.pause()
    screen = app.screen
    assert isinstance(screen, ChatScreen)
    await wait_worker(screen._boot_worker)
    await pilot.pause()
    return screen


async def _submit(screen: ChatScreen, pilot, text: str) -> None:
    screen.input_box.value = text
    await pilot.press("enter")
    await pilot.pause()


async def _wait_until(predicate, timeout: float = 5.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        await asyncio.sleep(0.01)
    return False


def _read_all(db: Path, session_id: int):
    store = SessionStore(db)
    try:
        return store.load_messages(session_id)
    finally:
        store.close()


# ------------------------------------------------------------------ 输入历史

async def test_input_history_navigate_and_persist(tmp_path: Path, _isolated_home) -> None:
    db = tmp_path / "sessions.db"
    app = _app(db, workspace=tmp_path)
    async with app.run_test() as pilot:
        screen = await _booted(pilot, app)
        await _submit(screen, pilot, "第一条")
        await wait_worker(screen._worker)
        await _submit(screen, pilot, "第二条")
        await wait_worker(screen._worker)

        # ↑/↓ 翻阅：上一条 → 上上条 → 下一上条 → 回到草稿
        await pilot.press("up")
        assert screen.input_box.value == "第二条"
        await pilot.press("up")
        assert screen.input_box.value == "第一条"
        await pilot.press("down")
        assert screen.input_box.value == "第二条"
        await pilot.press("down")
        assert screen.input_box.value == ""
        # 草稿保护：输入一半后翻历史，再翻回来
        screen.input_box.value = "草稿"
        await pilot.press("up")
        assert screen.input_box.value == "第二条"
        await pilot.press("down")
        assert screen.input_box.value == "草稿"

    # 持久化到 history 文件，重启（新 App）后仍可召回
    history_file = _isolated_home / "history"
    text = history_file.read_text(encoding="utf-8")
    assert "第一条" in text and "第二条" in text

    app2 = _app(db, workspace=tmp_path)
    async with app2.run_test() as pilot:
        screen = await _booted(pilot, app2)
        await pilot.press("up")
        assert screen.input_box.value == "第二条"
        # 相邻重复提交不产生新条目
        count = len(screen._history)
        await _submit(screen, pilot, "第二条")
        await wait_worker(screen._worker)
        assert len(screen._history) == count


# ------------------------------------------------------------------ 主题

async def test_theme_command(tmp_path: Path) -> None:
    app = _app(tmp_path / "sessions.db", workspace=tmp_path)
    async with app.run_test() as pilot:
        screen = await _booted(pilot, app)

        await _submit(screen, pilot, "/theme")
        await pilot.pause()
        notices = [str(w.content) for w in screen.query(SystemNotice)]
        assert any("可用主题" in t for t in notices)
        assert any("monokai" in t for t in notices)

        await _submit(screen, pilot, "/theme monokai")
        await pilot.pause()
        assert app.theme == "monokai"

        await _submit(screen, pilot, "/theme no-such-theme")
        await pilot.pause()
        notices = [str(w.content) for w in screen.query(SystemNotice)]
        assert any("未知主题" in t for t in notices)
        assert app.theme == "monokai"  # 未变化


async def test_config_theme_applied_at_boot(tmp_path: Path) -> None:
    app = _app(tmp_path / "sessions.db", workspace=tmp_path, theme="nord")
    async with app.run_test() as pilot:
        await pilot.pause()
        assert app.theme == "nord"


async def test_bad_config_theme_kept_default(tmp_path: Path) -> None:
    app = _app(tmp_path / "sessions.db", workspace=tmp_path, theme="no-such-theme")
    async with app.run_test() as pilot:
        screen = await _booted(pilot, app)
        assert app.theme != "no-such-theme"
        notices = [str(w.content) for w in screen.query(SystemNotice)]
        assert any("不存在" in t for t in notices)


# ------------------------------------------------------------------ /retry

async def test_retry_after_provider_error(tmp_path: Path) -> None:
    """流式失败 → /retry 回滚（内存+DB+界面）并重发成功。"""
    db = tmp_path / "sessions.db"
    provider = FlakyProvider(failures=1)
    app = _app(db, provider=provider, workspace=tmp_path)
    async with app.run_test() as pilot:
        screen = await _booted(pilot, app)

        await _submit(screen, pilot, "读一下")
        await wait_worker(screen._worker)
        # 失败轮：历史只有 user（异常前的 partial 为空不入历史）
        assert [m.role for m in screen.agent.messages] == ["user"]
        session_id = screen._session_id
        assert session_id is not None
        assert len(_read_all(db, session_id)) == 1
        notices = [str(w.content) for w in screen.query(SystemNotice)]
        assert any("模拟连接失败" in t for t in notices)

        await _submit(screen, pilot, "/retry")
        await wait_worker(screen._worker)
        await pilot.pause()

        # 重发成功：历史、数据库、界面都只有一轮
        assert [m.role for m in screen.agent.messages] == ["user", "assistant"]
        assert screen.agent.messages[-1].content == "你好，世界"
        persisted = _read_all(db, session_id)
        assert [m.role for m in persisted] == ["user", "assistant"]
        assert len(persisted) == 2
        assert len(screen.query(UserMessage)) == 1
        assert len(screen.query(AssistantMessage)) == 1
        notices = [str(w.content) for w in screen.query(SystemNotice)]
        assert any("已回滚 1 条消息" in t for t in notices)


async def test_retry_regenerates_completed_turn(tmp_path: Path) -> None:
    """对已完成的轮次 /retry = 回滚后重新生成。"""
    db = tmp_path / "sessions.db"
    app = _app(db, workspace=tmp_path)
    async with app.run_test() as pilot:
        screen = await _booted(pilot, app)
        await _submit(screen, pilot, "第一次")
        await wait_worker(screen._worker)
        session_id = screen._session_id
        assert session_id is not None

        await _submit(screen, pilot, "/retry")
        await wait_worker(screen._worker)
        await pilot.pause()

        assert [m.content for m in screen.agent.messages] == ["第一次", "你好，世界"]
        assert len(_read_all(db, session_id)) == 2  # 截断后重写，无重复
        assert len(screen.query(UserMessage)) == 1


async def test_retry_without_turn_shows_error(tmp_path: Path) -> None:
    app = _app(tmp_path / "sessions.db", workspace=tmp_path)
    async with app.run_test() as pilot:
        screen = await _booted(pilot, app)
        await _submit(screen, pilot, "/retry")
        await pilot.pause()
        notices = [str(w.content) for w in screen.query(SystemNotice)]
        assert any("还没有可重试" in t for t in notices)


# ------------------------------------------------------------------ 自动重连

async def test_auto_reconnect(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(chat_mod, "RECONNECT_SECONDS", 0.05)
    provider = FlakyBootProvider(failures=2)
    app = _app(tmp_path / "sessions.db", provider=provider, workspace=tmp_path)
    async with app.run_test() as pilot:
        await pilot.pause()
        screen = app.screen
        assert isinstance(screen, ChatScreen)
        await wait_worker(screen._boot_worker)
        assert screen.model is None  # 首连失败

        # 后台每 0.05s 重试：再失败一次后成功
        assert await _wait_until(lambda: screen.model == "fake-model")
        assert await _wait_until(
            lambda: any(
                "Ollama 已恢复连接" in str(w.content)
                for w in screen.query(SystemNotice)
            )
        )
        assert "等待" in str(screen.status.content) or "就绪" in str(screen.status.content)


# ------------------------------------------------------------------ 智能滚动

async def test_smart_scroll(tmp_path: Path) -> None:
    """上翻阅读时不被新内容拉回底部；回到底部后恢复跟随。"""
    app = _app(tmp_path / "sessions.db", workspace=tmp_path)
    async with app.run_test(size=(80, 20)) as pilot:
        await pilot.pause()
        screen = app.screen
        assert isinstance(screen, ChatScreen)
        await wait_worker(screen._boot_worker)
        await pilot.pause()

        for i in range(30):
            await screen.chat_log.append_message(UserMessage(f"消息 {i} " * 8))
        await pilot.pause()
        assert screen.chat_log.max_scroll_y > 0  # 内容已溢出

        # 翻到顶部后追加：保持位置（不强拉到底）
        screen.chat_log.scroll_to(y=0, animate=False)
        await pilot.pause()
        assert screen.chat_log.scroll_offset.y == 0
        await screen.chat_log.append_message(UserMessage("新消息"))
        await pilot.pause()
        assert screen.chat_log.scroll_offset.y == 0

        # 回到底部后追加：跟随
        screen.chat_log.scroll_to_bottom()
        await pilot.pause()
        assert screen.chat_log.is_vertical_scroll_end
        await screen.chat_log.append_message(UserMessage("再来一条"))
        await pilot.pause()
        assert screen.chat_log.is_vertical_scroll_end
