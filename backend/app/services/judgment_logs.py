"""ターン終了時の judgment_logs 保存経路 (契約 決定 2.8 / README §11.6)。

table は Phase 1 の `0001_create_rule_tables.sql` で作成済みのため migration は
追加せず、本 module は書き込み経路のみを持つ。README §11.6 の列に version が
無いので、判断時点の version は applied_rules_json 側に込めて保存する
(0001 comment の差異 D-01)。
"""

from __future__ import annotations

import json
from contextlib import closing
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from app.clock import tokyo_now
from app.db.database import connect, to_db_timestamp


class JudgmentLogStore:
    """判断ヘッダ 1 行を judgment_logs (README §11.6) へ永続化する。"""

    def __init__(self, db_path: Path) -> None:
        self._db_path = Path(db_path)

    def record(
        self,
        *,
        conversation_id: str,
        message_id: str | None,
        applied_rules: list[dict[str, Any]],
        provider: str | None,
        model: str | None,
    ) -> int:
        """ターン終了の判断ヘッダを書き、採番された id を返す。

        決定 1.20 に従い DB 側では clock を読まず、aware datetime を
        UTC microsecond text で渡す。
        """
        created_at = to_db_timestamp(tokyo_now())
        payload = json.dumps(applied_rules, ensure_ascii=False, sort_keys=True)
        with closing(connect(self._db_path)) as conn:
            cursor = conn.execute(
                "INSERT INTO judgment_logs ("
                " conversation_id, message_id, applied_rules_json,"
                " provider, model, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                (conversation_id, message_id, payload, provider, model, created_at),
            )
            conn.commit()
            judgment_log_id = int(cursor.lastrowid or 0)
        return judgment_log_id


@dataclass(slots=True)
class _TurnBucket:
    conversation_id: str
    rules: dict[tuple[str, int], dict[str, Any]] = field(default_factory=dict)


class TurnJudgmentRecorder:
    """ターン中に適用したルール (rule_id+version) を turn 単位で蓄積する。

    契約 決定 2.8 では tool 実行時に適用した rule_id+version を蓄積し、ターン
    終了時に 1 行ヘッダで保存する。`turn_key` は呼び出し側が渡す一意キーで
    (session_id が解決済みなら session_id、未解決なら turn_id を使う)、
    解決後に :meth:`rebind_turn` でキーだけ寄せられる。
    """

    def __init__(self) -> None:
        self._buckets: dict[str, _TurnBucket] = {}

    def rebind_turn(self, previous_key: str | None, next_key: str) -> None:
        """previous_key で蓄積済みの分を next_key へ付け替える。"""
        if previous_key is None or previous_key == next_key:
            return
        bucket = self._buckets.pop(previous_key, None)
        if bucket is None:
            return
        existing = self._buckets.get(next_key)
        if existing is None:
            self._buckets[next_key] = bucket
            return
        for key, item in bucket.rules.items():
            existing.rules.setdefault(key, item)

    def record(
        self,
        turn_key: str,
        *,
        conversation_id: str,
        rule_id: str | int,
        version: int,
        source: str,
        tool_name: str,
    ) -> None:
        bucket = self._buckets.setdefault(
            turn_key,
            _TurnBucket(conversation_id=conversation_id),
        )
        key = (str(rule_id), int(version))
        bucket.rules.setdefault(
            key,
            {
                "rule_id": str(rule_id),
                "version": int(version),
                "source": source,
                "tool_name": tool_name,
            },
        )

    def take(self, turn_key: str | None) -> list[dict[str, Any]]:
        """蓄積を (rule_id, version) 昇順で取り出し、バケットを捨てる。"""
        if turn_key is None:
            return []
        bucket = self._buckets.pop(turn_key, None)
        if bucket is None or not bucket.rules:
            return []
        return sorted(
            bucket.rules.values(),
            key=lambda item: (item["rule_id"], item["version"]),
        )
