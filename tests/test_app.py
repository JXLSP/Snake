"""应用冒烟测试：可启动、可输入。"""
import pytest
from textual.widgets import Input

from codecli.app import CodeCliApp, __version__, main
from codecli.config import Config
from codecli.ui.chat import ChatScreen

from fakes import FakeProvider, wait_worker


async def test_app_boots_and_echoes_input() -> None:
    app = CodeCliApp(config=Config(model="fake-model"), provider=FakeProvider())
    async with app.run_test() as pilot:
        await pilot.pause()
        screen = app.screen
        assert isinstance(screen, ChatScreen)

        await pilot.press(*"hi")
        await pilot.press("enter")
        assert screen.query_one(Input).value == ""

        await wait_worker(screen._worker)


def test_main_version_flag(capsys: pytest.CaptureFixture[str]) -> None:
    """`codecli --version`：打印版本并以 0 退出（无终端也可验证安装）。"""
    with pytest.raises(SystemExit) as excinfo:
        main(["--version"])
    assert excinfo.value.code == 0
    out = capsys.readouterr().out
    assert f"codecli {__version__}" in out


def test_main_version_matches_pyproject() -> None:
    """app.__version__ 与 pyproject 版本一致（发布一致性）。"""
    import tomllib
    from pathlib import Path

    pyproject = Path(__file__).parent.parent / "pyproject.toml"
    data = tomllib.loads(pyproject.read_text(encoding="utf-8"))
    assert data["project"]["version"] == __version__
