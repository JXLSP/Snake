"""SQLite 会话持久化：会话与消息的存取。

设计：
- 标准库 sqlite3，同步调用（本地文件、毫秒级），async 上下文可直接使用；
- 消息以追加方式写入，tool_calls 序列化为 JSON，可完整还原 AgentLoop 历史；
- 空会话（创建后没有任何消息）不进入 /resume 列表。
"""
from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from codecli.providers.base import Message, ToolCall

_SCHEMA = """
CREATE TABLE IF NOT EXISTS sessions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    title TEXT NOT NULL DEFAULT '',
    model TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id INTEGER NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    role TEXT NOT NULL,
    content TEXT,
    tool_calls TEXT,
    tool_call_id TEXT,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_messages_session ON messages(session_id, id);
"""


def _now() -> str:
    """UTC ISO 时间戳（毫秒精度，字符串序即时间序）。"""
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


@dataclass
class SessionInfo:
    """会话概要（列表与 /resume 展示用）。"""

    id: int
    title: str
    model: str | None
    created_at: str
    updated_at: str
    message_count: int = 0


def _calls_to_json(tool_calls: list[ToolCall]) -> str | None:
    if not tool_calls:
        return None
    return json.dumps(
        [
            {"id": call.id, "name": call.name, "arguments": call.arguments}
            for call in tool_calls
        ],
        ensure_ascii=False,
    )


def _calls_from_json(raw: str | None) -> list[ToolCall]:
    if not raw:
        return []
    data = json.loads(raw)
    return [
        ToolCall(
            id=str(item.get("id", "")),
            name=str(item.get("name", "")),
            arguments=str(item.get("arguments", "")),
        )
        for item in data
    ]


class SessionStore:
    """会话存储（一个实例对应一个 SQLite 连接）。"""

    def __init__(self, db_path: Path) -> None:
        db_path = Path(db_path)
        db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(db_path, timeout=5.0)
        self._conn.execute("PRAGMA foreign_keys = ON")
        self._conn.execute("PRAGMA journal_mode = WAL")
        self._conn.executescript(_SCHEMA)
        self._conn.commit()

    # ---------------------------------------------------------------- 会话

    def create(self, *, title: str = "", model: str | None = None) -> SessionInfo:
        now = _now()
        cur = self._conn.execute(
            "INSERT INTO sessions (title, model, created_at, updated_at) "
            "VALUES (?, ?, ?, ?)",
            (title, model, now, now),
        )
        self._conn.commit()
        return SessionInfo(
            id=int(cur.lastrowid or 0),
            title=title,
            model=model,
            created_at=now,
            updated_at=now,
        )

    def get(self, session_id: int) -> SessionInfo | None:
        row = self._conn.execute(
            "SELECT id, title, model, created_at, updated_at FROM sessions WHERE id = ?",
            (session_id,),
        ).fetchone()
        if row is None:
            return None
        return SessionInfo(*row)

    def list_sessions(self, limit: int = 30) -> list[SessionInfo]:
        """最近会话（按更新时间倒序）；空会话不列出。"""
        rows = self._conn.execute(
            "SELECT s.id, s.title, s.model, s.created_at, s.updated_at, "
            "(SELECT COUNT(*) FROM messages m WHERE m.session_id = s.id) AS n "
            "FROM sessions s "
            "WHERE (SELECT COUNT(*) FROM messages m WHERE m.session_id = s.id) > 0 "
            "ORDER BY s.updated_at DESC, s.id DESC LIMIT ?",
            (limit,),
        ).fetchall()
        return [SessionInfo(*row) for row in rows]

    def set_model(self, session_id: int, model: str) -> None:
        self._conn.execute(
            "UPDATE sessions SET model = ?, updated_at = ? WHERE id = ?",
            (model, _now(), session_id),
        )
        self._conn.commit()

    def set_title(self, session_id: int, title: str) -> None:
        self._conn.execute(
            "UPDATE sessions SET title = ?, updated_at = ? WHERE id = ?",
            (title, _now(), session_id),
        )
        self._conn.commit()

    def delete(self, session_id: int) -> bool:
        cur = self._conn.execute("DELETE FROM sessions WHERE id = ?", (session_id,))
        self._conn.commit()
        return cur.rowcount > 0

    # ---------------------------------------------------------------- 消息

    def append(self, session_id: int, message: Message) -> None:
        """追加一条消息（历史只增不改，忠实还原 AgentLoop.messages）。"""
        self._conn.execute(
            "INSERT INTO messages "
            "(session_id, role, content, tool_calls, tool_call_id, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (
                session_id,
                message.role,
                message.content,
                _calls_to_json(message.tool_calls),
                message.tool_call_id,
                _now(),
            ),
        )
        self._conn.execute(
            "UPDATE sessions SET updated_at = ? WHERE id = ?", (_now(), session_id)
        )
        self._conn.commit()

    def load_messages(self, session_id: int) -> list[Message]:
        """按写入顺序载入会话全部消息。"""
        rows = self._conn.execute(
            "SELECT role, content, tool_calls, tool_call_id FROM messages "
            "WHERE session_id = ? ORDER BY id",
            (session_id,),
        ).fetchall()
        return [
            Message(
                role=role,
                content=content,
                tool_calls=_calls_from_json(calls),
                tool_call_id=call_id,
            )
            for role, content, calls, call_id in rows
        ]

    def truncate_messages(self, session_id: int, keep: int) -> int:
        """删除会话末尾多余消息，只保留前 keep 条（/retry 回滚失败轮次用）。

        返回实际删除条数；keep 不小于现有条数时不动。
        """
        rows = self._conn.execute(
            "SELECT id FROM messages WHERE session_id = ? ORDER BY id",
            (session_id,),
        ).fetchall()
        total = len(rows)
        if keep >= total:
            return 0
        keep = max(0, keep)
        cut_id = rows[keep][0]
        cur = self._conn.execute(
            "DELETE FROM messages WHERE session_id = ? AND id >= ?",
            (session_id, cut_id),
        )
        self._conn.execute(
            "UPDATE sessions SET updated_at = ? WHERE id = ?", (_now(), session_id)
        )
        self._conn.commit()
        return cur.rowcount

    def close(self) -> None:
        self._conn.close()
