"""Chat API router (契約 §4 の Chat / session 10 endpoint) の smoke テスト。

create_app の lifespan で起動した app に対し、HTTP 層の wiring だけを検証する:
status_code・body key・認証・error mapping。pump の frame 詳細や ledger 終端は
test_chat_turn_pump.py が service 層で検証済みのため、ここでは fake provider
(Echo 1 発で end_turn) で HTTP 応答を見る。
"""

from __future__ import annotations

import asyncio
import base64
import json
import time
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
MODEL = "gemma4:e2b"


class EchoSession:
    counter = 0

    def __init__(self) -> None:
        EchoSession.counter += 1
        self.session_id = f"sess-api-echo-{EchoSession.counter}"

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
        # fake なので runtime.start() はループ非依存 (asyncio.run で起動してよい)。
        runtime = AgentRuntime(settings, provider=EchoProvider())
        asyncio.run(runtime.start())
        test_client.app.state.chat_service = ChatService(
            runtime=runtime, settings=settings
        )
        yield test_client


def create_session(client: TestClient) -> str:
    resp = client.post(
        "/api/chat/sessions", json={"title": "テスト"}, headers=auth_header()
    )
    assert resp.status_code == 201
    body = resp.json()
    assert body["title"] == "テスト"
    assert body["thread_id"]
    return str(body["thread_id"])


def wait_run_finished(client: TestClient, thread_id: str) -> list[dict[str, Any]]:
    """background pump の terminal frame 到着を max 5s 待つ."""
    deadline = time.monotonic() + 5.0
    while time.monotonic() < deadline:
        frames = client.get(
            f"/api/chat/sessions/{thread_id}/frames", headers=auth_header()
        ).json()["frames"]
        if any(frame["event_type"] == "run_finished" for frame in frames):
            return frames
        time.sleep(0.05)
    pytest.fail("run_finished frame が到着しない")


def test_chat_endpoints_reject_missing_auth(tmp_path: Path) -> None:
    with TestClient(create_app(settings_for(tmp_path))) as test_client:
        resp = test_client.get("/api/chat/sessions")
        assert resp.status_code == 401


def test_create_session_returns_thread_shape(client: TestClient) -> None:
    thread_id = create_session(client)
    resp = client.get(f"/api/chat/sessions/{thread_id}", headers=auth_header())
    assert resp.status_code == 200
    assert resp.json()["thread"]["thread_id"] == thread_id


def test_unknown_session_is_404(client: TestClient) -> None:
    resp = client.get("/api/chat/sessions/no-such", headers=auth_header())
    assert resp.status_code == 404


def test_list_sessions_includes_counts(client: TestClient) -> None:
    thread_id = create_session(client)
    resp = client.get("/api/chat/sessions", headers=auth_header())
    assert resp.status_code == 200
    sessions = resp.json()["sessions"]
    assert [session["thread_id"] for session in sessions] == [thread_id]
    session = sessions[0]
    assert session["turn_count"] == 0
    assert session["pending_approval_count"] == 0


def test_list_sessions_includes_pending_approvals_map(client: TestClient) -> None:
    """決定 3.5: thread_id → pending 数 のマップを一括で併記する。"""
    thread_id = create_session(client)
    resp = client.get("/api/chat/sessions", headers=auth_header())
    assert resp.status_code == 200
    body = resp.json()
    assert body["pending_approvals"] == {thread_id: 0}
    assert body["sessions"][0]["pending_approval_count"] == 0


def test_snapshot_augments_contract_keys(client: TestClient) -> None:
    thread_id = create_session(client)
    post = client.post(
        f"/api/chat/sessions/{thread_id}/turns",
        json={"text": "やえ"},
        headers=auth_header(),
    )
    assert post.status_code == 202
    assert post.json()["started"] is True
    assert post.json()["turn_id"]
    wait_run_finished(client, thread_id)

    snapshot = client.get(
        f"/api/chat/sessions/{thread_id}", headers=auth_header()
    ).json()
    assert snapshot["thread"]["thread_id"] == thread_id
    assert isinstance(snapshot["frames_tail"], list)
    assert snapshot["health"]["ready"] is True
    assert snapshot["pending_approvals"] == []
    roles = {message["role"] for message in snapshot["messages"]}
    assert {"user", "assistant"} <= roles
    for message in snapshot["messages"]:
        assert message["id"]
        assert isinstance(message["content"], str)


def test_frames_support_after_seq_and_truncation_flag(client: TestClient) -> None:
    thread_id = create_session(client)
    client.post(
        f"/api/chat/sessions/{thread_id}/turns",
        json={"text": "frame"},
        headers=auth_header(),
    )
    frames = wait_run_finished(client, thread_id)
    half = frames[len(frames) // 2]["seq"]
    resp = client.get(
        f"/api/chat/sessions/{thread_id}/frames",
        params={"after_seq": half},
        headers=auth_header(),
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["replay_truncated"] is False
    assert all(frame["seq"] > half for frame in body["frames"])


def test_post_turn_blank_text_is_400(client: TestClient) -> None:
    thread_id = create_session(client)
    resp = client.post(
        f"/api/chat/sessions/{thread_id}/turns",
        json={"text": "   "},
        headers=auth_header(),
    )
    assert resp.status_code == 400


def test_duplicate_client_turn_id_is_422(client: TestClient) -> None:
    """既に受理済みの turn_id を再利用すると 422 (契約 §4 conflict 判定).

    ledger は canonical `{conversation_id}:t{n}` のみ採番するため、1 発目の
    応答 turn_id をそのまま再送して衝突させる (client 独自 id は agui 接頭辞付
    限定で、不正 id は 400。400 側は別テスト)。
    """
    thread_id = create_session(client)
    first = client.post(
        f"/api/chat/sessions/{thread_id}/turns",
        json={"text": "一発目"},
        headers=auth_header(),
    )
    assert first.status_code == 202
    turn_id = first.json()["turn_id"]
    wait_run_finished(client, thread_id)
    second = client.post(
        f"/api/chat/sessions/{thread_id}/turns",
        json={"text": "二発目", "turn_id": turn_id},
        headers=auth_header(),
    )
    assert second.status_code == 422


def test_malformed_client_turn_id_is_400(client: TestClient) -> None:
    """canonical 規則外の client 発行 turn_id (agui 接頭辞なし) は 400."""
    thread_id = create_session(client)
    resp = client.post(
        f"/api/chat/sessions/{thread_id}/turns",
        json={"text": "不正 id", "turn_id": "fixed-turn-1"},
        headers=auth_header(),
    )
    assert resp.status_code == 400


def test_fork_and_rename_and_close(client: TestClient) -> None:
    thread_id = create_session(client)
    forked = client.post(
        f"/api/chat/sessions/{thread_id}/fork",
        json={"title": "分岐"},
        headers=auth_header(),
    )
    assert forked.status_code == 201
    fork_body = forked.json()
    assert fork_body["forked_from_thread_id"] == thread_id
    fork_id = fork_body["thread"]["thread_id"]
    assert fork_id != thread_id

    renamed = client.patch(
        f"/api/chat/sessions/{fork_id}",
        json={"title": "改名後"},
        headers=auth_header(),
    )
    assert renamed.status_code == 200
    assert renamed.json()["title"] == "改名後"

    closed = client.delete(f"/api/chat/sessions/{fork_id}", headers=auth_header())
    assert closed.status_code == 200
    assert closed.json()["closed_at"]

    after_close = client.post(
        f"/api/chat/sessions/{fork_id}/turns",
        json={"text": "遅れ"},
        headers=auth_header(),
    )
    assert after_close.status_code == 409


def test_interrupt_without_active_turn_is_404(client: TestClient) -> None:
    thread_id = create_session(client)
    resp = client.post(
        f"/api/chat/sessions/{thread_id}/interrupt",
        json={"reason": "client_disconnected"},
        headers=auth_header(),
    )
    assert resp.status_code == 404


def test_context_usage_endpoint(client: TestClient) -> None:
    thread_id = create_session(client)
    resp = client.get(
        f"/api/chat/sessions/{thread_id}/context-usage", headers=auth_header()
    )
    assert resp.status_code == 200
    body = resp.json()
    assert isinstance(body, dict)
    assert "session_id" in body
