"""Phase 4 決定 4.5 の閲覧 REST endpoint の tests。

`GET /api/audit`・`GET /api/audit/timeline`・`GET /api/history/judgment-logs`
の HTTP 層 (認証・query 検証・並び順・ページング・total・details parse) を検証
する。repository 単体の挙動は service 層のため、DB 初期化済み app.state へ
同一 db_path を通して通しで行う。
"""

from __future__ import annotations

import base64
import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.api.auth import build_authenticator, sha256_hex
from app.config import DEFAULT_API_CORS_ORIGINS, Settings
from app.db.database import init_database
from app.main import create_app
from app.services.audit import AuditEntry
from app.services.audit_logs import AuditLogRepository
from app.services.judgment_logs import JudgmentLogStore

USER_ID = "parent-a"
PASSWORD = "household-test-password"


def _auth_header() -> dict[str, str]:
    token = base64.b64encode(f"{USER_ID}:{PASSWORD}".encode()).decode()
    return {"Authorization": f"Basic {token}"}


@pytest.fixture()
def env(tmp_path: Path) -> Iterator[tuple[TestClient, Path]]:
    settings = Settings(
        data_dir=tmp_path,
        api_users_json=json.dumps(
            [
                {
                    "id": USER_ID,
                    "password_sha256": sha256_hex(PASSWORD),
                    "role": "member",
                }
            ]
        ),
        api_cors_origins=list(DEFAULT_API_CORS_ORIGINS),
    )
    app = create_app(settings)
    # lifespan を回さず DB・rules_db_path・authenticator のみ手で用意する
    # (ollama 接続回避)。
    init_database(settings.database_path).close()
    app.state.rules_db_path = settings.database_path
    app.state.authenticator = build_authenticator(settings)
    yield TestClient(app), settings.database_path


def _record_audit(
    db_path: Path,
    *,
    kind: str = "rule_mutation",
    actor: str = "parent-a",
    action: str = "rule_created",
    target: str = "rule-1",
    detail: dict[str, Any] | None = None,
    second: int = 0,
) -> int:
    created_at = f"2026-11-30T12:00:{second:02d}.000+09:00"
    entry = AuditEntry(
        entry_id=f"aud-{second + 1:06d}",
        kind=kind,
        actor=actor,
        action=action,
        target=target,
        detail=detail or {},
        created_at=created_at,
    )
    return AuditLogRepository(db_path).record(entry)


# ---------------------------------------------------------------------------
# 認証
# ---------------------------------------------------------------------------


def test_audit_endpoints_require_basic_auth(env: tuple[TestClient, Path]) -> None:
    client, _ = env
    assert client.get("/api/audit").status_code == 401
    assert (
        client.get("/api/audit/timeline", params={"session_id": "t1"}).status_code
        == 401
    )
    assert client.get("/api/history/judgment-logs").status_code == 401


# ---------------------------------------------------------------------------
# GET /api/audit
# ---------------------------------------------------------------------------


def test_audit_list_newest_first_with_parsed_details(
    env: tuple[TestClient, Path],
) -> None:
    client, db_path = env
    _record_audit(db_path, action="rule_created", second=1)
    _record_audit(
        db_path,
        kind="approval",
        actor="parent-b",
        action="approval_resolved",
        detail={"target_type": "rule"},
        second=2,
    )

    body = client.get("/api/audit", headers=_auth_header()).json()
    assert body["total"] == 2
    rows = body["entries"]
    assert [row["action"] for row in rows] == ["approval_resolved", "rule_created"]
    assert [row["id"] for row in rows] == sorted(
        (row["id"] for row in rows), reverse=True
    )
    assert rows[0]["actor"] == "parent-b"
    assert rows[0]["resource_type"] == "approval"
    assert rows[0]["resource_id"] == "rule-1"
    assert rows[0]["details"] == {"target_type": "rule"}
    assert rows[1]["details"] == {}
    # §11.7 列の snake key のみ (details_json 生文字列は出さない)
    assert set(rows[0]) == {
        "id",
        "actor",
        "action",
        "resource_type",
        "resource_id",
        "details",
        "created_at",
    }


def test_audit_filters_kind_actor_resource_id(
    env: tuple[TestClient, Path],
) -> None:
    client, db_path = env
    _record_audit(
        db_path, kind="rule_mutation", actor="parent-a", target="rule-1", second=1
    )
    _record_audit(db_path, kind="approval", actor="parent-b", target="rule-2", second=2)
    _record_audit(db_path, kind="approval", actor="parent-b", target="rule-3", second=3)

    by_kind = client.get(
        "/api/audit", params={"kind": "approval"}, headers=_auth_header()
    ).json()
    assert by_kind["total"] == 2
    assert all(row["resource_type"] == "approval" for row in by_kind["entries"])

    single = by_kind["entries"][0]
    by_actor = client.get(
        "/api/audit",
        params={
            "kind": "approval",
            "actor": "parent-b",
            "resource_id": single["resource_id"],
        },
        headers=_auth_header(),
    ).json()
    assert by_actor["total"] == 1
    assert by_actor["entries"][0]["id"] == single["id"]
    assert client.get(
        "/api/audit", params={"actor": "nobody"}, headers=_auth_header()
    ).json() == {"entries": [], "total": 0}


def test_audit_limit_and_offset_pagination(env: tuple[TestClient, Path]) -> None:
    client, db_path = env
    for i in range(5):
        _record_audit(db_path, action=f"act_{i}", second=i)

    page1 = client.get("/api/audit", params={"limit": 2}, headers=_auth_header()).json()
    assert page1["total"] == 5
    assert [row["action"] for row in page1["entries"]] == ["act_4", "act_3"]

    page2 = client.get(
        "/api/audit", params={"limit": 2, "offset": 2}, headers=_auth_header()
    ).json()
    assert page2["total"] == 5
    assert [row["action"] for row in page2["entries"]] == ["act_2", "act_1"]

    tail = client.get(
        "/api/audit", params={"limit": 2, "offset": 4}, headers=_auth_header()
    ).json()
    assert [row["action"] for row in tail["entries"]] == ["act_0"]


@pytest.mark.parametrize(
    "params",
    [{"limit": 0}, {"limit": 501}, {"offset": -1}],
)
def test_audit_rejects_out_of_range_pagination(
    env: tuple[TestClient, Path], params: dict[str, int]
) -> None:
    client, _ = env
    resp = client.get("/api/audit", params=params, headers=_auth_header())
    assert resp.status_code == 400


# ---------------------------------------------------------------------------
# GET /api/audit/timeline
# ---------------------------------------------------------------------------


def test_audit_timeline_joins_detail_session_id(
    env: tuple[TestClient, Path],
) -> None:
    client, db_path = env
    _record_audit(
        db_path,
        kind="session",
        action="session_created",
        detail={"session_id": "t1"},
        second=1,
    )
    _record_audit(
        db_path,
        kind="tool_execution",
        action="tool_started",
        detail={"session_id": "t2"},
        second=2,
    )
    _record_audit(
        db_path,
        kind="tool_execution",
        action="tool_finished",
        detail={"session_id": "t1"},
        second=3,
    )
    _record_audit(db_path, kind="provider", action="provider_used", detail={}, second=4)

    body = client.get(
        "/api/audit/timeline", params={"session_id": "t1"}, headers=_auth_header()
    ).json()
    assert body["total"] == 2
    assert [row["action"] for row in body["entries"]] == [
        "tool_finished",
        "session_created",
    ]
    assert all(row["details"]["session_id"] == "t1" for row in body["entries"])


def test_audit_timeline_requires_session_id(env: tuple[TestClient, Path]) -> None:
    client, _ = env
    assert client.get("/api/audit/timeline", headers=_auth_header()).status_code == 400
    assert (
        client.get(
            "/api/audit/timeline", params={"session_id": ""}, headers=_auth_header()
        ).status_code
        == 400
    )


# ---------------------------------------------------------------------------
# GET /api/history/judgment-logs
# ---------------------------------------------------------------------------


def _record_judgment_log(
    db_path: Path,
    *,
    conversation_id: str,
    applied_rules: list[dict[str, Any]] | None = None,
) -> int:
    return JudgmentLogStore(db_path).record(
        conversation_id=conversation_id,
        message_id=f"msg-{conversation_id}",
        applied_rules=(
            applied_rules
            if applied_rules is not None
            else [{"rule_id": "rule-1", "version": 2}]
        ),
        provider="ollama",
        model="gemma4:e2b",
    )


def test_judgment_logs_list_newest_first_parsed(
    env: tuple[TestClient, Path],
) -> None:
    client, db_path = env
    first = _record_judgment_log(db_path, conversation_id="c1")
    second = _record_judgment_log(db_path, conversation_id="c2")

    body = client.get("/api/history/judgment-logs", headers=_auth_header()).json()
    assert body["total"] == 2
    rows = body["logs"]
    assert [row["id"] for row in rows] == [second, first]
    assert rows[0]["conversation_id"] == "c2"
    assert rows[0]["message_id"] == "msg-c2"
    assert rows[0]["applied_rules"] == [{"rule_id": "rule-1", "version": 2}]
    assert rows[0]["provider"] == "ollama"
    assert rows[0]["model"] == "gemma4:e2b"
    assert "applied_rules_json" not in rows[0]


def test_judgment_logs_filter_and_pagination(
    env: tuple[TestClient, Path],
) -> None:
    client, db_path = env
    _record_judgment_log(db_path, conversation_id="c1")
    _record_judgment_log(db_path, conversation_id="c2")
    _record_judgment_log(db_path, conversation_id="c1")

    filtered = client.get(
        "/api/history/judgment-logs",
        params={"conversation_id": "c1"},
        headers=_auth_header(),
    ).json()
    assert filtered["total"] == 2
    assert all(row["conversation_id"] == "c1" for row in filtered["logs"])

    page = client.get(
        "/api/history/judgment-logs",
        params={"conversation_id": "c1", "limit": 1, "offset": 1},
        headers=_auth_header(),
    ).json()
    assert page["total"] == 2
    assert len(page["logs"]) == 1
    assert page["logs"][0]["id"] == filtered["logs"][1]["id"]

    assert client.get(
        "/api/history/judgment-logs",
        params={"conversation_id": "nope"},
        headers=_auth_header(),
    ).json() == {"logs": [], "total": 0}


def test_judgment_logs_limit_bounds_rejected(
    env: tuple[TestClient, Path],
) -> None:
    client, _ = env
    assert (
        client.get(
            "/api/history/judgment-logs",
            params={"limit": 501},
            headers=_auth_header(),
        ).status_code
        == 400
    )
    assert (
        client.get(
            "/api/history/judgment-logs",
            params={"offset": -1},
            headers=_auth_header(),
        ).status_code
        == 400
    )
