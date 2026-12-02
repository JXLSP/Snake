"""主聊天屏：消息流 + 输入框 + 状态栏 + 斜杠命令 + 工具调用 + 会话持久化。"""
from __future__ import annotations

import asyncio
from datetime import datetime
from pathlib import Path

from textual import work
from textual.app import ComposeResult, InvalidThemeError
from textual.binding import Binding
from textual.screen import Screen
from textual.widgets import Footer, Header, Input

from codecli.agent.context import ContextStats, build_project_tree
from codecli.agent.loop import (
    AgentLoop,
    ReasoningDelta,
    TextDelta,
    ToolCallEvent,
    ToolResultEvent,
)
from codecli.config import Config, home_dir
from codecli.providers.base import BaseProvider, Message, ProviderError
from codecli.providers.ollama import OllamaProvider
from codecli.storage import SessionStore
from codecli.tools import Sandbox, ToolRegistry, default_tools, is_whitelisted
from codecli.ui.modals import ApprovalModal, ModelPickerModal
from codecli.ui.widgets import (
    AssistantMessage,
    ChatLog,
    StatusBar,
    SystemNotice,
    ToolCallCard,
    UserMessage,
)

HISTORY_MAX = 500
"""输入历史最多保存的条数。"""

RECONNECT_SECONDS = 5.0
"""Ollama 连不上时的后台重连间隔（测试可 monkeypatch 缩短）。"""


def _history_path() -> Path:
    return home_dir() / "history"


def _load_history() -> list[str]:
    """读输入历史（跨会话持久化，一行一条）。"""
    try:
        text = _history_path().read_text(encoding="utf-8")
    except OSError:
        return []
    lines = [line for line in text.splitlines() if line.strip()]
    return lines[-HISTORY_MAX:]


def _save_history(entries: list[str]) -> None:
    try:
        path = _history_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("\n".join(entries[-HISTORY_MAX:]) + "\n", encoding="utf-8")
    except OSError:
        pass  # 历史写不进去不影响使用


HELP_TEXT = """\
可用命令：
  /help            显示本帮助
  /model [名称]    查看或切换模型（如 /model llama3.2:1b）
  /models          交互式模型选择弹窗（↑/↓ 选择，Enter 确认，输入即过滤）
  /theme [名称]    查看或切换主题（如 /theme monokai）
  /resume [编号]   查看历史会话列表，或恢复指定会话（重启后可续聊）
  /retry           回滚并重发最后一轮（失败、中断或已完成均可）
  /clear           清空当前对话，开始新会话（旧会话保留可 /resume）
  /quit            退出 codecli

快捷键：
  Enter            发送消息
  ↑ / ↓            翻阅输入历史（跨会话保留）
  PgUp / PgDn      滚动消息流
  Esc / Ctrl+C     中断生成（空闲时 Ctrl+C 退出）

工具：
  模型可调用 read_file / list_dir / glob / grep / write_file / run_command。
  写操作与命令执行都会弹窗确认：y 允许，n 或 Esc 拒绝；
  命令可选择 a（本会话总是允许该命令前缀，之后直接执行）。
  命令白名单还可用环境变量 CODECLI_CMD_WHITELIST 预置（逗号分隔前缀）。

数据：
  会话与配置存放在 CODECLI_HOME（默认 ~/.codecli）：
  config.toml 配置文件、sessions.db 会话数据库、history 输入历史。

上下文：
  状态栏显示 token 用量（真实值，形如 42/4.0k tok）。
  历史接近窗口上限时，早期轮次自动合并为摘要（完整历史仍保存在会话中）。
  窗口大小可用 [ollama] context_window 配置（默认 4096）。

其他：
  Ollama 未启动时会在后台每 5 秒自动重连，连上即恢复可用；
  生成中向上滚动可回看历史输出，界面不会强制拉回底部。
"""


class ChatScreen(Screen):
    """codecli 主界面。"""

    BINDINGS = [
        Binding("ctrl+c", "interrupt_or_quit", "中断/退出", priority=True),
        Binding("escape", "interrupt", "中断", show=False, priority=True),
        Binding("up", "history_prev", "上一条输入", show=False),
        Binding("down", "history_next", "下一条输入", show=False),
        Binding("pageup", "scroll_page_up", "上翻", show=False),
        Binding("pagedown", "scroll_page_down", "下翻", show=False),
    ]

    def __init__(
        self,
        config: Config,
        provider: BaseProvider | None = None,
        workspace: Path | None = None,
    ) -> None:
        super().__init__()
        self.config = config
        self.provider = provider or OllamaProvider(config.ollama_host)
        self.model: str | None = None

        # 工具沙箱与注册表（工作区 = 启动目录，M4 起可配置）
        self._workspace = (workspace or Path.cwd()).resolve()
        self._sandbox = Sandbox(self._workspace)
        self._registry = ToolRegistry()
        for tool in default_tools():
            self._registry.register(tool)

        # 命令前缀白名单：配置初始 + 会话内“总是允许”追加
        self._cmd_whitelist: list[str] = list(config.command_whitelist)

        # 会话持久化：懒创建（第一条用户消息落库时建会话）
        self._store = SessionStore(config.db_path)
        self._session_id: int | None = None
        self._resume_map: dict[str, int] = {}

        self._agent = AgentLoop(
            self.provider,
            model=config.model or "",
            registry=self._registry,
            sandbox=self._sandbox,
            approver=self._approve,
            on_message=self._persist_message,
            context_window=config.context_window,
        )
        self._worker = None  # 当前生成中的 worker
        self._boot_worker = None  # 启动健康检查 worker
        self._reconnect_worker = None  # 掉线后的后台重连 worker
        self._tool_cards: dict[str, ToolCallCard] = {}
        self._last_dropped: int = 0
        """已提示过的“被裁剪轮数”（只在增长时提示，避免刷屏）。"""

        # 输入历史（↑/↓ 召回，跨会话持久化）
        self._history: list[str] = _load_history()
        self._history_index: int | None = None
        """当前浏览的历史下标；None 表示正在编辑新输入。"""
        self._draft: str = ""

        # /retry：最后一轮的回滚点
        self._last_user_text: str | None = None
        self._turn_start: int = 0
        """该轮开始前的历史长度（内存与数据库一致，可安全截断）。"""
        self._turn_widget_count: int = 0
        """该轮开始前消息流的控件数（回滚时同步清理界面）。"""

    # ------------------------------------------------------------------ 布局

    def compose(self) -> ComposeResult:
        # show_clock=False：头部时钟每秒刷新，会让 SVG 快照不可测（也不必要）
        yield Header(show_clock=False)
        yield ChatLog(id="chat")
        yield Input(placeholder="输入消息，回车发送（/help 查看命令）…", id="input")
        yield StatusBar(id="status")
        yield Footer()

    async def on_mount(self) -> None:
        self.status.set_state(model=None, busy=False, detail="正在连接 Ollama…")
        self._apply_config_theme()
        self._boot_worker = self._boot()
        self.input_box.focus()

    async def on_unmount(self) -> None:
        if self._reconnect_worker is not None and self._reconnect_worker.is_running:
            self._reconnect_worker.cancel()
        await self.provider.aclose()
        self._store.close()

    def _apply_config_theme(self) -> None:
        """应用 config.theme（非法主题名给出提示并保持默认）。"""
        if not self.config.theme:
            return
        try:
            self.app.theme = self.config.theme
        except InvalidThemeError:
            self.call_after_refresh(
                self._notice,
                f"配置的主题 {self.config.theme} 不存在，保持默认。"
                "可用 /theme 查看列表。",
                error=True,
            )

    @property
    def chat_log(self) -> ChatLog:
        return self.query_one("#chat", ChatLog)

    @property
    def input_box(self) -> Input:
        return self.query_one("#input", Input)

    @property
    def status(self) -> StatusBar:
        return self.query_one("#status", StatusBar)

    @property
    def agent(self) -> AgentLoop:
        return self._agent

    # ------------------------------------------------------------------ 启动

    @work(group="boot", exit_on_error=False)
    async def _boot(self) -> None:
        await self._boot_impl()

    async def _boot_impl(self) -> None:
        """连接 Ollama 并解析模型（可重试）；顺带注入项目结构树。"""
        if self._agent.project_tree is None:
            self._agent.project_tree = await asyncio.to_thread(
                build_project_tree, self._workspace
            )
        try:
            models = await self.provider.list_models()
        except ProviderError as exc:
            await self._notice(str(exc), error=True)
            self._start_reconnect()
            return
        if not models:
            await self._notice("本地没有已安装的模型，请先 `ollama pull <模型>`。", error=True)
            self._start_reconnect()
            return
        model = self.config.model if self.config.model in models else models[0]
        if self.config.model is not None and model != self.config.model:
            await self._notice(
                f"配置的模型 {self.config.model} 不存在，已改用 {model}。", error=True
            )
        self._set_model(model)

    def _start_reconnect(self) -> None:
        """连不上时进入后台重连（状态栏提示，恢复后自动就绪）。"""
        self.status.set_state(
            model=None, busy=False, detail=f"等待 Ollama（每 {RECONNECT_SECONDS:.0f}s 重试）"
        )
        worker = self._reconnect_worker
        if worker is not None and worker.is_running:
            return  # 已在重连循环中
        self._reconnect_worker = self._reconnect()

    @work(group="reconnect", exit_on_error=False)
    async def _reconnect(self) -> None:
        """后台重连循环：直到 Ollama 可用并设置模型。"""
        while self.model is None:
            await asyncio.sleep(RECONNECT_SECONDS)
            if not self.is_mounted:
                return
            try:
                models = await self.provider.list_models()
            except ProviderError:
                continue  # 状态栏文案保持“等待 Ollama”
            if not models:
                self.status.set_state(detail="Ollama 已连上，但没有模型（拉取后自动恢复）")
                continue
            model = self.config.model if self.config.model in models else models[0]
            self._set_model(model)
            await self._notice(f"Ollama 已恢复连接，使用模型 {model}。")

    def _set_model(self, model: str) -> None:
        self.model = model
        self._agent.model = model
        if self._session_id is not None:
            self._store.set_model(self._session_id, model)
        self.status.set_state(model=model, busy=False, detail="就绪")

    # ------------------------------------------------------------------ 输入

    async def on_input_submitted(self, event: Input.Submitted) -> None:
        text = event.value.strip()
        if not text:
            return
        event.input.value = ""
        self._push_history(text)
        self._history_index = None
        self._draft = ""
        if text.startswith("/"):
            await self._handle_command(text)
            return
        self._worker = self._run_turn(text)

    def _push_history(self, text: str) -> None:
        """写入输入历史：相邻去重，持久化到 history 文件。"""
        if self._history and self._history[-1] == text:
            return
        self._history.append(text)
        self._history = self._history[-HISTORY_MAX:]
        _save_history(self._history)

    # ------------------------------------------------------------------ 生成

    @work(exclusive=True, group="agent", exit_on_error=False)
    async def _run_turn(self, user_text: str) -> None:
        if self.model is None:
            await self._boot_impl()
        if self.model is None:
            return  # 失败提示已在 _boot_impl 中给出

        # 记录 /retry 回滚点（历史长度与消息流控件数）
        self._last_user_text = user_text
        self._turn_start = len(self._agent.messages)
        self._turn_widget_count = len(self.chat_log.children)

        await self.chat_log.append_message(UserMessage(user_text))
        assistant = AssistantMessage()
        await self.chat_log.append_message(assistant)
        self._tool_cards = {}
        self.input_box.disabled = True
        self.status.set_state(model=self.model, busy=True, detail="生成中…（Esc 中断）")

        try:
            async for event in self._agent.send(user_text):
                if isinstance(event, ReasoningDelta):
                    assistant.add_thinking(event.text)
                elif isinstance(event, TextDelta):
                    await assistant.add_text(event.text)
                elif isinstance(event, ContextStats):
                    self.status.set_state(
                        tokens=event.estimated_tokens,
                        context=self._agent.context_window,
                    )
                    if event.dropped_turns > self._last_dropped:
                        self._last_dropped = event.dropped_turns
                        await self._notice(
                            f"上下文接近窗口上限：已把最早 {event.dropped_turns} 轮"
                            "合并为摘要（完整历史仍保存在会话中）。"
                        )
                elif isinstance(event, ToolCallEvent):
                    self.status.set_state(
                        model=self.model, busy=True, detail=f"执行 {event.name}…"
                    )
                    label = event.name
                    command = (
                        event.arguments.get("command")
                        if isinstance(event.arguments, dict)
                        else None
                    )
                    if isinstance(command, str) and command.strip():
                        label = f"{event.name}: {command.strip()[:60]}"
                    card = ToolCallCard(
                        event.call_id, event.name, event.arguments, label=label
                    )
                    self._tool_cards[event.call_id] = card
                    await self.chat_log.append_message(card)
                elif isinstance(event, ToolResultEvent):
                    card = self._tool_cards.get(event.call_id)
                    if card is not None:
                        card.set_result(event.ok, event.output)
                self.chat_log.follow_if_at_bottom()
        except ProviderError as exc:
            await self._notice(str(exc), error=True)
        except asyncio.CancelledError:
            # 取消路径中不再 await，避免与任务取消竞争
            self.chat_log.mount(SystemNotice("已中断，已生成的部分已保留。"))
            raise
        except Exception as exc:  # 兜底，未预期错误不崩应用
            await self._notice(f"未预期的错误：{exc.__class__.__name__}: {exc}", error=True)
        finally:
            self.input_box.disabled = False
            self.input_box.focus()
            # 有真实 usage 时用真实 token 数刷新状态栏（估算值只是过渡）
            if self._agent.usage is not None:
                self.status.set_state(tokens=self._agent.usage.prompt_tokens)
            self.status.set_state(model=self.model, busy=False, detail="就绪")

    # ------------------------------------------------------------------ 审批

    async def _approve(self, tool_name: str, arguments: dict) -> bool:
        """AgentLoop 的审批回调：白名单直接放行，否则弹窗询问。"""
        command = arguments.get("command") if isinstance(arguments, dict) else None
        if tool_name == "run_command" and isinstance(command, str):
            if is_whitelisted(command, self._cmd_whitelist):
                return True
        modal = ApprovalModal(
            tool_name, arguments, allow_always=(tool_name == "run_command")
        )
        answer = await self.app.push_screen_wait(modal)
        if answer == "always" and isinstance(command, str) and command.strip():
            self._cmd_whitelist.append(command.strip())
            return True
        return answer == "allow"

    # ------------------------------------------------------------------ 停止执行

    async def _handle_command(self, text: str) -> None:
        parts = text.split()
        cmd = parts[0].lower()
        args = parts[1:]
        if cmd == "/help":
            await self._notice(HELP_TEXT)
        elif cmd == "/model":
            if args:
                await self._switch_model(args[0])
            else:
                await self._show_models()
        elif cmd == "/models":
            await self._pick_model()
        elif cmd == "/resume":
            if args:
                await self._resume_session(args[0])
            else:
                await self._show_sessions()
        elif cmd == "/theme":
            if args:
                await self._switch_theme(args[0])
            else:
                await self._show_themes()
        elif cmd == "/retry":
            await self._retry_turn()
        elif cmd == "/clear":
            self._agent.messages.clear()
            self._session_id = None  # 下一条消息开启新会话，旧会话保留
            self._last_dropped = 0
            self._last_user_text = None  # 回滚点失效
            await self.chat_log.remove_children()
            await self._notice(
                "已清空当前对话，下一条消息将开始新会话（/resume 可恢复历史会话）。"
            )
        elif cmd == "/quit":
            self.app.exit()
        else:
            await self._notice(f"未知命令 {cmd}，输入 /help 查看可用命令。", error=True)

    async def _show_models(self) -> None:
        try:
            models = await self.provider.list_models()
        except ProviderError as exc:
            await self._notice(str(exc), error=True)
            return
        if not models:
            await self._notice("本地没有已安装模型，请先 `ollama pull <模型>`。", error=True)
            return
        lines = ["可用模型（/model <名称> 切换）："]
        lines += [f"  ● {m}" if m == self.model else f"    {m}" for m in models]
        await self._notice("\n".join(lines))

    async def _switch_model(self, name: str) -> None:
        try:
            models = await self.provider.list_models()
        except ProviderError as exc:
            await self._notice(str(exc), error=True)
            return
        match = name if name in models else next(
            (m for m in models if m.startswith(name)), None
        )
        if match is None:
            await self._notice(
                f"未找到模型 {name}。可用：{'、'.join(models)}", error=True
            )
            return
        self._set_model(match)
        await self._notice(f"已切换模型 → {match}")

    async def _pick_model(self) -> None:
        """交互式选择模型（/models）：弹窗过滤挑选，Esc 取消。"""
        try:
            models = await self.provider.list_models()
        except ProviderError as exc:
            await self._notice(str(exc), error=True)
            return
        if not models:
            await self._notice(
                "本地没有已安装模型，请先 `ollama pull <模型>`。", error=True
            )
            return
        # push_screen_wait 只能在 worker 里用；这里走 dismiss 回调（事件处理器中可直接 push）
        await self.app.push_screen(
            ModelPickerModal(models, current=self.model),
            callback=self._on_model_picked,
        )

    def _on_model_picked(self, choice: str | None) -> None:
        """选模弹窗关闭回调：Esc 取消（None）或重选当前模型时不动。"""
        if choice is None or choice == self.model:
            return
        self._set_model(choice)
        self.call_after_refresh(self._notice, f"已切换模型 → {choice}")

    # ------------------------------------------------------------------ 主题

    async def _show_themes(self) -> None:
        """列出可用主题（标记当前项）。"""
        current = self.app.theme
        names = sorted(self.app.available_themes)
        lines = ["可用主题（/theme <名称> 切换，重启后恢复默认或写进 config.toml [ui]）："]
        lines += [f"  ● {n}" if n == current else f"    {n}" for n in names]
        await self._notice("\n".join(lines))

    async def _switch_theme(self, name: str) -> None:
        try:
            self.app.theme = name
        except InvalidThemeError:
            await self._notice(
                f"未知主题 {name}，用 /theme 查看可用列表。", error=True
            )
            return
        await self._notice(f"已切换主题 → {name}")

    # ------------------------------------------------------------------ 重试

    async def _retry_turn(self) -> None:
        """回滚最后一轮（内存 + 数据库 + 界面）并重发。

        失败、中断、乃至已完成的轮次都可以重试（后者相当于“重新生成”。
        """
        worker = self._worker
        if worker is not None and worker.is_running:
            await self._notice("生成进行中，不能回滚；先 Esc 中断再 /retry。", error=True)
            return
        if self._last_user_text is None:
            await self._notice("还没有可重试的轮次。", error=True)
            return

        # 内存历史回滚
        removed = self._agent.messages[self._turn_start:]
        if removed:
            del self._agent.messages[self._turn_start:]
            # 数据库同步截断（内存长度与库内条数始终一致）
            if self._session_id is not None:
                self._store.truncate_messages(self._session_id, keep=self._turn_start)
            # 界面回滚：删掉该轮挂上去的控件
            children = list(self.chat_log.children)
            for child in children[self._turn_widget_count :]:
                await child.remove()
            # 裁剪提示计数随历史缩短回落
            self._last_dropped = min(self._last_dropped, max(0, self._turn_start))

        await self._notice(f"已回滚 {len(removed)} 条消息，重发上一轮。")
        self._worker = self._run_turn(self._last_user_text)

    # ------------------------------------------------------------------ 会话

    def _persist_message(self, message: Message) -> None:
        """AgentLoop 历史回调：懒创建会话并逐条落库。"""
        if self._session_id is None:
            if message.role != "user":
                return  # 会话由第一条用户消息开启
            title = (message.content or "").strip().replace("\n", " ")[:40] or "新会话"
            info = self._store.create(title=title, model=self.model)
            self._session_id = info.id
        self._store.append(self._session_id, message)

    async def _show_sessions(self) -> None:
        """列出可恢复的历史会话。"""
        sessions = self._store.list_sessions()
        self._resume_map = {}
        if not sessions:
            await self._notice("还没有可恢复的会话。")
            return
        lines = ["最近会话（/resume <编号> 恢复）："]
        for index, info in enumerate(sessions, start=1):
            self._resume_map[str(index)] = info.id
            updated = datetime.fromisoformat(info.updated_at)
            lines.append(
                f"  {index}. {info.title} · {info.message_count} 条消息"
                + (f" · {info.model}" if info.model else "")
                + f" · {updated.astimezone().strftime('%m-%d %H:%M')}"
            )
        await self._notice("\n".join(lines))

    async def _resume_session(self, ref: str) -> None:
        """恢复指定会话：历史载入 AgentLoop 并渲染回界面。"""
        session_id = self._resolve_session_ref(ref)
        if session_id is None:
            await self._notice(
                f"未找到会话 {ref}，先执行 /resume 查看列表。", error=True
            )
            return
        messages = self._store.load_messages(session_id)
        if not messages:
            await self._notice("该会话没有消息。", error=True)
            return
        info = self._store.get(session_id)
        self._session_id = session_id
        self._agent.messages = list(messages)
        self._last_dropped = 0
        self._last_user_text = None  # 换了历史，回滚点失效
        # 沿用会话记录的模型（若本地仍可用）
        if info is not None and info.model and info.model != self.model:
            await self._switch_model(info.model)
        await self.chat_log.remove_children()
        await self._render_history(messages)
        await self._notice(f"已恢复会话 #{session_id}（{len(messages)} 条消息）。")

    def _resolve_session_ref(self, ref: str) -> int | None:
        """把 /resume 参数解析为会话 id：优先 /resume 列表编号，其次原始 id。"""
        ref = ref.lstrip("#").strip()
        if not ref:
            return None
        if ref in self._resume_map:
            return self._resume_map[ref]
        if ref.isdigit():
            info = self._store.get(int(ref))
            if info is not None:
                return info.id
        return None

    async def _render_history(self, messages: list[Message]) -> None:
        """把恢复的历史消息渲染回界面（工具消息并入对应卡片）。"""
        tool_results: dict[str, Message] = {
            m.tool_call_id: m
            for m in messages
            if m.role == "tool" and m.tool_call_id
        }
        for message in messages:
            if message.role == "user":
                await self.chat_log.append_message(UserMessage(message.content or ""))
            elif message.role == "assistant" and message.tool_calls:
                for call in message.tool_calls:
                    card = ToolCallCard(
                        call.id, call.name,
                        AgentLoop._display_arguments(call.arguments),
                    )
                    await self.chat_log.append_message(card)
                    result = tool_results.get(call.id)
                    if result is not None:
                        ok = not (result.content or "").startswith("错误：")
                        card.set_result(ok, result.content or "")
            elif message.role == "assistant":
                assistant = AssistantMessage()
                await self.chat_log.append_message(assistant)
                await assistant.add_text(message.content or "")
            # role == "tool" 的消息已并入上方工具卡片

    # ------------------------------------------------------------------ 动作

    def action_interrupt(self) -> None:
        worker = self._worker
        if worker is not None and worker.is_running:
            worker.cancel()

    def action_interrupt_or_quit(self) -> None:
        worker = self._worker
        if worker is not None and worker.is_running:
            worker.cancel()
        else:
            self.app.exit()

    def action_history_prev(self) -> None:
        """↑：浏览上一条历史输入（先保存正在编辑的草稿）。"""
        if not self._history:
            return
        if self._history_index is None:
            self._draft = self.input_box.value
            self._history_index = len(self._history)
        if self._history_index > 0:
            self._history_index -= 1
            self.input_box.value = self._history[self._history_index]
            self.input_box.cursor_position = len(self.input_box.value)

    def action_history_next(self) -> None:
        """↓：浏览下一条历史输入，越过末尾则恢复草稿。"""
        if self._history_index is None:
            return
        if self._history_index < len(self._history) - 1:
            self._history_index += 1
            self.input_box.value = self._history[self._history_index]
        else:
            self._history_index = None
            self.input_box.value = self._draft
        self.input_box.cursor_position = len(self.input_box.value)

    def action_scroll_page_up(self) -> None:
        self.chat_log.scroll_page_up(animate=False)

    def action_scroll_page_down(self) -> None:
        self.chat_log.scroll_page_down(animate=False)

    # ------------------------------------------------------------------ 工具

    async def _notice(self, text: str, *, error: bool = False) -> None:
        await self.chat_log.append_message(SystemNotice(text, error=error))
