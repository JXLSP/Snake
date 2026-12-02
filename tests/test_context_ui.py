"""上下文管理 UI 集成测试：小窗口触发裁剪 + 摘要提示 + 状态栏 token 显示。"""
from __future__ import annotations

from pathlib import Path

from codecli.app import CodeCliApp
from codecli.config import Config
from codecli.ui.chat import ChatScreen
from codecli.ui.widgets import SystemNotice

from fakes import FakeProvider, wait_worker


async def test_small_window_trims_and_shows_tokens(tmp_path: Path) -> None:
    """context_window=800：早期轮合并摘要，历史不动，状态栏显示 token。"""
    filler = "填充" * 300  # ~600 token，两条即撑爆 800 窗口
    db = tmp_path / "sessions.db"
    app = CodeCliApp(
        config=Config(model="fake-model", db_path=db, context_window=800),
        provider=FakeProvider(),
        workspace=tmp_path,
    )
    async with app.run_test() as pilot:
        await pilot.pause()
        screen = app.screen
        assert isinstance(screen, ChatScreen)
        await wait_worker(screen._boot_worker)
        await pilot.pause()

        for text in ("问题一", "问题二", "问题三"):
            screen.input_box.value = text + filler
            await pilot.press("enter")
            await wait_worker(screen._worker)
            await pilot.pause()

        # 历史完整保留（3 轮 × user/assistant），裁剪不破坏历史
        assert len(screen.agent.messages) == 6
        assert screen.agent.messages[0].content.startswith("问题一")

        # 最后一次请求：system 含摘要，且不含最早的大填充轮
        last_request = screen.provider.requests[-1]
        system = last_request[0]
        assert system.role == "system"
        assert "摘要" in (system.content or "")
        request_history_roles = [m.role for m in last_request[1:]]
        assert request_history_roles[0] == "user"  # 无孤儿 tool/assistant 开头
        assert all("问题一" not in (m.content or "") for m in last_request[1:])
        assert any("问题三" in (m.content or "") for m in last_request[1:])

        # 界面出现摘要提示（第二轮起触发，且只在增长时提示）
        notices = [str(w.content) for w in screen.query(SystemNotice)]
        assert any("摘要" in t for t in notices)

        # 状态栏显示 token 用量：真实 usage 42 / 窗口 800
        status_text = str(screen.status.content)
        assert "42/800 tok" in status_text
