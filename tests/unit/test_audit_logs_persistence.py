"""スライス A: 監査ログ audit_logs の永続化 (Phase 4 契約 決定 4.2)。

AuditTrail はメモリ台帳を正本としつつ、sink (AuditLogRepository) へ追記する。
起動時は build_persistent_audit_trail() で直近を再読込し、entry_id 連番を
DB の max id へ追随させる。sink 失敗が record() を止めないことも確認する。
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

from app.db.database import init_database
from app.services.audit import AuditEntry, AuditTrail
from app.services.audit_logs import AuditLogRepository, build_persistent_audit_trail


@pytest.fixture
def db_path(tmp_path: Path) -> Path:
    path = tmp_path / "household.db"
    init_database(path).close()
    return path


def _record(
    trail: AuditTrail,
    *,
    action: str = "実行",
    target: str = "rule-1",
) -> AuditEntry:
    return trail.record(
        kind="rule_mutation",
        actor="system",
        action=action,
        target=target,
        detail={"session_id": "sess-1", "notes": '改行\nと " 引用'},
    )


def test_record_persists_row_with_mapped_columns(db_path: Path) -> None:
    trail = AuditTrail(sink=AuditLogRepository(db_path))
    _record(trail)

    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    try:
        row = conn.execute("SELECT * FROM audit_logs").fetchone()
    finally:
        conn.close()
    assert row is not None
    # 決定 4.2 のマッピング: kind→resource_type 他
    assert int(row["id"]) == 1
    assert row["actor"] == "system"
    assert row["action"] == "実行"
    assert row["resource_type"] == "rule_mutation"
    assert row["resource_id"] == "rule-1"
    expected_notes = '改行\nと " 引用'
    assert json.loads(row["details_json"]) == {
        "session_id": "sess-1",
        "notes": expected_notes,
    }
    # created_at は CHECK 受理済みの UTC microsecond 正準 text (決定 1.20)
    assert row["created_at"].endswith("+00:00")


def test_sink_failure_does_not_break_record(db_path: Path) -> None:
    class BrokenSink:
        def record(self, entry: AuditEntry) -> None:
            raise RuntimeError("DB 障害")

    trail = AuditTrail(sink=BrokenSink())
    entry = _record(trail)

    assert entry.entry_id == "aud-000001"
    assert trail.entries() == [entry]


def test_rehydration_restores_entries_and_continues_sequence(db_path: Path) -> None:
    repo = AuditLogRepository(db_path)
    first = AuditTrail(sink=repo)
    _record(first, action="1件目")
    _record(first, action="2件目")

    # 再起動を模して新しい AuditTrail を組み直す
    second = build_persistent_audit_trail(db_path)
    restored = second.entries()
    assert [e.action for e in restored] == ["1件目", "2件目"]
    assert [e.entry_id for e in restored] == ["aud-000001", "aud-000002"]
    assert restored[0].kind == "rule_mutation"
    assert restored[0].detail["session_id"] == "sess-1"
    # Tokyo ISO (millisecond) 表現で復元され、timeline() の join も効く
    assert restored[0].created_at.endswith("+09:00")
    assert [t["action"] for t in second.timeline(session_id="sess-1")] == [
        "1件目",
        "2件目",
    ]

    entry = _record(second, action="3件目")
    assert entry.entry_id == "aud-000003"  # DB の max id から連番が途切れない


def test_restore_evicts_beyond_max_entries(db_path: Path) -> None:
    repo = AuditLogRepository(db_path)
    trail = AuditTrail(max_entries=5, sink=repo)
    for i in range(1, 6):
        _record(trail, action=f"{i}件目")

    restored_trail = AuditTrail(max_entries=3)
    entries, max_id = repo.load_recent(10)
    restored_trail.restore(entries, next_sequence=max_id)
    assert [e.action for e in restored_trail.entries()] == ["3件目", "4件目", "5件目"]
    assert restored_trail._sequence == 5


def test_id_collision_falls_back_with_explicit_ids(db_path: Path) -> None:
    # DB 側に同じ id が存在する場合 (手編集等) は autoincrement で救済し、
    # rehydrate 時の max id 追随で新規 entry_id の衝突を防ぐ。
    repo = AuditLogRepository(db_path)
    entry = AuditEntry(
        entry_id="aud-000001",
        kind="rule_mutation",
        actor="system",
        action="既存",
        target="rule-0",
        detail={},
        created_at="2026-11-30T12:00:00.000+09:00",
    )
    assert repo.record(entry) == 1
    assert repo.record(entry) == 2  # id 衝突 → autoincrement

    trail = build_persistent_audit_trail(db_path)
    assert len(trail.entries()) == 2
    next_entry = _record(trail, action="新規")
    assert next_entry.entry_id == "aud-000003"


# ---------------------------------------------------------------------------
# actor 検証 (決定 4.4: ルール変更の actor は認証ユーザー名)
# ---------------------------------------------------------------------------


def test_actor_accepts_spec_values_and_usernames() -> None:
    trail = AuditTrail()
    for actor in ("family", "policy", "system", "agent", "parent-a", "父-1", "a@b.c"):
        trail.record(
            kind="rule_mutation",
            actor=actor,
            action="実行",
            target="rule-1",
        )
    assert [entry.actor for entry in trail.entries()] == [
        "family",
        "policy",
        "system",
        "agent",
        "parent-a",
        "父-1",
        "a@b.c",
    ]


def test_actor_rejects_unknown_format() -> None:
    trail = AuditTrail()
    with pytest.raises(ValueError, match="actor"):
        trail.record(kind="rule_mutation", actor="bad actor", action="実行", target="t")
    with pytest.raises(ValueError, match="actor"):
        trail.record(kind="rule_mutation", actor="", action="実行", target="t")
