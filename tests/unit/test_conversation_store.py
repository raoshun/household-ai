"""スライス D: ConversationStore の永続化 (Phase 4 契約 決定 4.3)。

conversations / messages テーブルへの書き込み・読み出しと、Tokyo ISO ↔
UTC 正準 text の変換規約を確認する (0003 migration の CHECK を通過する
形式であることも併せて検証する)。
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from app.db.database import init_database
from app.services.conversation_store import ConversationStore


@pytest.fixture
def db_path(tmp_path: Path) -> Path:
    path = tmp_path / "household.db"
    init_database(path).close()
    return path


def _rows(db_path: Path, sql: str) -> list[sqlite3.Row]:
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    try:
        return conn.execute(sql).fetchall()
    finally:
        conn.close()


def test_create_and_load_roundtrip(db_path: Path) -> None:
    store = ConversationStore(db_path)
    store.create(
        "t-1",
        title="タイトル",
        created_at="2026-11-30T10:00:00.123+09:00",
        model="gemma4:e2b",
    )
    store.append_message(
        "t-1:m1",
        "t-1",
        role="user",
        content="今日の予定は？",
        created_at="2026-11-30T10:00:05.456+09:00",
        metadata={"turn_id": "t-1:t0", "source": "chat"},
    )
    store.append_message(
        "t-1:m2",
        "t-1",
        role="assistant",
        content="予定はありません。",
        created_at="2026-11-30T10:00:09.789+09:00",
        metadata={"turn_id": "t-1:t0", "stop_reason": "end_turn"},
    )

    conversations = store.load()
    assert len(conversations) == 1
    conv = conversations[0]
    assert conv.conversation_id == "t-1"
    assert conv.title == "タイトル"
    assert conv.model == "gemma4:e2b"
    # 読み出しは Tokyo ISO (millisecond) 表記に戻る
    assert conv.created_at == "2026-11-30T10:00:00.123+09:00"
    assert [m.message_id for m in conv.messages] == ["t-1:m1", "t-1:m2"]
    assert [m.role for m in conv.messages] == ["user", "assistant"]
    assert conv.messages[0].content == "今日の予定は？"
    assert conv.messages[0].created_at == "2026-11-30T10:00:05.456+09:00"
    assert conv.messages[0].metadata == {"turn_id": "t-1:t0", "source": "chat"}
    assert conv.messages[1].metadata == {"turn_id": "t-1:t0", "stop_reason": "end_turn"}


def test_db_rows_use_canonical_utc_timestamps(db_path: Path) -> None:
    store = ConversationStore(db_path)
    store.create("t-1", title="x", created_at="2026-11-30T10:00:00.123+09:00")
    store.append_message(
        "t-1:m1",
        "t-1",
        role="user",
        content="hello",
        created_at="2026-11-30T10:00:05+09:00",
    )

    conv_rows = _rows(db_path, "SELECT created_at, updated_at FROM conversations")
    msg_rows = _rows(db_path, "SELECT created_at, metadata_json FROM messages")
    # 0003 migration の CHECK が求める UTC 正準 text (microsecond, +00:00)
    assert conv_rows[0]["created_at"] == "2026-11-30T01:00:00.123000+00:00"
    assert conv_rows[0]["updated_at"] == "2026-11-30T01:00:00.123000+00:00"
    assert msg_rows[0]["created_at"] == "2026-11-30T01:00:05.000000+00:00"
    # metadata なしのメッセージは metadata_json NULL (決定 4.1: 自由形式)
    assert msg_rows[0]["metadata_json"] is None


def test_rename_updates_title_and_updated_at(db_path: Path) -> None:
    store = ConversationStore(db_path)
    store.create("t-1", title="旧タイトル", created_at="2026-11-30T10:00:00+09:00")
    store.rename("t-1", title="新タイトル", updated_at="2026-11-30T12:34:56+09:00")

    conversations = store.load()
    assert conversations[0].title == "新タイトル"
    row = _rows(db_path, "SELECT updated_at FROM conversations")[0]
    assert row["updated_at"] == "2026-11-30T03:34:56.000000+00:00"
    # 存在しない会話は例外にせず無視される
    store.rename("missing", title="x", updated_at="2026-11-30T12:34:56+09:00")


def test_delete_removes_conversation_and_cascades_messages(db_path: Path) -> None:
    store = ConversationStore(db_path)
    store.create("t-1", title="x", created_at="2026-11-30T10:00:00+09:00")
    store.append_message(
        "t-1:m1",
        "t-1",
        role="user",
        content="a",
        created_at="2026-11-30T10:00:01+09:00",
    )
    store.create("t-2", title="y", created_at="2026-11-30T10:00:02+09:00")

    store.delete("t-1")

    assert [c.conversation_id for c in store.load()] == ["t-2"]
    msg_rows = _rows(db_path, "SELECT id FROM messages")
    assert [row["id"] for row in msg_rows] == []


def test_load_orders_by_rowid_and_skips_orphans(db_path: Path) -> None:
    store = ConversationStore(db_path)
    store.create("t-2", title="2番目", created_at="2026-11-30T10:00:00+09:00")
    store.create("t-1", title="1番目", created_at="2026-11-30T09:00:00+09:00")
    store.append_message(
        "t-1:m2",
        "t-1",
        role="assistant",
        content="b",
        created_at="2026-11-30T09:00:02+09:00",
    )
    store.append_message(
        "t-1:m1",
        "t-1",
        role="user",
        content="a",
        created_at="2026-11-30T09:00:01+09:00",
    )
    # 親を削除して孤児メッセージを作る (FK は会話削除で cascade しない経路)
    conn = sqlite3.connect(db_path)
    conn.execute("PRAGMA foreign_keys = OFF")
    conn.execute("DELETE FROM conversations WHERE id = 't-2'")
    conn.execute(
        "INSERT INTO messages (id, conversation_id, role, content, created_at)"
        " VALUES ('orphan', 't-ghost', 'user', 'x', '2026-11-30T01:00:00.000000+00:00')"
    )
    conn.commit()
    conn.close()

    conversations = store.load()
    # 会話・メッセージとも rowid 順 (作成依頼順) を保つ
    assert [c.conversation_id for c in conversations] == ["t-1"]
    assert [m.message_id for m in conversations[0].messages] == ["t-1:m2", "t-1:m1"]
