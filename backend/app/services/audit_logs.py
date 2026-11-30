"""audit_logs (README §11.7) 永続化リポジトリ (Phase 4 契約 決定 4.2)。

AuditTrail のメモリ台帳はそのまま正本とし、本 module は追記専用の sink と
起動時 rehydrate 読み出しのみを提供する。書き込み失敗は呼び出し側 (AuditTrail)
で握りつぶすため、ここで例外を投げても監査記録自体は止まらない。

created_at の形式対応: AuditTrail は Tokyo ISO (millisecond, '+09:00') を
保持するが、0003 migration の CHECK は UTC microsecond '+00:00' 正準 text
のみ許容する (決定 1.20)。保存時は aware datetime 経由で UTC へ正規化し、
読み出し時は Tokyo ISO へ戻すことで、メモリ側と同一に見える値を保つ。
"""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from datetime import datetime
from pathlib import Path
from typing import Any

from app.clock import tokyo_tz
from app.db.database import connect, from_db_timestamp, to_db_timestamp

from .audit import AuditEntry, AuditTrail

# rehydrate 時に読み込む最大件数。AuditTrail の既定 max_entries と揃え、
# メモリ台帳と DB 読み出しの容量のずれを生じさせない。
_REHYDRATE_LIMIT = 10_000


def _parse_entry_id(entry_id: str) -> int | None:
    """'aud-%06d' を DB id へ写す。連番以外は None (autoincrement 委託)。"""
    head, _, digits = entry_id.partition("-")
    if head != "aud" or not digits.isdigit():
        return None
    return int(digits)


class AuditLogRepository:
    """audit_logs 台帳への追記と、rehydrate 用の直近読み出しを行う。"""

    def __init__(self, db_path: Path) -> None:
        self._db_path = Path(db_path)

    def record(
        self,
        entry: AuditEntry,
    ) -> int:
        """1 エントリを追加し、採番された DB id を返す。

        entry_id ('aud-%06d') を解釈して id を明示 INSERT する。これにより
        バックエンド再起動をまたいでもメモリ側採番と DB id の対応が保たれ、
        古い entry_id の取り直し (上書き事故) を防げる。連番が解釈できない、
        または id 衝突 (DB 手編集等) した場合は autoincrement にフォールバック
        し、rehydrate 時の max(id) でメモリ側採番が追随する。
        """
        row_id = _parse_entry_id(entry.entry_id)
        created_at = to_db_timestamp(datetime.fromisoformat(entry.created_at))
        detail_json = json.dumps(entry.detail, ensure_ascii=False)
        columns = "actor, action, resource_type, resource_id, details_json, created_at"
        values = (
            entry.actor,
            entry.action,
            entry.kind,
            entry.target,
            detail_json,
            created_at,
        )
        with closing(connect(self._db_path)) as conn:
            cursor = None
            if row_id is not None:
                placeholders = ", ".join("?" for _ in range(len(values) + 1))
                insert_with_id = (
                    f"INSERT INTO audit_logs (id, {columns}) VALUES ({placeholders})"
                )
                try:
                    cursor = conn.execute(insert_with_id, (row_id, *values))
                except sqlite3.IntegrityError:
                    # id 衝突 (DB 手編集等) は autoincrement で救済する。
                    cursor = None
            if cursor is None:
                cursor = conn.execute(
                    f"INSERT INTO audit_logs ({columns}) VALUES (?, ?, ?, ?, ?, ?)",
                    values,
                )
            conn.commit()
            return int(cursor.lastrowid or 0)

    def list_page(
        self,
        *,
        kind: str | None = None,
        actor: str | None = None,
        resource_id: str | None = None,
        session_id: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[list[dict[str, Any]], int]:
        """audit_logs を新しい順 (id DESC) で 1 ページ返し、条件total を添える。

        行は README §11.7 列を snake key とし、details_json は parse して
        ``details`` (決定 4.5)。session_id は §12.4 の join に従い
        details.session_id の完全一致で絞る (json_extract が使えない壊れた
        details_json は一致しない)。kind は resource_type 列の値。
        """
        conditions: list[str] = []
        params: list[Any] = []
        if kind is not None:
            conditions.append("resource_type = ?")
            params.append(kind)
        if actor is not None:
            conditions.append("actor = ?")
            params.append(actor)
        if resource_id is not None:
            conditions.append("resource_id = ?")
            params.append(resource_id)
        if session_id is not None:
            conditions.append("json_extract(details_json, '$.session_id') = ?")
            params.append(session_id)
        where = f" WHERE {' AND '.join(conditions)}" if conditions else ""
        page_limit = min(max(int(limit), 1), 500)
        page_offset = max(int(offset), 0)
        with closing(connect(self._db_path)) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                "SELECT id, actor, action, resource_type, resource_id,"
                " details_json, created_at"
                f" FROM audit_logs{where}"
                " ORDER BY id DESC LIMIT ? OFFSET ?",
                (*params, page_limit, page_offset),
            ).fetchall()
            total = int(
                conn.execute(
                    f"SELECT COUNT(*) FROM audit_logs{where}", tuple(params)
                ).fetchone()[0]
            )
        return [
            {
                "id": int(row["id"]),
                "actor": row["actor"],
                "action": row["action"],
                "resource_type": row["resource_type"],
                "resource_id": row["resource_id"],
                "details": _load_detail(row["details_json"]),
                "created_at": row["created_at"],
            }
            for row in rows
        ], total

    def load_recent(self, limit: int) -> tuple[list[AuditEntry], int]:
        """直近 limit 件 (古い順) と DB の最大 id を返す (起動時 rehydrate 用)。

        返す created_at は AuditTrail のメモリ表現 (Tokyo ISO millisecond) に
        揃える。details_json が壊れている行は detail を空 dict として読み、
        起動を妨げない。
        """
        with closing(connect(self._db_path)) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                "SELECT id, actor, action, resource_type, resource_id,"
                " details_json, created_at"
                " FROM audit_logs ORDER BY id DESC LIMIT ?",
                (max(int(limit), 0),),
            ).fetchall()
            max_id_row = conn.execute(
                "SELECT COALESCE(MAX(id), 0) FROM audit_logs"
            ).fetchone()
        entries = [
            AuditEntry(
                entry_id=f"aud-{int(row['id']):06d}",
                kind=str(row["resource_type"]),
                actor=str(row["actor"]),
                action=str(row["action"]),
                target=str(row["resource_id"])
                if row["resource_id"] is not None
                else None,
                detail=_load_detail(row["details_json"]),
                created_at=_to_tokyo_iso(str(row["created_at"])),
            )
            for row in reversed(rows)
        ]
        return entries, int(max_id_row[0])


def _load_detail(raw: str | None) -> dict[str, Any]:
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _to_tokyo_iso(text: str) -> str:
    return (
        from_db_timestamp(text)
        .astimezone(tokyo_tz())
        .isoformat(timespec="milliseconds")
    )


def build_persistent_audit_trail(db_path: Path) -> AuditTrail:
    """起動用: DB から直近を再読込し、永続化 sink を付けた AuditTrail を返す。

    audit_logs の直近 _REHYDRATE_LIMIT 件をメモリ台帳へ復元し、entry_id 連番を
    DB の max id へ追随させる (決定 4.2)。以後の record() はメモリと DB へ
    同時に積まれ、再起動をまたいでも台帳が途切れない。
    """
    repository = AuditLogRepository(db_path)
    trail = AuditTrail(sink=repository)
    restored, max_id = repository.load_recent(_REHYDRATE_LIMIT)
    trail.restore(restored, next_sequence=max_id)
    return trail
