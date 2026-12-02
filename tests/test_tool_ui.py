"""ChatScreen 工具调用 UI 集成测试（假 Provider，无网络依赖）。

覆盖：
- 工具卡片（ToolCallCard）渲染与最终回复；
- 写操作审批弹窗（ApprovalModal）：y 允许 / n 拒绝 / Esc 视为拒绝；
- run_command 审批：y 执行 / n 拒绝 / a 总是允许（会话白名单，第二轮免弹窗）。
"""
import asyncio
import json

from textual.widgets import Static

from codecli.app import CodeCliApp
from codecli.config import Config
from codecli.ui.chat import ChatScreen
from codecli.ui.modals import ApprovalModal
from codecli.ui.widgets import AssistantMessage, ToolCallCard

from fakes import RepeatingToolProvider, ToolCallProvider, wait_worker


async def _booted_screen(pilot, app) -> ChatScreen:
    """等待主屏挂载、启动检查完成。"""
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


async def _wait_modal(pilot, app, max_polls: int = 200) -> ApprovalModal | None:
    """轮询等待审批弹窗出现。"""
    for _ in range(max_polls):
        if isinstance(app.screen, ApprovalModal):
            return app.screen
        await pilot.pause()
    return None


async def _write_app(tmp_path, provider):
    return CodeCliApp(
        config=Config(model="fake-model"),
        provider=provider,
        workspace=tmp_path,
    )


async def test_tool_card_renders_and_result(tmp_path) -> None:
    (tmp_path / "hello.txt").write_text("hello\n", encoding="utf-8")
    app = await _write_app(tmp_path, ToolCallProvider())
    async with app.run_test() as pilot:
        screen = await _booted_screen(pilot, app)
        await _submit(screen, pilot, "读 hello.txt")
        await wait_worker(screen._worker)
        await pilot.pause()

        cards = screen.query(ToolCallCard)
        assert len(cards) == 1
        card = cards.first()
        assert "read_file" in card.title
        assert card.title.startswith("✓")
        assert card.has_class("-ok")
        assert "hello" in str(card._body.content)

        assistant = screen.query_one(AssistantMessage)
        assert assistant.text == "文件内容是 hello"
        assert screen.agent.messages[-1].content == "文件内容是 hello"
        assert screen.input_box.disabled is False


async def test_write_approval_allowed(tmp_path) -> None:
    provider = ToolCallProvider(
        tool_name="write_file",
        arguments='{"path": "out.txt", "content": "hi"}',
        final_text="已写入",
    )
    app = await _write_app(tmp_path, provider)
    async with app.run_test() as pilot:
        screen = await _booted_screen(pilot, app)
        await _submit(screen, pilot, "写入 out.txt")

        modal = await _wait_modal(pilot, app)
        assert isinstance(modal, ApprovalModal)
        assert modal._arguments.get("path") == "out.txt"
        texts = [str(w.content) for w in modal.query(Static)]
        assert any("out.txt" in t for t in texts)

        await pilot.press("y")
        await wait_worker(screen._worker)
        await pilot.pause()

        assert (tmp_path / "out.txt").read_text(encoding="utf-8") == "hi"
        # 弹窗关闭，回到主屏
        assert isinstance(app.screen, ChatScreen)
        cards = screen.query(ToolCallCard)
        assert cards and cards.first().has_class("-ok")
        assert screen.query_one(AssistantMessage).text == "已写入"
        assert screen.input_box.disabled is False


async def test_write_approval_denied(tmp_path) -> None:
    provider = ToolCallProvider(
        tool_name="write_file",
        arguments='{"path": "out.txt", "content": "hi"}',
        final_text="好的，我不写了",
    )
    app = await _write_app(tmp_path, provider)
    async with app.run_test() as pilot:
        screen = await _booted_screen(pilot, app)
        await _submit(screen, pilot, "写入 out.txt")

        modal = await _wait_modal(pilot, app)
        assert isinstance(modal, ApprovalModal)

        await pilot.press("n")
        await wait_worker(screen._worker)
        await pilot.pause()

        assert not (tmp_path / "out.txt").exists()
        cards = screen.query(ToolCallCard)
        assert cards and cards.first().has_class("-error")
        tool_msgs = [m for m in screen.agent.messages if m.role == "tool"]
        assert tool_msgs and "拒绝" in tool_msgs[0].content
        assert screen.query_one(AssistantMessage).text == "好的，我不写了"


async def test_write_approval_escape_denies(tmp_path) -> None:
    provider = ToolCallProvider(
        tool_name="write_file",
        arguments='{"path": "out.txt", "content": "hi"}',
        final_text="已取消",
    )
    app = await _write_app(tmp_path, provider)
    async with app.run_test() as pilot:
        screen = await _booted_screen(pilot, app)
        await _submit(screen, pilot, "写入 out.txt")

        modal = await _wait_modal(pilot, app)
        assert isinstance(modal, ApprovalModal)

        await pilot.press("escape")
        await wait_worker(screen._worker)
        await pilot.pause()

        assert not (tmp_path / "out.txt").exists()
        assert isinstance(app.screen, ChatScreen)


# ---------------------------------------------------------------- run_command

# 用 python 自身当“被模型执行的命令”，副作用是写文件，跨平台且无害
_CMD_WRITE_FILE = 'python -c "open(\'ran.txt\', \'w\').write(\'ok\')"'


def _cmd_args(command: str) -> str:
    return json.dumps({"command": command, "timeout": 30}, ensure_ascii=False)


async def test_run_command_approval_allowed(tmp_path) -> None:
    provider = RepeatingToolProvider(
        tool_name="run_command",
        arguments=_cmd_args(_CMD_WRITE_FILE),
        final_text="命令已执行",
    )
    app = await _write_app(tmp_path, provider)
    async with app.run_test() as pilot:
        screen = await _booted_screen(pilot, app)
        await _submit(screen, pilot, "执行命令")

        modal = await _wait_modal(pilot, app)
        assert isinstance(modal, ApprovalModal)
        assert modal._allow_always is True  # run_command 提供“总是允许”
        texts = [str(w.content) for w in modal.query(Static)]
        assert any("python -c" in t for t in texts)

        await pilot.press("y")
        await wait_worker(screen._worker)
        await pilot.pause()

        assert (tmp_path / "ran.txt").read_text(encoding="utf-8") == "ok"
        cards = screen.query(ToolCallCard)
        assert cards and cards.first().has_class("-ok")
        assert "run_command" in cards.first().title  # 标签含命令摘要
        assert screen.query_one(AssistantMessage).text == "命令已执行"


async def test_run_command_approval_denied(tmp_path) -> None:
    provider = RepeatingToolProvider(
        tool_name="run_command",
        arguments=_cmd_args(_CMD_WRITE_FILE),
        final_text="好的，不执行了",
    )
    app = await _write_app(tmp_path, provider)
    async with app.run_test() as pilot:
        screen = await _booted_screen(pilot, app)
        await _submit(screen, pilot, "执行命令")

        modal = await _wait_modal(pilot, app)
        assert isinstance(modal, ApprovalModal)

        await pilot.press("n")
        await wait_worker(screen._worker)
        await pilot.pause()

        assert not (tmp_path / "ran.txt").exists()
        cards = screen.query(ToolCallCard)
        assert cards and cards.first().has_class("-error")
        tool_msgs = [m for m in screen.agent.messages if m.role == "tool"]
        assert tool_msgs and "拒绝" in tool_msgs[0].content


async def test_run_command_always_allow_skips_modal_next_time(tmp_path) -> None:
    provider = RepeatingToolProvider(
        tool_name="run_command",
        arguments=_cmd_args(_CMD_WRITE_FILE),
        final_text="完成",
    )
    app = await _write_app(tmp_path, provider)
    async with app.run_test() as pilot:
        screen = await _booted_screen(pilot, app)

        # 第一轮：按 a，命令执行并进入会话白名单
        await _submit(screen, pilot, "第一次执行")
        modal = await _wait_modal(pilot, app)
        assert isinstance(modal, ApprovalModal)
        await pilot.press("a")
        await wait_worker(screen._worker)
        await pilot.pause()
        assert (tmp_path / "ran.txt").read_text(encoding="utf-8") == "ok"
        assert _CMD_WRITE_FILE in screen._cmd_whitelist

        # 第二轮：同一命令不再弹窗，直接执行
        (tmp_path / "ran.txt").unlink()
        await _submit(screen, pilot, "再执行一次")
        try:
            await asyncio.wait_for(wait_worker(screen._worker), 60)
        except asyncio.TimeoutError:
            raise AssertionError("第二轮又弹出了审批弹窗（白名单应直接放行）")
        await pilot.pause()

        assert (tmp_path / "ran.txt").read_text(encoding="utf-8") == "ok"
        assert isinstance(app.screen, ChatScreen)  # 全程没有弹窗
        assert len(screen.query(ToolCallCard)) == 2
