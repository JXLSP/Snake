"""会话持久化 UI 集成测试（假 Provider + 真实 SQLite 临时库）。

覆盖 M4 验收：重启后恢复会话、/clear 开新会话、/model 切换随会话持久化。
"""
from __future__ import annotations

from pathlib import Path

import pytest

from codecli.app import CodeCliApp
from codecli.config import Config
from codecli.storage import SessionStore
from codecli.ui.chat import ChatScreen
from codecli.ui.widgets import AssistantMessage, SystemNotice, ToolCallCard, UserMessage

from fakes import FakeProvider, ToolCallProvider, wait_worker


class MultiModelProvider(FakeProvider):
    """提供多个可选模型的假 Provider（测 /model 切换）。"""

    async def list_models(self) -> list[str]:
        return ["fake-model", "other-model"]


@pytest.fixture
def db(tmp_path: Path) -> Path:
    return tmp_path / "sessions.db"


def _app(db: Path, provider=None, workspace: Path | None = None) -> CodeCliApp:
    # 注意：provider=None 会让 ChatScreen 回落到真实 OllamaProvider，测试必须默认用假
    return CodeCliApp(
        config=Config(model="fake-model", db_path=db),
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


def _read_all(db: Path, session_id: int):
    store = SessionStore(db)
    try:
        return store.load_messages(session_id)
    finally:
        store.close()


async def test_messages_persisted_to_session(db) -> None:
    app = _app(db)
    async with app.run_test() as pilot:
        screen = await _booted(pilot, app)
        await _submit(screen, pilot, "你好")
        await wait_worker(screen._worker)

        assert screen._session_id is not None
        persisted = _read_all(db, screen._session_id)
        assert [m.role for m in persisted] == ["user", "assistant"]
        assert persisted[0].content == "你好"
        assert persisted[1].content == "你好，世界"


async def test_tool_history_persisted_and_restored(db, tmp_path) -> None:
    (tmp_path / "hello.txt").write_text("hello\n", encoding="utf-8")
    app = _app(db, provider=ToolCallProvider(), workspace=tmp_path)
    async with app.run_test() as pilot:
        screen = await _booted(pilot, app)
        await _submit(screen, pilot, "读文件")
        await wait_worker(screen._worker)
        session_id = screen._session_id
        assert session_id is not None

    persisted = _read_all(db, session_id)
    assert [m.role for m in persisted] == ["user", "assistant", "tool", "assistant"]
    assert persisted[1].tool_calls[0].name == "read_file"
    assert persisted[2].tool_call_id == persisted[1].tool_calls[0].id

    # 重启（新 App 实例）后 /resume：历史与工具卡片都恢复
    app2 = _app(db)
    async with app2.run_test() as pilot:
        screen = await _booted(pilot, app2)
        await _submit(screen, pilot, f"/resume {session_id}")
        await pilot.pause()
        assert screen._session_id == session_id
        assert screen.agent.messages == persisted
        assert len(screen.query(ToolCallCard)) == 1
        assert screen.query(ToolCallCard).first().title.startswith("✓")


async def test_resume_after_restart_continues_session(db) -> None:
    app = _app(db)
    async with app.run_test() as pilot:
        screen = await _booted(pilot, app)
        await _submit(screen, pilot, "第一条")
        await wait_worker(screen._worker)
        first_id = screen._session_id
        assert first_id is not None

    app2 = _app(db)
    async with app2.run_test() as pilot:
        screen = await _booted(pilot, app2)
        assert screen._session_id is None  # 未恢复前没有活动会话

        # /resume 列出历史会话
        await _submit(screen, pilot, "/resume")
        await pilot.pause()
        notices = [str(w.content) for w in screen.query(SystemNotice)]
        assert any("第一条" in t for t in notices)

        # 恢复后继续对话，追加到同一会话
        await _submit(screen, pilot, f"/resume {first_id}")
        await pilot.pause()
        assert screen._session_id == first_id
        assert screen.agent.messages[0].content == "第一条"
        assert len(screen.query(UserMessage)) == 1
        assert len(screen.query(AssistantMessage)) == 1

        await _submit(screen, pilot, "第二条")
        await wait_worker(screen._worker)

    persisted = _read_all(db, first_id)
    assert [m.content for m in persisted] == [
        "第一条",
        "你好，世界",
        "第二条",
        "你好，世界",
    ]


async def test_clear_starts_new_session(db) -> None:
    app = _app(db)
    async with app.run_test() as pilot:
        screen = await _booted(pilot, app)
        await _submit(screen, pilot, "旧话题")
        await wait_worker(screen._worker)
        first_id = screen._session_id
        assert first_id is not None

        await _submit(screen, pilot, "/clear")
        await pilot.pause()
        assert screen._session_id is None
        assert screen.agent.messages == []

        await _submit(screen, pilot, "新话题")
        await wait_worker(screen._worker)
        assert screen._session_id is not None
        assert screen._session_id != first_id

    store = SessionStore(db)
    try:
        sessions = store.list_sessions()
        assert len(sessions) == 2
        assert screen._session_id == sessions[0].id  # 最新在前
    finally:
        store.close()


async def test_model_switch_persisted_and_restored(db) -> None:
    app = _app(db, provider=MultiModelProvider())
    async with app.run_test() as pilot:
        screen = await _booted(pilot, app)
        await _submit(screen, pilot, "你好")
        await wait_worker(screen._worker)
        session_id = screen._session_id
        assert session_id is not None

        await _submit(screen, pilot, "/model other-model")
        await pilot.pause()
        assert screen.model == "other-model"
        assert screen._session_id == session_id

    store = SessionStore(db)
    try:
        assert store.get(session_id).model == "other-model"
    finally:
        store.close()

    # 重启恢复会话时沿用记录的模型
    app2 = _app(db, provider=MultiModelProvider())
    async with app2.run_test() as pilot:
        screen = await _booted(pilot, app2)
        assert screen.model == "fake-model"
        await _submit(screen, pilot, f"/resume {session_id}")
        await pilot.pause()
        assert screen.model == "other-model"


async def test_resume_bad_ref_shows_error(db) -> None:
    app = _app(db)
    async with app.run_test() as pilot:
        screen = await _booted(pilot, app)
        await _submit(screen, pilot, "/resume 999")
        await pilot.pause()
        notices = screen.query(SystemNotice)
        assert notices
        assert "未找到会话" in str(notices.first().content)
        assert screen._session_id is None
