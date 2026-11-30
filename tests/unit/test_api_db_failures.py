"""Phase 5 決定 5.6 の 障害 試験: SQLite ファイル 破損・DB 接続 失敗 の API fallback。

契約 §5.6 より (1) 破損 DB に対して API が 500 problem 型 を 返し 保存 データ が
壊れ ない こと、(2) DB 接続 失敗 の fallback、を unit で 検証 する。破損 は
契約 通り «コピー DB の byte を 壊し て integrity_check が failure に なる»
レベル (ヘッダ 全壊 = 「file is not a database」は 対象 外) で 行う。
problem 型 本文 は 決定 1.9 の JSONResponse 運用 (code は
`unknown_error.internal_error`) に 従う。
"""

from __future__ import annotations

import base64
import hashlib
import json
import sqlite3
from collections.abc import Iterator
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.api.auth import sha256_hex
from app.config import DEFAULT_API_CORS_ORIGINS, Settings
from app.db.database import connect
from app.main import create_app

USER_ID = "parent-a"
PASSWORD = "household-test-drill-password"

#: 監査 行 の details_json に 埋める 目印。この byte 帯 を 壊し て 破損 を 再現 する。
MARKER = "marker-9f3a1c2b7d-audit-row"


def settings_for(tmp_path: Path, **overrides: Any) -> Settings:
    users = json.dumps(
        [{"id": USER_ID, "password_sha256": sha256_hex(PASSWORD), "role": "member"}]
    )
    values: dict[str, Any] = {
        "data_dir": tmp_path,
        "api_users_json": users,
        "api_cors_origins": list(DEFAULT_API_CORS_ORIGINS),
    }
    values.update(overrides)
    return Settings(**values)


def auth_header() -> dict[str, str]:
    token = base64.b64encode(f"{USER_ID}:{PASSWORD}".encode()).decode("ascii")
    return {"Authorization": f"Basic {token}"}


def audit_row_at(db_path: Path) -> None:
    """audit_logs に MARKER 付き 行 を 1 件 直接 書く (startup 後の 実 DB へ)。"""

    created_at = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S.%f") + "+00:00"
    with closing(connect(db_path)) as conn:
        conn.execute(
            "INSERT INTO audit_logs (actor, action, resource_type, resource_id,"
            " details_json, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            (
                "system",
                "drill",
                "rule",
                "r1",
                json.dumps({"note": f"{MARKER} " + "p" * 300}),
                created_at,
            ),
        )
        conn.commit()


def integrity_check(db_path: Path) -> str:
    conn = sqlite3.connect(db_path)
    try:
        return str(conn.execute("PRAGMA integrity_check").fetchone()[0])
    finally:
        conn.close()


@pytest.fixture
def client_with_audit_row(tmp_path: Path) -> Iterator[tuple[TestClient, Settings]]:
    """startup 済み client と audit 行 入り DB を 用意する。"""

    settings = settings_for(tmp_path)
    app = create_app(settings)
    with TestClient(app, raise_server_exceptions=False) as client:
        audit_row_at(settings.database_path)
        yield client, settings


def test_corrupted_db_returns_500_problem_and_stored_data_intact(
    client_with_audit_row: tuple[TestClient, Settings],
) -> None:
    """コピー DB を 壊し て integrity_check failure → GET /api/audit は 500 problem 型。

    壊し た ファイル へ API が 更なる 書込み を せず (sha256 不変)、壊し て いない
    元 コピー は 復読 できる (= 保存 データ が 壊れ て いない) こと を 確認 する。
    """

    client, settings = client_with_audit_row
    db = settings.database_path

    ok = client.get("/api/audit", headers=auth_header())
    assert ok.status_code == 200
    assert MARKER in ok.text

    raw = db.read_bytes()
    pristine = db.with_name("pristine.db")
    pristine.write_bytes(raw)

    offset = raw.find(MARKER.encode())
    assert offset > 0
    corrupted = bytearray(raw)
    for i in range(offset - 20, offset + 800):
        corrupted[i] ^= 0xFF
    db.write_bytes(bytes(corrupted))
    assert integrity_check(db) != "ok", "integrity_check が failure に なっていない"

    sha_before = hashlib.sha256(db.read_bytes()).hexdigest()
    res = client.get("/api/audit", headers=auth_header())
    assert res.status_code == 500
    body = res.json()
    assert body["error_type"] == "unknown_error"
    assert body["code"] == "unknown_error.internal_error"

    sha_after = hashlib.sha256(db.read_bytes()).hexdigest()
    assert sha_after == sha_before, "API が 破損 DB へ 追記 した (保存データ破損)"

    # liveness は DB に 依存 しない ので 生き て いる
    assert client.get("/api/health").status_code == 200

    assert integrity_check(pristine) == "ok"
    conn = sqlite3.connect(pristine)
    try:
        assert conn.execute("SELECT COUNT(*) FROM audit_logs").fetchone()[0] == 1
    finally:
        conn.close()


def test_db_connection_failure_falls_back_to_500_problem(
    client_with_audit_row: tuple[TestClient, Settings],
) -> None:
    """DB が 開け ない 状態 では 500 problem 型 fallback、/api/health は 200 のまま。"""

    client, settings = client_with_audit_row
    db = settings.database_path

    db.unlink()
    db.mkdir()  # sqlite3 が 開け ない 状態 (unable to open database file)

    res = client.get("/api/audit", headers=auth_header())
    assert res.status_code == 500
    body = res.json()
    assert body["error_type"] == "unknown_error"
    assert body["code"] == "unknown_error.internal_error"
    assert "unable to open database file" in body["message"]
    assert body["recoverable"] is True

    assert client.get("/api/health").status_code == 200
