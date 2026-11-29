"""決定 3.5 の history / monitor endpoint と sessions の pending_approvals 併記。

HTTP 層の wiring (status_code・body key・認証) を検証する。judgment store 本体の
挙動は service 層テストの範囲のため、ここでは endpoint が lifespan とは別に
差替えた同一 ChatService instance を参照していることだけを確認する。
"""

from __future__ import annotations

import asyncio
import base64
import json
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.agent.events import AgentEvent, AgentEventType
from app.agent.provider import ProviderHealth, SessionRequest
from app.agent.runtime import AgentRuntime
from app.api.auth import sha256_hex
from app.config import DEFAULT_API_CORS_ORIGINS, Settings
from app.main import create_app
from app.services.chat import ChatService

USER_ID = "parent-a"
PASSWORD = "household-test-password"


class EchoSession:
    counter = 0

    def __init__(self) -> None:
        EchoSession.counter += 1
        self.session_id = f"sess-history-echo-{EchoSession.counter}"

    async def stream(self, prompt: str) -> AsyncIterator[AgentEvent]:
        yield AgentEvent(type=AgentEventType.DELTA, text=f"Echo:{prompt}")
        yield AgentEvent(type=AgentEventType.SESSION_IDLE)

    async def abort(self) -> None:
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

    async def create_session(self, request: SessionRequest) -> EchoSession:
        return EchoSession()

    async def close_session(self, session_id: str) -> None:
        return None

    async def interrupt_session(self, session_id: str) -> None:
        return None

    async def session_ids(self):
        return []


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
    token = base64.b64encode(f"{USER_ID}:{PASSWORD}".encode()).decode()
    return {"Authorization": f"Basic {token}"}


@pytest.fixture()
def client(tmp_path: Path) -> Iterator[TestClient]:
    settings = settings_for(tmp_path)
    app = create_app(settings)
    with TestClient(app) as test_client:
        # lifespan の実 ChatService は ollama へ繋げないため fake backed に差替。
        runtime = AgentRuntime(settings, provider=EchoProvider())
        asyncio.run(runtime.start())
        test_client.app.state.chat_service = ChatService(
            runtime=runtime, settings=settings
        )
        yield test_client


# ---------------------------------------------------------------------------
# GET /api/history/judgments
# ---------------------------------------------------------------------------


def test_list_judgments_empty_and_query_keys_accepted(client: TestClient) -> None:
    for params in (None, {"thread": "t-1"}, {"thread_id": "t-1"}):
        resp = client.get(
            "/api/history/judgments", params=params, headers=auth_header()
        )
        assert resp.status_code == 200
        assert resp.json() == {"judgments": []}


# ---------------------------------------------------------------------------
# POST /api/judgments
# ---------------------------------------------------------------------------


def test_create_judgment_explicit_id_then_listed(client: TestClient) -> None:
    body = {
        "judgment_id": "jgm-0100",
        "kind": "safety",
        "decision": "allow",
        "notes": "テスト記録",
    }
    resp = client.post("/api/judgments", json=body, headers=auth_header())
    assert resp.status_code == 201
    created = resp.json()
    assert created["judgment_id"] == "jgm-0100"
    assert created["kind"] == "safety"
    assert created["decision"] == "allow"

    listing = client.get("/api/history/judgments", headers=auth_header()).json()
    assert [j["judgment_id"] for j in listing["judgments"]] == ["jgm-0100"]

    # turn 機構と同じ JudgmentStore instance を共有している
    assert client.app.state.chat_service.judgments.get("jgm-0100") is not None


def test_create_judgment_auto_assigns_id(client: TestClient) -> None:
    resp = client.post(
        "/api/judgments",
        json={"kind": "routing", "decision": "route"},
        headers=auth_header(),
    )
    assert resp.status_code == 201
    assert resp.json()["judgment_id"] == "jgm-0001"


def test_create_judgment_requires_kind_is_400(client: TestClient) -> None:
    """body 検証失敗は ProblemEmitter 既定の 400 (chat turn と同じ慣習)。"""
    resp = client.post(
        "/api/judgments", json={"decision": "allow"}, headers=auth_header()
    )
    assert resp.status_code == 400


# ---------------------------------------------------------------------------
# 認証
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("GET", "/api/history/judgments"),
        ("POST", "/api/judgments"),
        ("GET", "/api/monitor/health"),
    ],
)
def test_endpoints_reject_missing_auth(tmp_path: Path, method: str, path: str) -> None:
    with TestClient(create_app(settings_for(tmp_path))) as test_client:
        assert test_client.request(method, path).status_code == 401


# ---------------------------------------------------------------------------
# GET /api/monitor/health
# ---------------------------------------------------------------------------


def test_monitor_health_shape(client: TestClient) -> None:
    resp = client.get("/api/monitor/health", headers=auth_header())
    assert resp.status_code == 200
    body = resp.json()
    assert body["healthy"] is True
    assert body["hub"]["subscribers"] == 0
    assert isinstance(body["hub"]["replay_limit"], int)
    assert body["hub"]["replay_limit"] > 0
