"""conversations / messages テーブルへの永続化ストア (Phase 4 契約 決定 4.3)。

ChatService のメモリ台帳 (Thread / _TurnRecord / メッセージ列) を写し取り、
conversations と messages へ同款の行を追加で書き込む。書き込み先は 0003
migration の既存テーブルのみを使い、schema は変更しない (決定 4.1)。
書き込み失敗は ChatService 側で握りつぶすため、ここで例外を投げてもチャット
処理は止まらない。

保存対象は「到達済みの事実」だけである:
- Thread 作成時: conversations 1 行 (作成時刻・モデル付き)
- turn 完了時: user / assistant メッセージ行 (terminal な stop_reason を
  metadata_json へ記録)。中断・キャンセルで完了しなかった turn は書かない。
- rename: conversations.title / updated_at を追記
- delete_thread: conversations 行を削除 (messages は FK CASCADE で追随)

created_at の形式対応は audit_logs.py と同じ規約: メモリ側は Tokyo ISO
(millisecond, '+09:00') だが、0003 の CHECK は UTC microsecond '+00:00' 正準
text のみ許容する (決定 1.20)。保存時は UTC へ正規化し、読み出し時は Tokyo
ISO へ戻す。
"""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from app.clock import tokyo_iso
from app.db.database import connect, from_db_timestamp, to_db_timestamp


def _to_db_timestamp(value: str) -> str:
    """Tokyo ISO など aware な ISO text を DB 正準 (UTC microsecond) text へ。"""
    return to_db_timestamp(datetime.fromisoformat(value))


def _to_memory_timestamp(value: str) -> str:
    """DB 正準 text をメモリ側の Tokyo ISO (millisecond) へ戻す。"""
    return tokyo_iso(from_db_timestamp(value))


@dataclass
class StoredMessage:
    """messages 1 行の読み出し結果。created_at は Tokyo ISO。"""

    message_id: str
    role: str
    content: str
    created_at: str
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass
class StoredConversation:
    """conversations 1 行とその messages (行順 = 追記順)。"""

    conversation_id: str
    title: str
    model: str | None
    created_at: str
    messages: list[StoredMessage] = field(default_factory=list)


class ConversationStore:
    """conversations / messages への追記・読み出し。

    ChatService のメモリ構造をそのまま写すための薄い DAO。接続は操作ごとに
    open/close する (AuditLogRepository と同じ方針)。
    """

    def __init__(self, db_path: Path) -> None:
        self._db_path = Path(db_path)

    def create(
        self,
        conversation_id: str,
        *,
        title: str,
        created_at: str,
        model: str | None = None,
    ) -> None:
        """Thread 作成と対応する conversations 行を追加する。"""
        moment = _to_db_timestamp(created_at)
        with closing(connect(self._db_path)) as conn:
            conn.execute(
                "INSERT INTO conversations"
                " (id, title, model, created_at, updated_at)"
                " VALUES (?, ?, ?, ?, ?)",
                (conversation_id, title, model, moment, moment),
            )
            conn.commit()

    def rename(
        self,
        conversation_id: str,
        *,
        title: str,
        updated_at: str,
    ) -> None:
        """conversations.title を更新する。行が存在しなければ何もしない。"""
        with closing(connect(self._db_path)) as conn:
            conn.execute(
                "UPDATE conversations SET title = ?, updated_at = ? WHERE id = ?",
                (title, _to_db_timestamp(updated_at), conversation_id),
            )
            conn.commit()

    def delete(
        self,
        conversation_id: str,
    ) -> None:
        """conversations 行を削除する。messages は FK CASCADE で消える。"""
        with closing(connect(self._db_path)) as conn:
            conn.execute(
                "DELETE FROM conversations WHERE id = ?",
                (conversation_id,),
            )
            conn.commit()

    def append_message(
        self,
        message_id: str,
        conversation_id: str,
        *,
        role: str,
        content: str,
        created_at: str,
        metadata: dict[str, Any] | None = None,
    ) -> None:
        """messages 1 行を追記する。metadata は metadata_json へ自由形式で保存する。"""
        metadata_json = json.dumps(metadata, ensure_ascii=False) if metadata else None
        with closing(connect(self._db_path)) as conn:
            conn.execute(
                "INSERT INTO messages"
                " (id, conversation_id, role, content, created_at, metadata_json)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                (
                    message_id,
                    conversation_id,
                    role,
                    content,
                    _to_db_timestamp(created_at),
                    metadata_json,
                ),
            )
            conn.commit()

    def load(self) -> list[StoredConversation]:
        """保存済みの会話と messages を行追加順 (最古→最新) で読み出す。

        messages のソートは rowid 順。ChatService.rehydrate() は起動時のみ
        呼び出す前提のため、件数の上限は設けない。
        """
        with closing(connect(self._db_path)) as conn:
            conn.row_factory = sqlite3.Row
            conversation_rows = conn.execute(
                "SELECT id, title, model, created_at FROM conversations ORDER BY rowid"
            ).fetchall()
            message_rows = conn.execute(
                "SELECT id, conversation_id, role, content, created_at, metadata_json"
                " FROM messages ORDER BY rowid"
            ).fetchall()

        conversations: dict[str, StoredConversation] = {}
        for row in conversation_rows:
            conversations[str(row["id"])] = StoredConversation(
                conversation_id=str(row["id"]),
                title=str(row["title"]),
                model=str(row["model"]) if row["model"] is not None else None,
                created_at=_to_memory_timestamp(str(row["created_at"])),
            )
        for row in message_rows:
            conversation = conversations.get(str(row["conversation_id"]))
            if conversation is None:
                # 親を失った孤児行 (DB 手編集等) は復元対象から除外する。
                continue
            raw_metadata = row["metadata_json"]
            metadata = json.loads(raw_metadata) if raw_metadata else {}
            conversation.messages.append(
                StoredMessage(
                    message_id=str(row["id"]),
                    role=str(row["role"]),
                    content=str(row["content"]),
                    created_at=_to_memory_timestamp(str(row["created_at"])),
                    metadata=metadata if isinstance(metadata, dict) else {},
                )
            )
        return list(conversations.values())


__all__ = [
    "ConversationStore",
    "StoredConversation",
    "StoredMessage",
]
