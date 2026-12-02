"""/models 交互式模型选择弹窗 UI 测试。"""
from __future__ import annotations

from pathlib import Path

from textual.widgets import OptionList

from codecli.app import CodeCliApp
from codecli.config import Config
from codecli.providers.base import ProviderError
from codecli.ui.chat import ChatScreen
from codecli.ui.modals import ModelPickerModal
from codecli.ui.widgets import SystemNotice

from fakes import FakeProvider, wait_worker


class MultiModelProvider(FakeProvider):
    """返回多个模型的假 Provider。"""

    def __init__(self, models: list[str]) -> None:
        super().__init__()
        self._models = models

    async def list_models(self) -> list[str]:
        return list(self._models)


def _app(db: Path, provider, workspace: Path, model: str = "model-a") -> CodeCliApp:
    return CodeCliApp(
        config=Config(model=model, db_path=db),
        provider=provider,
        workspace=workspace,
    )


async def _booted(pilot, app) -> ChatScreen:
    await pilot.pause()
    screen = app.screen
    assert isinstance(screen, ChatScreen)
    await wait_worker(screen._boot_worker)
    await pilot.pause()
    return screen


async def _open_picker(screen: ChatScreen, pilot) -> ModelPickerModal:
    screen.input_box.value = "/models"
    await pilot.press("enter")
    await pilot.pause()
    modal = pilot.app.screen
    assert isinstance(modal, ModelPickerModal)
    return modal


def _options(modal: ModelPickerModal) -> list[str | None]:
    return [o.id for o in modal.query_one("#options", OptionList).options]


async def test_picker_switch_with_arrows(tmp_path: Path) -> None:
    """↑/↓ 移动高亮，Enter 确认切换。"""
    provider = MultiModelProvider(["model-a", "model-b", "model-c"])
    app = _app(tmp_path / "sessions.db", provider, tmp_path)
    async with app.run_test() as pilot:
        screen = await _booted(pilot, app)
        assert screen.model == "model-a"

        modal = await _open_picker(screen, pilot)
        options = modal.query_one("#options", OptionList)
        # 当前模型置顶并预高亮
        assert _options(modal) == ["model-a", "model-b", "model-c"]
        assert options.highlighted == 0

        await pilot.press("down")
        await pilot.press("down")
        assert options.highlighted == 2
        await pilot.press("enter")
        await pilot.pause()
        await pilot.pause()  # 通知走 call_after_refresh，等一次刷新

        assert not isinstance(app.screen, ModelPickerModal)  # 弹窗已关
        assert screen.model == "model-c"
        assert "model-c" in str(screen.status.content)  # 状态栏同步
        notices = [str(w.content) for w in screen.query(SystemNotice)]
        assert any("已切换模型 → model-c" in t for t in notices)


async def test_picker_cancel_keeps_model(tmp_path: Path) -> None:
    """Esc 取消：不切换、无提示。"""
    provider = MultiModelProvider(["model-a", "model-b"])
    app = _app(tmp_path / "sessions.db", provider, tmp_path)
    async with app.run_test() as pilot:
        screen = await _booted(pilot, app)
        await _open_picker(screen, pilot)

        await pilot.press("down")  # 移到 model-b 再取消
        await pilot.press("escape")
        await pilot.pause()

        assert not isinstance(app.screen, ModelPickerModal)
        assert screen.model == "model-a"
        notices = [str(w.content) for w in screen.query(SystemNotice)]
        assert not any("已切换模型" in t for t in notices)


async def test_picker_filter_then_select(tmp_path: Path) -> None:
    """输入即过滤；Enter 确认过滤后的唯一项。"""
    provider = MultiModelProvider(["qwen3.5:0.8b", "llama3.2:1b", "bge-m3"])
    app = _app(tmp_path / "sessions.db", provider, tmp_path)
    async with app.run_test() as pilot:
        screen = await _booted(pilot, app)
        assert screen.model == "qwen3.5:0.8b"  # config 模型存在，boot 选中它

        modal = await _open_picker(screen, pilot)
        await pilot.press(*"LLAMA")  # 大小写不敏感
        await pilot.pause()
        assert _options(modal) == ["llama3.2:1b"]

        await pilot.press("enter")
        await pilot.pause()
        assert screen.model == "llama3.2:1b"


async def test_picker_filter_no_match(tmp_path: Path) -> None:
    """过滤无匹配：显示占位项，Enter 不误切换，Esc 可退出。"""
    provider = MultiModelProvider(["model-a", "model-b"])
    app = _app(tmp_path / "sessions.db", provider, tmp_path)
    async with app.run_test() as pilot:
        screen = await _booted(pilot, app)
        modal = await _open_picker(screen, pilot)

        await pilot.press(*"zzz")
        await pilot.pause()
        assert _options(modal) == [None]  # 占位项无 id
        await pilot.press("enter")
        await pilot.pause()
        assert isinstance(app.screen, ModelPickerModal)  # 未误关
        assert screen.model == "model-a"

        await pilot.press("escape")
        await pilot.pause()
        assert not isinstance(app.screen, ModelPickerModal)


async def test_models_command_provider_error(tmp_path: Path) -> None:
    """Ollama 掉线时 /models：错误提示，不弹窗。"""
    provider = MultiModelProvider(["model-a"])
    app = _app(tmp_path / "sessions.db", provider, tmp_path)
    async with app.run_test() as pilot:
        screen = await _booted(pilot, app)

        async def boom() -> list[str]:
            raise ProviderError("Ollama 未启动")

        screen.provider.list_models = boom  # 模拟 boot 之后掉线
        screen.input_box.value = "/models"
        await pilot.press("enter")
        await pilot.pause()

        assert not isinstance(app.screen, ModelPickerModal)
        notices = [str(w.content) for w in screen.query(SystemNotice)]
        assert any("Ollama 未启动" in t for t in notices)
