"""app.cli.backup のユニットテスト (Phase 5 決定 5.3/5.6)。

バックアップ書式: ``バックアップ先/YYYYmmdd-HHMMSS/`` に ``data.tar.gz`` と
``SHA256SUMS``、``RESTORE.md`` を書く。tar には ``VACUUM INTO`` で生成した
``household.db`` と、データディレクトリの規則 Markdown・設定を含む
(``copilot-runtime/`` は対象外)。
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import tarfile
import time
from pathlib import Path

import pytest

from app.cli import backup
from app.db.database import init_database

TS = "2026-01-01T00:00:00.000000+00:00"


def _data_dir(tmp_path: Path) -> Path:
    """既知の内容を持つデータディレクトリを作る。"""
    data = tmp_path / "data"
    init_database(data / "household.db")
    rules = data / "rules" / "parenting"
    rules.mkdir(parents=True)
    (rules / "screen-time.md").write_text(
        "---\ntitle: 画面時間\n---\n本文\n", encoding="utf-8"
    )
    conversations = data / "conversations"
    conversations.mkdir()
    (conversations / "note.txt").write_text("会話添付", encoding="utf-8")
    (data / "settings.json").write_text('{"household": "ok"}', encoding="utf-8")
    runtime = data / "copilot-runtime"
    runtime.mkdir()
    (runtime / "session.jsonl").write_text('{"huge": 1}\n', encoding="utf-8")
    with sqlite3.connect(data / "household.db") as conn:
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute(
            "INSERT INTO conversations (id, title, created_at, updated_at)"
            " VALUES (?,?,?,?)",
            ("thread-1", "タイトル", TS, TS),
        )
        conn.execute(
            "INSERT INTO messages (id, conversation_id, role, content, created_at)"
            " VALUES (?,?,?,?,?)",
            ("msg-0001", "thread-1", "user", "こんにちは", TS),
        )
        conn.commit()
    return data


def _run(
    tmp_path: Path,
    data: Path,
    monkeypatch: pytest.MonkeyPatch,
    stamp: str = "20260101-000000",
):
    monkeypatch.setattr(backup, "_timestamp", lambda: stamp)
    return backup.run_backup(dest=tmp_path / "backups", data_dir=data)


def test_backup_writes_contract_layout(tmp_path, monkeypatch) -> None:
    data = _data_dir(tmp_path)
    result = _run(tmp_path, data, monkeypatch)

    run_dir = result["run_dir"]
    assert Path(run_dir).name == "20260101-000000"
    assert sorted(p.name for p in Path(run_dir).iterdir()) == [
        "RESTORE.md",
        "SHA256SUMS",
        "data.tar.gz",
    ]

    with tarfile.open(Path(run_dir) / "data.tar.gz", "r:gz") as tar:
        names = set(tar.getnames())
    assert "household.db" in names
    assert "rules/parenting/screen-time.md" in names
    assert "settings.json" in names
    assert "conversations/note.txt" in names
    assert not any(n.startswith("copilot-runtime") for n in names)


def test_backup_db_is_consistent_snapshot(tmp_path, monkeypatch) -> None:
    data = _data_dir(tmp_path)
    result = _run(tmp_path, data, monkeypatch)
    archive = Path(result["run_dir"]) / "data.tar.gz"

    with tarfile.open(archive, "r:gz") as tar:
        member = tar.extractfile("household.db")
        assert member is not None
        restored = tmp_path / "restored.db"
        restored.write_bytes(member.read())

    with sqlite3.connect(restored) as conn:
        assert conn.execute("PRAGMA integrity_check").fetchone() == ("ok",)
        rows = conn.execute(
            "SELECT c.id, m.content FROM conversations c"
            " JOIN messages m ON m.conversation_id = c.id"
        ).fetchall()
    assert rows == [("thread-1", "こんにちは")]


def test_sha256sums_matches_archive(tmp_path, monkeypatch) -> None:
    data = _data_dir(tmp_path)
    result = _run(tmp_path, data, monkeypatch)
    run_dir = Path(result["run_dir"])
    digest = hashlib.sha256((run_dir / "data.tar.gz").read_bytes()).hexdigest()
    assert (run_dir / "SHA256SUMS").read_text(
        encoding="utf-8"
    ) == f"{digest}  data.tar.gz\n"


def test_restore_md_documents_procedure(tmp_path, monkeypatch) -> None:
    data = _data_dir(tmp_path)
    result = _run(tmp_path, data, monkeypatch)
    text = (Path(result["run_dir"]) / "RESTORE.md").read_text(encoding="utf-8")
    for keyword in ("停止", "volume", "起動", "verify-integrity"):
        assert keyword in text


def test_same_timestamp_collision_fails(tmp_path, monkeypatch) -> None:
    data = _data_dir(tmp_path)
    _run(tmp_path, data, monkeypatch)
    with pytest.raises(FileExistsError):
        _run(tmp_path, data, monkeypatch)


def test_missing_database_raises(tmp_path, monkeypatch) -> None:
    with pytest.raises(FileNotFoundError):
        backup.run_backup(dest=tmp_path / "backups", data_dir=tmp_path / "nowhere")


def test_cli_exit_code_and_output(tmp_path, monkeypatch, capsys) -> None:
    data = _data_dir(tmp_path)
    monkeypatch.setattr(backup, "_timestamp", lambda: "20260101-000000")
    assert backup.main(["--dest", str(tmp_path / "b"), "--data-dir", str(data)]) == 0
    out = capsys.readouterr().out.strip()
    assert out.startswith(f"backup ok: {tmp_path / 'b' / '20260101-000000'}")
    assert "household.db" in out

    bad = backup.main(
        ["--dest", str(tmp_path / "b"), "--data-dir", str(tmp_path / "nope")]
    )
    assert bad == 1
    report = json.loads(capsys.readouterr().out)
    assert report["ok"] is False


def test_timestamp_shape() -> None:
    stamp = backup._timestamp()
    time.strptime(stamp, "%Y%m%d-%H%M%S")
