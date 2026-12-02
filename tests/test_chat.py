"""ChatScreen UI 集成测试（假 Provider，无网络依赖）。"""
from textual.widgets import Input

from codecli.app import CodeCliApp
from codecli.config import Config
from codecli.ui.chat import ChatScreen
from codecli.ui.widgets import AssistantMessage, UserMessage

from fakes import FakeProvider, SlowProvider, wait_worker


async def _booted_screen(pilot, app) -> ChatScreen:
    """等待主屏挂载、启动检查完成。"""
    await pilot.pause()
    screen = app.screen
    assert isinstance(screen, ChatScreen)
    await wait_worker(screen._boot_worker)
    await pilot.pause()
    return screen


async def test_chat_roundtrip() -> None:
    app = CodeCliApp(config=Config(model="fake-model"), provider=FakeProvider())
    async with app.run_test() as pilot:
        screen = await _booted_screen(pilot, app)
        assert screen.model == "fake-model"

        screen.input_box.value = "在吗"
        await pilot.press("enter")
        await pilot.pause()
        await wait_worker(screen._worker)

        assistant = screen.query_one(AssistantMessage)
        assert assistant.text == "你好，世界"
        assert isinstance(screen.query_one(UserMessage), UserMessage)
        assert screen.agent.messages[-1].content == "你好，世界"
        assert screen.input_box.disabled is False
        assert screen.input_box.value == ""


async def test_interrupt_saves_partial_reply() -> None:
    app = CodeCliApp(config=Config(model="fake-model"), provider=SlowProvider())
    async with app.run_test() as pilot:
        screen = await _booted_screen(pilot, app)

        screen.input_box.value = "hi"
        await pilot.press("enter")
        await pilot.pause()

        # 等待第一段输出出现
        assistant = None
        for _ in range(100):
            found = screen.query(AssistantMessage)
            if found and found.first().text:
                assistant = found.first()
                break
            await pilot.pause()
        assert assistant is not None
        assert assistant.text == "前半"

        # 中断
        screen.action_interrupt()
        await wait_worker(screen._worker)
        await pilot.pause()

        assert assistant.text == "前半"
        assert screen.agent.messages[-1].content == "前半"
        assert screen.input_box.disabled is False


async def test_slash_commands() -> None:
    app = CodeCliApp(config=Config(model="fake-model"), provider=FakeProvider())
    async with app.run_test() as pilot:
        screen = await _booted_screen(pilot, app)

        screen.input_box.value = "/help"
        await pilot.press("enter")
        await pilot.pause()
        # /help 应挂载一条系统通知
        notices = screen.query("SystemNotice")
        assert notices

        screen.input_box.value = "/model"
        await pilot.press("enter")
        await pilot.pause()
        assert screen.query("SystemNotice").first() is not None

        assert screen.input_box.disabled is False
        assert isinstance(screen.query_one(Input), Input)
