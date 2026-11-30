"""`app.cli.integrity` の DB 整合性検査テスト (Phase 5 契約 決定 5.4)。"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

from app.cli.integrity import main, run_integrity_checks
from app.db.database import init_database

TS = "2026-01-01T00:00:00.000000+00:00"


def _insert_rule(conn: sqlite3.Connection, rule_id: str, current_version: int) -> None:
    conn.execute(
        """
        INSERT INTO rules (
            id, title, category, status, rule_type, priority,
            current_version, file_path, created_at, updated_at
        ) VALUES (?, ?, 'general', 'active', 'strict', 'normal', ?, ?, ?, ?)
        """,
        (rule_id, "テストルール", current_version, f"{rule_id}.md", TS, TS),
    )


def _insert_version(conn: sqlite3.Connection, rule_id: str, version: int) -> None:
    conn.execute(
        """
        INSERT INTO rule_versions (
            rule_id, version, content_hash, created_by, created_at
        ) VALUES (?, ?, 'hash', 'tester', ?)
        """,
        (rule_id, version, TS),
    )


def _db(tmp_path: Path) -> Path:
    path = tmp_path / "household.db"
    init_database(path).close()
    return path


def test_valid_database_passes(tmp_path: Path) -> None:
    db = _db(tmp_path)
    conn = sqlite3.connect(db)
    _insert_rule(conn, "general-001", 1)
    _insert_version(conn, "general-001", 1)
    conn.commit()
    conn.close()

    report = run_integrity_checks(db)
    assert report["ok"] is True
    assert {item["name"] for item in report["checks"]} == {
        "integrity_check",
        "foreign_key_check",
        "user_version",
        "rule_current_version",
        "messages_orphans",
    }
    assert all(item["ok"] for item in report["checks"])


def test_missing_database_fails_without_traceback(tmp_path: Path) -> None:
    report = run_integrity_checks(tmp_path / "absent.db")
    assert report["ok"] is False
    opened = [item for item in report["checks"] if item["name"] == "database_open"]
    assert opened and opened[0]["ok"] is False


def test_orphan_row_detected_by_foreign_key_check(tmp_path: Path) -> None:
    db = _db(tmp_path)
    # foreign_keys を ON にしない 直接 書き込み を 再現する (孤立 行)。
    conn = sqlite3.connect(db)
    conn.execute(
        """
        INSERT INTO rule_versions (
            rule_id, version, content_hash, created_by, created_at
        ) VALUES ('ghost-001', 1, 'hash', 'tester', ?)
        """,
        (TS,),
    )
    conn.commit()
    conn.close()

    report = run_integrity_checks(db)
    assert report["ok"] is False
    fk = [item for item in report["checks"] if item["name"] == "foreign_key_check"]
    assert fk[0]["ok"] is False
    assert fk[0]["details"]["count"] == 1


def test_rule_version_pointer_mismatch_detected(tmp_path: Path) -> None:
    db = _db(tmp_path)
    conn = sqlite3.connect(db)
    _insert_rule(conn, "general-001", 2)  # version 2 を 指す が 実在 は 1 のみ
    _insert_version(conn, "general-001", 1)
    conn.commit()
    conn.close()

    report = run_integrity_checks(db)
    assert report["ok"] is False
    pointer = [
        item for item in report["checks"] if item["name"] == "rule_current_version"
    ]
    assert pointer[0]["ok"] is False
    assert pointer[0]["details"]["samples"] == [
        {"rule_id": "general-001", "version": 2}
    ]


def test_user_version_mismatch_detected(tmp_path: Path) -> None:
    db = _db(tmp_path)
    conn = sqlite3.connect(db)
    conn.execute("PRAGMA user_version = 1")
    conn.commit()
    conn.close()

    report = run_integrity_checks(db)
    assert report["ok"] is False
    version = [item for item in report["checks"] if item["name"] == "user_version"]
    assert version[0]["ok"] is False
    assert version[0]["details"]["actual"] == 1


def test_orphan_message_detected(tmp_path: Path) -> None:
    db = _db(tmp_path)
    # foreign_keys off の 直接 書き込み で 孤児 messages 行 を 作る。
    conn = sqlite3.connect(db)
    conn.execute(
        """
        INSERT INTO messages (id, conversation_id, role, content, created_at)
        VALUES ('msg-0001', 'ghost-thread', 'user', 'こんにちは', ?)
        """,
        (TS,),
    )
    conn.commit()
    conn.close()

    report = run_integrity_checks(db)
    assert report["ok"] is False
    orphans = [item for item in report["checks"] if item["name"] == "messages_orphans"]
    assert orphans[0]["ok"] is False
    assert orphans[0]["details"]["samples"] == [
        {"message_id": "msg-0001", "conversation_id": "ghost-thread"}
    ]


def test_cli_exit_code_and_output(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db = _db(tmp_path)
    assert main(["--db", str(db)]) == 0
    ok_out = capsys.readouterr().out
    assert ok_out.startswith("integrity ok:")

    broken = tmp_path / "absent.db"
    assert main(["--db", str(broken)]) == 1
    assert json.loads(capsys.readouterr().out)["ok"] is False
