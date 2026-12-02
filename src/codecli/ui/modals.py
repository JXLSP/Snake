"""模态弹窗：工具执行审批 + 交互式模型选择。"""
from __future__ import annotations

import json
from typing import Any

from textual import on
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Button, Input, OptionList, Static
from textual.widgets.option_list import Option


def format_arguments(tool_name: str, arguments: dict[str, Any]) -> str:
    """把工具参数格式化为用户可读文本。"""
    if tool_name == "write_file":
        path = arguments.get("path", "?")
        content = arguments.get("content", "")
        if not isinstance(content, str):
            content = repr(content)
        lines = content.splitlines()
        shown = "\n".join(lines[:30])
        more = f"\n…（共 {len(lines)} 行，仅预览前 30 行）" if len(lines) > 30 else ""
        return f"路径：{path}\n将写入 {len(content)} 字符：\n\n{shown}{more}"
    if tool_name == "run_command":
        command = arguments.get("command", "?")
        if not isinstance(command, str):
            command = repr(command)
        shown = command if len(command) <= 1500 else command[:1500] + "\n…（已截断）"
        timeout = arguments.get("timeout", 30)
        return f"命令：{shown}\n超时：{timeout} 秒\n工作目录：工作区根"
    try:
        text = json.dumps(arguments, ensure_ascii=False, indent=2)
    except TypeError:
        text = repr(arguments)
    if len(text) > 1500:
        text = text[:1500] + "\n…（已截断）"
    return text


class ApprovalModal(ModalScreen[str]):
    """工具写/命令操作审批弹窗。

    dismiss 结果：
    - ``"allow"``：本次允许执行；
    - ``"always"``：允许并记入会话白名单（仅 run_command 提供）；
    - ``"deny"``：拒绝（n / Esc）。
    """

    BINDINGS = [
        Binding("y", "allow", "允许", priority=True),
        Binding("n", "deny", "拒绝", priority=True),
        Binding("a", "always", "本会话总是允许", priority=True),
        Binding("escape", "deny", "拒绝", show=False, priority=True),
    ]

    DEFAULT_CSS = """
    ApprovalModal {
        align: center middle;
    }
    #dialog {
        width: 72;
        max-width: 90%;
        height: auto;
        max-height: 85%;
        background: $surface;
        border: thick $warning;
        padding: 1 2;
    }
    #title {
        text-style: bold;
        margin-bottom: 1;
    }
    #args {
        height: auto;
        max-height: 20;
        border: round $panel;
        background: $boost;
        padding: 0 1;
    }
    #buttons {
        height: 3;
        margin-top: 1;
        align-horizontal: center;
    }
    """

    def __init__(
        self,
        tool_name: str,
        arguments: dict[str, Any],
        *,
        allow_always: bool = False,
    ) -> None:
        super().__init__()
        self._tool_name = tool_name
        self._arguments = arguments
        self._allow_always = allow_always

    def compose(self) -> ComposeResult:
        with Vertical(id="dialog"):
            yield Static(f"允许执行 {self._tool_name}？", id="title")
            with VerticalScroll(id="args"):
                yield Static(
                    format_arguments(self._tool_name, self._arguments),
                    markup=False,
                )
            with Horizontal(id="buttons"):
                yield Button("允许 (y)", id="allow", variant="success")
                if self._allow_always:
                    yield Button("总是允许 (a)", id="always", variant="warning")
                yield Button("拒绝 (n)", id="deny", variant="error")

    @on(Button.Pressed, "#allow")
    def _allow(self) -> None:
        self.dismiss("allow")

    @on(Button.Pressed, "#always")
    def _always(self) -> None:
        self.dismiss("always")

    @on(Button.Pressed, "#deny")
    def _deny(self) -> None:
        self.dismiss("deny")

    def action_allow(self) -> None:
        self.dismiss("allow")

    def action_deny(self) -> None:
        self.dismiss("deny")

    def action_always(self) -> None:
        if self._allow_always:
            self.dismiss("always")


class ModelPickerModal(ModalScreen[str | None]):
    """交互式模型选择弹窗（/models，opencode 风格）。

    输入即过滤，↑/↓ 移动高亮，Enter 确认，Esc 取消。
    dismiss 结果为选中的模型名；取消时为 None。
    """

    BINDINGS = [
        Binding("escape", "cancel", "取消", priority=True),
        Binding("up", "move_up", "上一项", show=False),
        Binding("down", "move_down", "下一项", show=False),
    ]

    DEFAULT_CSS = """
    ModelPickerModal {
        align: center middle;
    }
    ModelPickerModal #dialog {
        width: 60;
        max-width: 90%;
        height: auto;
        max-height: 85%;
        background: $surface;
        border: thick $accent;
        padding: 1 2;
    }
    ModelPickerModal #title {
        text-style: bold;
        margin-bottom: 1;
    }
    ModelPickerModal #filter {
        margin-bottom: 1;
    }
    ModelPickerModal #options {
        height: auto;
        max-height: 16;
        border: round $panel;
    }
    ModelPickerModal #hint {
        color: $text-muted;
        margin-top: 1;
    }
    """

    def __init__(self, models: list[str], current: str | None = None) -> None:
        super().__init__()
        self._models = list(models)
        self._current = current

    def compose(self) -> ComposeResult:
        with Vertical(id="dialog"):
            yield Static("选择模型", id="title")
            yield Input(placeholder="输入过滤…", id="filter")
            yield OptionList(id="options", markup=False)
            yield Static(
                "↑/↓ 选择 · Enter 确认 · Esc 取消 · 输入即过滤", id="hint"
            )

    def on_mount(self) -> None:
        self._rebuild("")
        self.query_one("#filter", Input).focus()

    # ------------------------------------------------------------------ 列表

    @on(Input.Changed, "#filter")
    def _filter_changed(self, event: Input.Changed) -> None:
        self._rebuild(event.value)

    def _rebuild(self, filter_text: str) -> None:
        """按关键字重建选项；当前模型置顶并预高亮。"""
        option_list = self.query_one("#options", OptionList)
        option_list.clear_options()
        keyword = filter_text.strip().lower()
        names = [m for m in self._models if keyword in m.lower()]
        if self._current in names:  # 当前模型置顶，打开即见
            names.remove(self._current)
            names.insert(0, self._current)
        if not names:
            option_list.add_option(Option("（无匹配模型）", disabled=True))
            return
        for m in names:
            label = f"● {m}（当前）" if m == self._current else f"  {m}"
            option_list.add_option(Option(label, id=m))
        option_list.highlighted = 0

    # ------------------------------------------------------------------ 确认/取消

    def on_input_submitted(self, event: Input.Submitted) -> None:
        """过滤框内按 Enter = 确认当前高亮项。"""
        event.stop()
        self.action_confirm()

    def on_option_list_option_selected(
        self, event: OptionList.OptionSelected
    ) -> None:
        """鼠标点击或列表聚焦时的 Enter 确认。"""
        if event.option.id is not None:
            self.dismiss(event.option.id)

    def action_move_up(self) -> None:
        self.query_one("#options", OptionList).action_cursor_up()

    def action_move_down(self) -> None:
        self.query_one("#options", OptionList).action_cursor_down()

    def action_confirm(self) -> None:
        option = self.query_one("#options", OptionList).highlighted_option
        if option is not None and option.id is not None:
            self.dismiss(option.id)

    def action_cancel(self) -> None:
        self.dismiss(None)
