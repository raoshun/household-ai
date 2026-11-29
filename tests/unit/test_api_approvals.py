"""HITL 承認 API (Phase 3 決定 3.2) のテスト。

旧 rule version 承認用 endpoint は /api/rules/{rule_id}/approve|reject へ 移設 した
ため (test_api_rule_review.py)、本 file は PermissionBroker ベース の HITL
approval 专用 を 検証 する。create_app + lifespan で 起動 した app の ChatService を
Echo provider backed に 差替え、broker._records へ record を seed して HTTP 応答
(status・problem code・feedback の 挙動) だけ を見る。rule 状態機械そのものは
repository テスト が 検証済みの ため ここ では 触れない。
"""

from __future__ import annotations

import asyncio
import base64
import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.agent.permissions import (
    DENY_FEEDBACK_REJECTED,
    PermissionPrompt,
    PermissionRecord,
)
from app.agent.provider import ProviderHealth
from app.agent.runtime import AgentRuntime
from app.api.auth import sha256_hex
from app.config import DEFAULT_API_CORS_ORIGINS, Settings
from app.main import create_app
from app.services.chat import ChatService
from app.services.permissions_api import PermissionBrokerFacade

USER_ID = "parent-a"
PASSWORD = "household-test-password"

TO_DICT_KEYS = {
    "approval_id",
    "session_id",
    "tool_name",
    "arguments",
    "status",
    "decided_by",
    "feedback",
    "reason",
    "created_at",
    "updated_at",
    "resolved_at",
    "tool_call_id",
    "sequence",
    "timeout_seconds",
    "expires_at",
    "consumed_at",
}


class EchoSession:
    """承認 API は turn を回さないため session は使われない (interface 充足用)。"""

    async def stream(self, prompt: str):  # pragma: no cover
        raise AssertionError("stream must not be called")
        yield

    async def abort(self) -> None:  # pragma: no cover
        return None


class EchoProvider:
    name = "fake"

    async def health(self) -> ProviderHealth:
        return ProviderHealth(available=True)

    async def ensure_ready(self) -> None:
        return None

    async def start(self) -> None:
        return None

    async def stop(self) -> None:
        return None

    async def create_session(self, request: Any) -> EchoSession:
        return EchoSession()

    async def close_session(self, session_id: str) -> None:
        return None

    async def interrupt_session(self, session_id: str) -> None:
        return None

    async def session_ids(self) -> list[str]:
        return []


def settings_for(tmp_path: Path) -> Settings:
    users = json.dumps(
        [{"id": USER_ID, "password_sha256": sha256_hex(PASSWORD), "role": "member"}]
    )
    return Settings(
        data_dir=tmp_path,
        api_users_json=users,
        api_cors_origins=list(DEFAULT_API_CORS_ORIGINS),
    )


def auth_header() -> dict[str, str]:
    token = base64.b64encode(f"{USER_ID}:{PASSWORD}".encode()).decode()
    return {"Authorization": f"Basic {token}"}


@pytest.fixture()
def client(tmp_path: Path) -> Iterator[tuple[TestClient, PermissionBrokerFacade]]:
    settings = settings_for(tmp_path)
    app = create_app(settings)
    with TestClient(app) as test_client:
        runtime = AgentRuntime(settings, provider=EchoProvider())
        asyncio.run(runtime.start())
        service = ChatService(runtime=runtime, settings=settings)
        test_client.app.state.chat_service = service
        yield test_client, service._broker


def seed(
    broker: PermissionBrokerFacade,
    approval_id: str,
    *,
    tool_name: str = "write_rule",
    session_id: str = "sess-api-1",
    status: str = "pending",
) -> PermissionRecord:
    """broker に 直接 record を 置く (HTTP 応答 検証 用 の 最小 seed)。"""

    record = PermissionRecord(
        prompt=PermissionPrompt(
            prompt_id=approval_id,
            session_id=session_id,
            tool_name=tool_name,
            arguments={"path": "rules/r1.md"},
        ),
        status=status,
    )
    broker._records[approval_id] = record
    return record


def assert_problem(response: Any, status: int, code: str) -> dict[str, Any]:
    assert response.status_code == status, response.text
    body = response.json()
    assert body["code"] == code, body
    return body


# ---------------------------------------------------------------------------
# 認証 (決定 1.27)
# ---------------------------------------------------------------------------

UNAUTHENTICATED = (
    ("get", "/api/approvals"),
    ("get", "/api/approvals/any-id"),
    ("post", "/api/approvals/any-id/approve"),
    ("post", "/api/approvals/any-id/reject"),
    ("post", "/api/approvals/resolve-pending"),
)


@pytest.mark.parametrize(("method", "path"), UNAUTHENTICATED)
def test_endpoints_require_auth(
    client: tuple[TestClient, PermissionBrokerFacade], method: str, path: str
) -> None:
    http, _broker = client
    response = http.request(method, path)
    assert response.status_code == 401
    assert response.json()["code"] == "unknown_error.unauthenticated"


def test_invalid_credentials_are_401(
    client: tuple[TestClient, PermissionBrokerFacade],
) -> None:
    http, _broker = client
    token = base64.b64encode(f"{USER_ID}:wrong".encode()).decode()
    response = http.get("/api/approvals", headers={"Authorization": f"Basic {token}"})
    assert response.status_code == 401


# ---------------------------------------------------------------------------
# 一覧・1 件 取得
# ---------------------------------------------------------------------------


def test_list_empty_returns_empty_approvals(
    client: tuple[TestClient, PermissionBrokerFacade],
) -> None:
    http, _broker = client
    response = http.get("/api/approvals", headers=auth_header())
    assert response.status_code == 200
    assert response.json() == {"approvals": []}


def test_list_returns_to_dict_records(
    client: tuple[TestClient, PermissionBrokerFacade],
) -> None:
    http, broker = client
    seed(broker, "ap-1", tool_name="write_rule")
    seed(broker, "ap-2", tool_name="send_message", session_id="sess-api-2")

    response = http.get("/api/approvals", headers=auth_header())
    assert response.status_code == 200
    items = response.json()["approvals"]
    assert [item["approval_id"] for item in items] == ["ap-1", "ap-2"]
    assert set(items[0]) == TO_DICT_KEYS
    assert items[0]["tool_name"] == "write_rule"
    assert items[0]["status"] == "pending"


def test_list_filters_by_status(
    client: tuple[TestClient, PermissionBrokerFacade],
) -> None:
    http, broker = client
    seed(broker, "ap-pending")
    seed(broker, "ap-rejected", status="rejected")

    pending = http.get("/api/approvals?status=pending", headers=auth_header())
    assert response_ids(pending) == ["ap-pending"]
    rejected = http.get("/api/approvals?status=rejected", headers=auth_header())
    assert response_ids(rejected) == ["ap-rejected"]
    none = http.get("/api/approvals?status=approved", headers=auth_header())
    assert response_ids(none) == []


def response_ids(response: Any) -> list[str]:
    assert response.status_code == 200, response.text
    return [item["approval_id"] for item in response.json()["approvals"]]


def test_get_one_returns_record(
    client: tuple[TestClient, PermissionBrokerFacade],
) -> None:
    http, broker = client
    seed(broker, "ap-1", tool_name="write_rule")
    response = http.get("/api/approvals/ap-1", headers=auth_header())
    assert response.status_code == 200
    body = response.json()
    assert set(body) == TO_DICT_KEYS
    assert body["approval_id"] == "ap-1"
    assert body["status"] == "pending"


def test_get_one_unknown_is_approval_not_found(
    client: tuple[TestClient, PermissionBrokerFacade],
) -> None:
    http, _broker = client
    body = assert_problem(
        http.get("/api/approvals/does-not-exist", headers=auth_header()),
        404,
        "unknown_error.approval_not_found",
    )
    assert body["details"]["approval_id"] == "does-not-exist"


# ---------------------------------------------------------------------------
# 決着 (approve / reject)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("action", "status"), [("approve", "approved"), ("reject", "rejected")]
)
def test_resolve_marks_record_and_returns_payload(
    client: tuple[TestClient, PermissionBrokerFacade], action: str, status: str
) -> None:
    http, broker = client
    seed(broker, "ap-1")
    response = http.post(f"/api/approvals/ap-1/{action}", headers=auth_header())
    assert response.status_code == 200, response.text
    body = response.json()
    assert set(body) == TO_DICT_KEYS
    assert body["status"] == status
    assert body["decided_by"] == "family"
    assert body["resolved_at"] is not None
    assert broker._records["ap-1"].status == status


def test_approve_accepts_body_without_feedback(
    client: tuple[TestClient, PermissionBrokerFacade],
) -> None:
    http, broker = client
    seed(broker, "ap-1")
    response = http.post("/api/approvals/ap-1/approve", json={}, headers=auth_header())
    assert response.status_code == 200, response.text
    assert response.json()["status"] == "approved"


def test_reject_records_feedback(
    client: tuple[TestClient, PermissionBrokerFacade],
) -> None:
    http, broker = client
    seed(broker, "ap-1")
    response = http.post(
        "/api/approvals/ap-1/reject",
        json={"feedback": "external は 禁止"},
        headers=auth_header(),
    )
    assert response.status_code == 200, response.text
    assert response.json()["feedback"] == "external は 禁止"


def test_reject_without_feedback_uses_broker_default(
    client: tuple[TestClient, PermissionBrokerFacade],
) -> None:
    http, broker = client
    seed(broker, "ap-1")
    response = http.post("/api/approvals/ap-1/reject", headers=auth_header())
    assert response.status_code == 200, response.text
    assert response.json()["feedback"] == DENY_FEEDBACK_REJECTED


def test_resolve_rejects_extra_fields(
    client: tuple[TestClient, PermissionBrokerFacade],
) -> None:
    http, broker = client
    seed(broker, "ap-1")
    body = assert_problem(
        http.post(
            "/api/approvals/ap-1/approve",
            json={"decided_by": "attacker"},
            headers=auth_header(),
        ),
        400,
        "unknown_error.invalid_request",
    )
    (error,) = body["details"]["errors"]
    assert error["type"] == "extra_forbidden"
    assert broker._records["ap-1"].status == "pending"


def test_resolve_malformed_json_is_invalid_request(
    client: tuple[TestClient, PermissionBrokerFacade],
) -> None:
    http, broker = client
    seed(broker, "ap-1")
    response = assert_problem(
        http.post(
            "/api/approvals/ap-1/approve",
            content=b"{",
            headers={**auth_header(), "Content-Type": "application/json"},
        ),
        400,
        "unknown_error.invalid_request",
    )
    assert response["details"]["errors"]
    assert broker._records["ap-1"].status == "pending"


@pytest.mark.parametrize("action", ["approve", "reject"])
def test_resolve_unknown_is_approval_not_found(
    client: tuple[TestClient, PermissionBrokerFacade], action: str
) -> None:
    http, _broker = client
    assert_problem(
        http.post(f"/api/approvals/does-not-exist/{action}", headers=auth_header()),
        404,
        "unknown_error.approval_not_found",
    )


@pytest.mark.parametrize("action", ["approve", "reject"])
def test_resolve_twice_is_approval_not_resolvable(
    client: tuple[TestClient, PermissionBrokerFacade], action: str
) -> None:
    http, broker = client
    seed(broker, "ap-1")
    assert (
        http.post(f"/api/approvals/ap-1/{action}", headers=auth_header()).status_code
        == 200
    )
    body = assert_problem(
        http.post(f"/api/approvals/ap-1/{action}", headers=auth_header()),
        409,
        "unknown_error.approval_not_resolvable",
    )
    assert body["details"]["approval_id"] == "ap-1"


def test_resolve_cancelled_is_permission_stale(
    client: tuple[TestClient, PermissionBrokerFacade],
) -> None:
    http, broker = client
    seed(broker, "ap-1", status="cancelled")
    assert_problem(
        http.post("/api/approvals/ap-1/approve", headers=auth_header()),
        503,
        "agent_error.permission_stale",
    )


# ---------------------------------------------------------------------------
# 一括決着 (resolve-pending)
# ---------------------------------------------------------------------------


def test_resolve_pending_approves_all_pending(
    client: tuple[TestClient, PermissionBrokerFacade],
) -> None:
    http, broker = client
    seed(broker, "ap-1")
    seed(broker, "ap-2")
    seed(broker, "ap-done", status="rejected")

    response = http.post(
        "/api/approvals/resolve-pending", json={"approved": True}, headers=auth_header()
    )
    assert response.status_code == 200, response.text
    resolved = response.json()["resolved"]
    assert {item["approval_id"] for item in resolved} == {"ap-1", "ap-2"}
    assert all(item["status"] == "approved" for item in resolved)
    assert all(item["decided_by"] == "policy" for item in resolved)
    assert broker._records["ap-done"].status == "rejected"
    assert http.get("/api/approvals?status=pending", headers=auth_header()).json() == {
        "approvals": []
    }


def test_resolve_pending_with_empty_pending_is_ok(
    client: tuple[TestClient, PermissionBrokerFacade],
) -> None:
    http, _broker = client
    response = http.post(
        "/api/approvals/resolve-pending",
        json={"approved": False},
        headers=auth_header(),
    )
    assert response.status_code == 200, response.text
    assert response.json() == {"resolved": []}


def test_resolve_pending_requires_approved(
    client: tuple[TestClient, PermissionBrokerFacade],
) -> None:
    http, _broker = client
    assert_problem(
        http.post("/api/approvals/resolve-pending", json={}, headers=auth_header()),
        400,
        "unknown_error.invalid_request",
    )


def test_resolve_pending_rejects_extra_fields(
    client: tuple[TestClient, PermissionBrokerFacade],
) -> None:
    http, broker = client
    seed(broker, "ap-1")
    assert_problem(
        http.post(
            "/api/approvals/resolve-pending",
            json={"approved": True, "feedback": "x"},
            headers=auth_header(),
        ),
        400,
        "unknown_error.invalid_request",
    )
    assert broker._records["ap-1"].status == "pending"
