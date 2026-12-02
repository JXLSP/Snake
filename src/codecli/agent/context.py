"""上下文管理：token 估算、历史裁剪 + 摘要、项目结构树。

背景（M5 探测结论）：本地 Ollama 服务端实际生效窗口固定为 4096，
``num_ctx`` / ``options`` 均被忽略，超长请求会被**静默截断**
（prompt_tokens 封顶在 ~4079）。因此必须在客户端自己控制请求预算：

- 估算采用启发式：中文约 1 字 1 token，ASCII 约 4 字符 1 token；
  仅用于**请求前**的裁剪决策，真实用量以流末尾的 usage 为准。
- 历史按“轮”裁剪（一轮 = 一条 user 消息及其后续的 assistant/tool 消息），
  只保留最新若干轮；被裁掉的旧轮压缩为摘要并入 system 提示词。
- **永不修改 history 本身**（历史是持久化的唯一事实源，裁剪只发生在
  构造请求时），单条工具输出超长时也只在请求副本里截断。
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from codecli.providers.base import Message
from codecli.tools.fs import NOISE_DIRS

MAX_TOOL_RESULT_CHARS = 6000
"""单条工具输出在**请求**中最多保留的字符数（历史原文不动）。"""

RESERVE_TOKENS = 512
"""窗口中为模型回复预留的 token 数（估算口径下留出安全余量）。"""

PER_MESSAGE_OVERHEAD = 8
"""每条消息的角色/结构开销（粗略常数）。"""

MAX_DIGEST_CHARS = 1200
"""历史摘要的最大字符数。"""


@dataclass
class ContextStats:
    """一次请求的上下文统计（同时作为 AgentLoop 的事件）。"""

    estimated_tokens: int
    """本次请求的估算 token 总量（含 system 与摘要）。"""

    budget_tokens: int
    """历史可用的 token 预算（窗口 − 预留 − system）。"""

    kept_turns: int
    """保留的历史轮数。"""

    dropped_turns: int
    """被裁剪并合并为摘要的历史轮数（0 表示无需裁剪）。"""


# ---------------------------------------------------------------- token 估算

def _is_cjk(ch: str) -> bool:
    code = ord(ch)
    return (
        0x4E00 <= code <= 0x9FFF  # CJK 统一表意文字
        or 0x3400 <= code <= 0x4DBF  # 扩展 A
        or 0x3000 <= code <= 0x303F  # CJK 标点
        or 0xFF00 <= code <= 0xFFEF  # 全角形式
    )


def estimate_tokens(text: str) -> int:
    """启发式估算文本 token 数：中文 1 字 1 token，其余 4 字符 1 token。"""
    if not text:
        return 0
    cjk = 0
    for ch in text:
        if _is_cjk(ch):
            cjk += 1
    return cjk + (len(text) - cjk + 3) // 4


def estimate_message_tokens(message: Message) -> int:
    """估算单条消息的 token 数（含结构开销与 tool_calls 参数）。"""
    total = PER_MESSAGE_OVERHEAD
    if message.content:
        total += estimate_tokens(message.content)
    for call in message.tool_calls or []:
        total += PER_MESSAGE_OVERHEAD
        total += estimate_tokens(call.arguments or "")
        total += estimate_tokens(call.name or "")
    if message.tool_call_id:
        total += 4
    return total


# ------------------------------------------------------------------ 裁剪

def _split_turns(history: list[Message]) -> list[list[Message]]:
    """把历史切成“轮”：user 消息开启新一轮，assistant/tool 消息归入当前轮。

    工具消息始终与其触发的 assistant(tool_calls) 消息同轮，
    因此按轮裁剪不会产生孤儿 tool 消息。
    """
    turns: list[list[Message]] = []
    for message in history:
        if message.role == "user" or not turns:
            turns.append([message])
        else:
            turns[-1].append(message)
    return turns


def _cap_tool_output(message: Message) -> Message:
    """超长工具输出在请求副本中截断（保留头尾），历史原文不动。"""
    content = message.content or ""
    if message.role != "tool" or len(content) <= MAX_TOOL_RESULT_CHARS:
        return message
    half = MAX_TOOL_RESULT_CHARS // 2
    return Message(
        "tool",
        f"{content[:half]}\n…(输出超过 {MAX_TOOL_RESULT_CHARS} 字符，仅保留头尾)…\n{content[-half:]}",
        tool_call_id=message.tool_call_id,
    )


def _clip(text: str, limit: int) -> str:
    text = (text or "").strip().replace("\n", " ")
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _summarize_turns(turns: list[list[Message]], cap_chars: int) -> str:
    """把被裁剪的旧轮压成一段摘要文本（限定总长度）。"""
    lines: list[str] = []
    for index, turn in enumerate(turns, start=1):
        parts: list[str] = []
        for message in turn:
            if message.role == "user":
                parts.append(f"用户：{_clip(message.content or '', 100)}")
            elif message.role == "assistant" and message.tool_calls:
                names = "、".join(call.name or "?" for call in message.tool_calls)
                parts.append(f"助手调用工具：{names}")
            elif message.role == "assistant":
                parts.append(f"助手：{_clip(message.content or '', 150)}")
            # tool 结果不进摘要（占大头，且通常已过时）
        if parts:
            lines.append(f"第 {index} 轮：" + " ".join(parts))
    text = "\n".join(lines)
    if len(text) > cap_chars:
        text = text[:cap_chars].rstrip() + "…（摘要已截断）"
    return text


def build_request(
    system_text: str,
    history: list[Message],
    *,
    context_window: int,
) -> tuple[list[Message], ContextStats]:
    """构造发往模型的请求消息列表（system + 裁剪后的历史）。

    预算 = context_window − 回复预留 − system 估算；
    从最新一轮往前保留，直到预算用尽；放不下的旧轮合并为摘要
    追加在 system 提示词末尾。至少保留最新一轮（当前问题不能丢）。

    不会修改传入的 history（及其中的 Message 对象）。
    """
    system_est = estimate_tokens(system_text)
    budget = max(0, context_window - RESERVE_TOKENS - system_est)

    capped = [_cap_tool_output(m) for m in history]
    turns = _split_turns(capped)

    kept: list[list[Message]] = []
    used = 0
    for turn in reversed(turns):
        turn_tokens = sum(estimate_message_tokens(m) for m in turn)
        if kept and used + turn_tokens > budget:
            break  # 更早的轮次一律不再保留
        kept.insert(0, turn)
        used += turn_tokens
    kept_turns = len(kept)
    dropped_turns = len(turns) - kept_turns

    final_system = system_text
    if dropped_turns:
        digest_cap = MAX_DIGEST_CHARS if budget >= MAX_DIGEST_CHARS else max(120, budget)
        digest = _summarize_turns(turns[:dropped_turns], digest_cap)
        final_system = (
            f"{system_text}\n\n# 早期对话摘要（旧轮已自动合并，细节有丢失，仅保留关键事实）\n{digest}"
        )

    estimated = system_est + (estimate_tokens(digest) if dropped_turns else 0) + used
    stats = ContextStats(
        estimated_tokens=estimated,
        budget_tokens=budget,
        kept_turns=kept_turns,
        dropped_turns=dropped_turns,
    )
    request = [Message("system", final_system), *(m for turn in kept for m in turn)]
    return request, stats


# ---------------------------------------------------------------- 项目树

def _count_files(directory: Path) -> int:
    """目录内的文件总数（递归，跳过噪声目录）；用于标注目录规模。"""
    total = 0
    stack = [directory]
    while stack:
        current = stack.pop()
        try:
            children = list(current.iterdir())
        except OSError:
            continue
        for child in children:
            if child.name in NOISE_DIRS:
                continue
            if child.is_dir():
                stack.append(child)
            else:
                total += 1
    return total


def _visible_children(directory: Path) -> list[Path]:
    """目录下可见子项（跳过噪声目录），目录在前、名称排序。"""
    try:
        children = list(directory.iterdir())
    except OSError:
        return []
    visible = [
        c for c in children if c.name not in NOISE_DIRS and not c.name.startswith(".")
    ]
    return sorted(visible, key=lambda p: (p.is_file(), p.name.lower()))


def build_project_tree(root: Path, *, max_lines: int = 120) -> str:
    """生成项目结构树（深度 2，跳过依赖/构建等噪声目录）。

    目录带递归文件数，形如::

        codecli/
          docs/ (2 files)
          src/
            codecli/ (23 files)
          tests/ (9 files)
          pyproject.toml
          README.md
    """
    root = Path(root)
    lines: list[str] = [f"{root.name or '.'}/"]

    def emit_dir(directory: Path, indent: str, expand: bool) -> None:
        if len(lines) >= max_lines:
            return
        count = _count_files(directory)
        lines.append(f"{indent}{directory.name}/ ({count} files)")
        if not expand:
            return
        children = _visible_children(directory)
        room = max(0, max_lines - len(lines))
        if len(children) > room:
            room = max(0, room - 1)  # 预留一行给省略标记
        shown = children[:room]
        for child in shown:
            if len(lines) >= max_lines:
                break
            if child.is_dir():
                emit_dir(child, f"{indent}  ", expand=False)
            else:
                lines.append(f"{indent}  {child.name}")
        omitted = len(children) - len(shown)
        if omitted > 0:
            lines.append(f"{indent}  … 另有 {omitted} 项未显示")

    top = _visible_children(root)
    room = max(0, max_lines - len(lines))
    if len(top) > room:
        room = max(0, room - 1)  # 预留一行给省略标记
    shown_top = top[:room]
    for child in shown_top:
        if len(lines) >= max_lines:
            break
        if child.is_dir():
            emit_dir(child, "  ", expand=True)
        else:
            lines.append(f"  {child.name}")
    omitted = len(top) - len(shown_top)
    if omitted > 0:
        lines.append(f"  … 另有 {omitted} 项未显示")
    return "\n".join(lines)
