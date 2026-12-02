"""SessionStore 单元测试（临时 SQLite）。"""
from __future__ import annotations

import time

import pytest

from codecli.providers.base import Message, ToolCall
from codecli.storage import SessionInfo, SessionStore


@pytest.fixture
def store(tmp_path):
    s = SessionStore(tmp_path / "sessions.db")
    yield s
    s.close()


def test_create_and_get(store):
    info = store.create(title="测试会话", model="fake-model")
    assert info.id > 0
    assert store.get(info.id) == info  # SessionInfo 为 dataclass


def test_get_missing(store):
    assert store.get(9999) is None


def test_append_and_load_roundtrip(store):
    """消息（含 tool_calls / tool_call_id / None content）完整往返。"""
    info = store.create(title="t", model="m")
    messages = [
        Message("user", "读文件"),
        Message(
            "assistant",
            None,
            tool_calls=[ToolCall(id="c1", name="read_file", arguments='{"path": "a"}')],
        ),
        Message("tool", "内容", tool_call_id="c1"),
        Message("assistant", "总结"),
    ]
    for m in messages:
        store.append(info.id, m)
    assert store.load_messages(info.id) == messages


def test_load_empty_and_missing(store):
    info = store.create()
    assert store.load_messages(info.id) == []
    assert store.load_messages(12345) == []


def test_list_sessions_skips_empty(store):
    a = store.create(title="a", model="m1")
    for m in (Message("user", "1"), Message("assistant", "2")):
        store.append(a.id, m)
    store.create(title="空会话")  # 无消息，不应出现
    b = store.create(title="b", model="m2")
    store.append(b.id, Message("user", "3"))

    sessions = store.list_sessions()
    ids = {s.id for s in sessions}
    assert a.id in ids and b.id in ids
    assert all(s.message_count > 0 for s in sessions)
    # b 更新时间更晚，排在前面
    assert sessions[0].id == b.id


def test_set_model_and_title(store):
    info = store.create(title="t", model="old")
    store.set_model(info.id, "new")
    store.set_title(info.id, "新标题")
    got = store.get(info.id)
    assert got.model == "new"
    assert got.title == "新标题"


def test_delete_cascades(store):
    info = store.create(title="t")
    store.append(info.id, Message("user", "x"))
    assert store.delete(info.id) is True
    assert store.get(info.id) is None
    assert store.load_messages(info.id) == []
    assert store.delete(info.id) is False


def test_append_updates_timestamp(store):
    info = store.create(title="t")
    before = store.get(info.id).updated_at
    time.sleep(0.02)
    store.append(info.id, Message("user", "x"))
    assert store.get(info.id).updated_at > before


def test_truncate_messages(store):
    """删尾保留前 N 条（/retry 回滚）。"""
    info = store.create(title="t")
    for text in ("1", "2", "3", "4"):
        store.append(info.id, Message("user", text))

    assert store.truncate_messages(info.id, keep=2) == 2
    assert [m.content for m in store.load_messages(info.id)] == ["1", "2"]

    # 再截到 0：全删
    assert store.truncate_messages(info.id, keep=0) == 2
    assert store.load_messages(info.id) == []

    # keep >= 总数：无操作
    store.append(info.id, Message("user", "a"))
    assert store.truncate_messages(info.id, keep=5) == 0
    assert len(store.load_messages(info.id)) == 1

    # 空会话/不存在会话：无操作
    other = store.create(title="empty")
    assert store.truncate_messages(other.id, keep=0) == 0


def test_session_info_defaults():
    info = SessionInfo(id=1, title="t", model=None, created_at="c", updated_at="u")
    assert info.message_count == 0
