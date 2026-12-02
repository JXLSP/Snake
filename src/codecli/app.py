"""codecli 主应用：App 外壳，界面在 ui.chat.ChatScreen。"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

from textual.app import App

from codecli.config import Config, load_config
from codecli.providers.base import BaseProvider
from codecli.ui.chat import ChatScreen

__version__ = "0.9.0"


class CodeCliApp(App[None]):
    """codecli：Claude Code 风格的本地终端编码助手。"""

    TITLE = "codecli"
    SUB_TITLE = "本地编码助手 · Ollama"

    CSS_PATH = "styles.tcss"

    def __init__(
        self,
        config: Config | None = None,
        provider: BaseProvider | None = None,
        workspace: Path | None = None,
    ) -> None:
        super().__init__()
        self._config = config or load_config()
        self._provider = provider
        self._workspace = workspace

    async def on_mount(self) -> None:
        await self.push_screen(
            ChatScreen(self._config, self._provider, workspace=self._workspace)
        )


def main(argv: list[str] | None = None) -> None:
    """命令行入口：`codecli`（`--version` 可无终端验证安装）。"""
    parser = argparse.ArgumentParser(
        prog="codecli", description="Claude Code 风格的本地终端 AI 编码助手"
    )
    parser.add_argument(
        "--version", action="version", version=f"%(prog)s {__version__}"
    )
    parser.parse_args(argv)
    try:
        app = CodeCliApp()
    except ValueError as exc:  # 配置文件语法错误等
        print(f"启动失败：{exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    app.run()
