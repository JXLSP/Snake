"""上下文管理单元测试：token 估算、裁剪 + 摘要、项目树、usage 捕获。"""
from __future__ import annotations

from pathlib import Path

from codecli.agent.context import (
    MAX_TOOL_RESULT_CHARS,
    PER_MESSAGE_OVERHEAD,
    build_project_tree,
    build_request,
    estimate_message_tokens,
    estimate_tokens,
    _split_turns,
)
from codecli.agent.loop import AgentLoop
from codecli.providers.base import Message, ToolCall, UsageInfo

from fakes import FAKE_USAGE, FakeProvider


# ---------------------------------------------------------------- token 估算

def test_estimate_tokens_cjk_and_ascii() -> None:
    assert estimate_tokens("") == 0
    assert estimate_tokens("你好") == 2  # 中文 1 字 1 token
    assert estimate_tokens("abcd") == 1  # ASCII 4 字符 1 token
    assert estimate_tokens("你好abcd") == 3  # 混合
    assert estimate_tokens("abc") == 1  # 向上取整


def test_estimate_message_tokens() -> None:
    plain = Message("user", "你好")
    assert estimate_message_tokens(plain) == PER_MESSAGE_OVERHEAD + 2

    args = '{"path": "a.txt"}'
    with_calls = Message(
        "assistant",
        None,
        tool_calls=[ToolCall(id="c1", name="read_file", arguments=args)],
    )
    expected = (
        PER_MESSAGE_OVERHEAD
        + PER_MESSAGE_OVERHEAD
        + estimate_tokens(args)
        + estimate_tokens("read_file")
    )
    assert estimate_message_tokens(with_calls) == expected

    tool_msg = Message("tool", "结果", tool_call_id="c1")
    assert estimate_message_tokens(tool_msg) == PER_MESSAGE_OVERHEAD + 2 + 4


# ------------------------------------------------------------------ 轮切分

def test_split_turns_groups_tool_messages() -> None:
    """tool 消息必须与触发它的 assistant(tool_calls) 同轮。"""
    history = [
        Message("user", "q1"),
        Message("assistant", None, tool_calls=[ToolCall("c1", "read_file", "{}")]),
        Message("tool", "r1", tool_call_id="c1"),
        Message("assistant", "a1"),
        Message("user", "q2"),
        Message("assistant", "a2"),
    ]
    turns = _split_turns(history)
    assert len(turns) == 2
    assert [m.role for m in turns[0]] == ["user", "assistant", "tool", "assistant"]
    assert [m.role for m in turns[1]] == ["user", "assistant"]


# ------------------------------------------------------------------ 裁剪

def test_no_trimming_when_history_fits() -> None:
    history = [
        Message("user", "问题一"),
        Message("assistant", "回答一"),
        Message("user", "问题二"),
    ]
    request, stats = build_request("系统", history, context_window=4096)
    assert stats.dropped_turns == 0
    assert stats.kept_turns == 2
    assert request == [Message("system", "系统"), *history]


def test_trimming_and_digest() -> None:
    """小窗口：旧轮被裁掉并合并为摘要，请求不出现孤儿 tool 消息。"""
    filler = "填充" * 300  # ~600 token
    history = [
        Message("user", "问题一" + filler),
        Message("assistant", "回答一" + filler),
        Message("user", "问题二" + filler),
        Message("assistant", "回答二" + filler),
        Message("user", "最后的问题"),
    ]
    snapshot = [
        Message(m.role, m.content, tool_calls=m.tool_calls, tool_call_id=m.tool_call_id)
        for m in history
    ]

    request, stats = build_request("系统", history, context_window=800)

    assert stats.dropped_turns == 2
    assert stats.kept_turns == 1  # 只剩最后一轮（当前问题）
    system = request[0]
    assert system.role == "system"
    assert "摘要" in system.content
    assert "第 1 轮" in system.content  # 摘要按轮编号
    # 请求历史从 user 开始（不会以 tool/assistant 开头产生孤儿）
    assert request[1].role == "user"
    assert request[1].content == "最后的问题"
    assert request[-1] is history[-1]  # 原对象复用，未做拷贝
    # 历史本身不动
    assert history == snapshot


def test_always_keeps_newest_turn() -> None:
    """预算再小也保留最新一轮（当前问题不能丢）。"""
    big = "很" * 2000  # ~2000 token，必超预算
    history = [
        Message("user", "旧问题" + big),
        Message("assistant", "旧回答"),
        Message("user", "新问题" + big),
    ]
    request, stats = build_request("s", history, context_window=1024)
    assert stats.kept_turns == 1
    assert stats.dropped_turns == 1
    assert request[1].content == history[-1].content


def test_tool_output_capped_in_request_only() -> None:
    """超长工具输出只在请求里截断，历史原文不动。"""
    big = "x" * (MAX_TOOL_RESULT_CHARS + 4000)
    history = [
        Message("user", "run"),
        Message(
            "assistant",
            None,
            tool_calls=[ToolCall("c1", "run_command", '{"command": "dir"}')],
        ),
        Message("tool", big, tool_call_id="c1"),
        Message("assistant", "完成"),
        Message("user", "next"),
    ]
    request, _stats = build_request("s", history, context_window=4096)

    capped = next(m for m in request if m.role == "tool")
    assert len(capped.content) < MAX_TOOL_RESULT_CHARS + 100
    assert "仅保留头尾" in capped.content
    assert capped.content.startswith("x" * 100)
    assert capped.content.endswith("x" * 100)
    # 历史原文不动
    assert history[2].content == big


# ---------------------------------------------------------------- 项目树

def test_project_tree_filters_noise_and_counts(tmp_path: Path) -> None:
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "app.py").write_text("x = 1\n", encoding="utf-8")
    (tmp_path / "src" / "sub").mkdir()
    (tmp_path / "src" / "sub" / "m.py").write_text("y = 2\n", encoding="utf-8")
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_a.py").write_text("z\n", encoding="utf-8")
    (tmp_path / "README.md").write_text("hi\n", encoding="utf-8")
    (tmp_path / "node_modules").mkdir()
    (tmp_path / "node_modules" / "junk.js").write_text("junk\n", encoding="utf-8")
    (tmp_path / ".git").mkdir()
    (tmp_path / ".git" / "config").write_text("x\n", encoding="utf-8")
    (tmp_path / ".hidden").write_text("h\n", encoding="utf-8")

    tree = build_project_tree(tmp_path)
    assert tree.splitlines()[0] == f"{tmp_path.name}/"
    assert "  src/ (2 files)" in tree  # 递归计数：app.py + sub/m.py
    assert "    app.py" in tree
    assert "    sub/ (1 files)" in tree
    assert "  tests/ (1 files)" in tree
    assert "    test_a.py" in tree
    assert "  README.md" in tree
    for noise in ("node_modules", ".git", ".hidden", "junk.js"):
        assert noise not in tree


def test_project_tree_line_cap(tmp_path: Path) -> None:
    many = tmp_path / "many"
    many.mkdir()
    for i in range(50):
        (many / f"f{i:02}.txt").write_text("x\n", encoding="utf-8")

    tree = build_project_tree(tmp_path, max_lines=8)
    lines = tree.splitlines()
    assert len(lines) <= 8
    assert any("未显示" in line for line in lines)


# ---------------------------------------------------------------- usage 捕获

async def test_usage_captured_from_stream() -> None:
    loop = AgentLoop(FakeProvider(), model="fake-model")
    assert loop.usage is None
    _ = [ev async for ev in loop.send("hi")]
    assert loop.usage == UsageInfo(prompt_tokens=42, completion_tokens=7)
    assert loop.usage == FAKE_USAGE
