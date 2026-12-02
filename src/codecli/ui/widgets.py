"""TUI 组件：消息流、用户/助手消息、思考折叠块、工具卡片、状态栏。"""
from __future__ import annotations

import json
from typing import Any

from textual.app import ComposeResult
from textual.containers import VerticalScroll
from textual.widget import Widget
from textual.widgets import Collapsible, Markdown, Static

_UNSET = object()
"""set_state 的“未提供”哨兵：只有显式传入的字段才会被更新。"""


def _fmt_tokens(n: int) -> str:
    """token 数的紧凑显示：1200 → 1.2k，950 → 950。"""
    return f"{n / 1000:.1f}k" if n >= 1000 else str(n)


class StatusBar(Static):
    """底部状态栏：模型、忙闲状态、token 用量、阶段详情。"""

    DEFAULT_CSS = """
    StatusBar {
        height: 1;
        background: $boost;
        color: $text-muted;
    }
    """

    def __init__(self, **kwargs: Any) -> None:
        # 透传 id/classes 等 Textual 关键字参数
        super().__init__("", **kwargs)
        self._model: str | None = None
        self._busy = False
        self._detail = ""
        self._tokens: int | None = None
        """最近一次请求的 token 数（真实 usage 优先，否则用估算值）。"""
        # 注意：不能叫 _context，会遮蔽 MessagePump._context 上下文管理器
        self._context_window: int | None = None
        """上下文窗口（token），用于显示占用比例。"""

    def set_state(
        self,
        *,
        model: str | None = _UNSET,
        busy: bool = _UNSET,
        detail: str = _UNSET,
        tokens: int | None = _UNSET,
        context: int | None = _UNSET,
    ) -> None:
        """更新状态栏字段；只更新显式传入的字段，其余保持不变。"""
        if model is not _UNSET:
            self._model = model
        if busy is not _UNSET:
            self._busy = busy
        if detail is not _UNSET:
            self._detail = detail
        if tokens is not _UNSET:
            self._tokens = tokens
        if context is not _UNSET:
            self._context_window = context
        self._refresh_display()

    def _refresh_display(self) -> None:
        """重绘状态行（注意不能叫 _render，那是 Widget 的渲染钩子）。"""
        icon = "◐" if self._busy else "●"
        parts = [f"{icon} {self._model or '未连接'}"]
        if self._tokens is not None:
            if self._context_window:
                parts.append(
                    f"{_fmt_tokens(self._tokens)}/{_fmt_tokens(self._context_window)} tok"
                )
            else:
                parts.append(f"{_fmt_tokens(self._tokens)} tok")
        if self._detail:
            parts.append(self._detail)
        self.update(" · ".join(parts))


class ChatLog(VerticalScroll):
    """消息流容器（跟随到底；用户上翻阅读时暂停自动跟随）。"""

    DEFAULT_CSS = """
    ChatLog {
        height: 1fr;
        border: round $panel;
        padding: 0 1;
    }
    """

    async def append_message(self, widget: Widget) -> None:
        """挂载一条消息；挂载前已在底部才跟随滚动（阅读历史时不打扰）。"""
        follow = self.is_vertical_scroll_end
        await self.mount(widget)
        if follow:
            self.scroll_to_bottom()

    def follow_if_at_bottom(self) -> None:
        """流式输出期间的智能跟随：只有当前在底部才滚。"""
        if self.is_vertical_scroll_end:
            self.scroll_to_bottom()

    def scroll_to_bottom(self) -> None:
        self.scroll_end(animate=False)


class UserMessage(Static):
    """用户消息（原文渲染，不解析 markup）。"""

    DEFAULT_CSS = """
    UserMessage {
        background: $boost;
        border-left: heavy $accent;
        padding: 0 2;
        margin: 1 0;
        width: 1fr;
    }
    """

    def __init__(self, text: str) -> None:
        super().__init__(text, markup=False)


class SystemNotice(Static):
    """系统提示 / 错误通知。"""

    DEFAULT_CSS = """
    SystemNotice {
        color: $text-muted;
        background: $surface;
        border: round $panel;
        padding: 0 2;
        margin: 1 0;
        width: 1fr;
    }
    SystemNotice.-error {
        color: $text;
        border: round $error;
    }
    """

    def __init__(self, text: str, *, error: bool = False) -> None:
        super().__init__(text, markup=False)
        if error:
            self.add_class("-error")


class ThinkingBlock(Collapsible):
    """思考过程折叠块：流式期间展开，正文开始后自动折叠。"""

    DEFAULT_CSS = """
    ThinkingBlock {
        margin: 0;
    }
    ThinkingBlock Static {
        color: $text-muted;
    }
    """

    def __init__(self) -> None:
        self._buf = ""
        self._body = Static("", markup=False)
        super().__init__(self._body, title="思考过程", collapsed=False)
        self.display = False  # 有内容才显示

    def add(self, text: str) -> None:
        self._buf += text
        self._body.update(self._buf)
        if not self.display:
            self.display = True


class ToolCallCard(Collapsible):
    """一次工具调用的卡片：标题为工具名与状态，内容为参数与结果。"""

    DEFAULT_CSS = """
    ToolCallCard {
        margin: 1 0;
        background: $surface;
        border: round $panel;
    }
    ToolCallCard.-ok {
        border: round $success;
    }
    ToolCallCard.-error {
        border: round $error;
    }
    """

    def __init__(
        self,
        call_id: str,
        name: str,
        arguments: dict[str, Any],
        *,
        label: str | None = None,
    ) -> None:
        # 注意：DOMNode.__init__ 会写 self._name，因此用 _tool_name 避免被覆盖
        self._call_id = call_id
        self._tool_name = name
        self._label = label or name
        self._arguments = arguments
        self._result_text: str | None = None
        self._body = Static("", markup=False)
        super().__init__(self._body, title=f"… {self._label}", collapsed=False)
        self._refresh_body()

    def _refresh_body(self) -> None:
        try:
            args_text = json.dumps(self._arguments, ensure_ascii=False)
        except TypeError:
            args_text = repr(self._arguments)
        lines = [f"参数：{args_text}"]
        if self._result_text is not None:
            lines.append("")
            lines.append("结果：")
            lines.append(self._result_text)
        self._body.update("\n".join(lines))

    def set_result(self, ok: bool, output: str) -> None:
        """记录执行结果并折叠。"""
        if len(output) > 2000:
            self._result_text = output[:2000] + "\n…（已截断）"
        else:
            self._result_text = output
        self.title = f"{'✓' if ok else '✗'} {self._label}"
        self.add_class("-ok" if ok else "-error")
        self._refresh_body()
        self.collapsed = True


class AssistantMessage(Widget):
    """一条助手回复：可折叠的思考块 + Markdown 正文。"""

    DEFAULT_CSS = """
    AssistantMessage {
        height: auto;
        margin: 0 0 1 0;
        width: 1fr;
    }
    """

    def __init__(self) -> None:
        super().__init__()
        self._thinking = ThinkingBlock()
        self._markdown = Markdown("")
        self._content = ""
        self._answer_started = False

    def compose(self) -> ComposeResult:
        yield self._thinking
        yield self._markdown

    @property
    def text(self) -> str:
        """累计的正文（供测试断言）。"""
        return self._content

    def add_thinking(self, text: str) -> None:
        self._thinking.add(text)

    def start_answer(self) -> None:
        """正文开始：折叠思考块。"""
        if not self._answer_started:
            self._answer_started = True
            self._thinking.collapsed = True

    async def add_text(self, text: str) -> None:
        self.start_answer()
        self._content += text
        await self._markdown.append(text)
