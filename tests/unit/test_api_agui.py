"""AG-UI bridge router (決定 3.4) の HTTP テスト。

SSE wire は monitor frame パススルス (event 名 = frame event_type) +
approval_requested 直後の interrupt 疑似イベント。pump 詳細は
test_chat_turn_pump.py が service 層で検証済みのため、ここでは fake provider
(Echo 1 発で end_turn) で HTTP / SSE の wiring を検証する。
"""

from __future__ import annotations

import asyncio
import base64
import json
from collections.abc import AsyncIterator, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.agent.events import AgentEvent, AgentEventType
from app.agent.provider import ProviderHealth, SessionRequest
from app.agent.runtime import AgentRuntime
from app.api import agui
from app.api.agui import _interrupt_event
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
        self.session_id = f"sess-agui-echo-{EchoSession.counter}"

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


@contextmanager
def _client_for(tmp_path: Path, **overrides: Any) -> Iterator[TestClient]:
    settings = settings_for(tmp_path, **overrides)
    app = create_app(settings)
    with TestClient(app) as test_client:
        # lifespan の実 ChatService は ollama へ繋げないため fake backed に差替。
        runtime = AgentRuntime(settings, provider=EchoProvider())
        asyncio.run(runtime.start())
        test_client.app.state.chat_service = ChatService(
            runtime=runtime, settings=settings
        )
        yield test_client


@pytest.fixture()
def client(tmp_path: Path) -> Iterator[TestClient]:
    with _client_for(tmp_path) as test_client:
        yield test_client


def create_session(client: TestClient) -> str:
    resp = client.post(
        "/api/chat/sessions", json={"title": "テスト"}, headers=auth_header()
    )
    assert resp.status_code == 201
    return str(resp.json()["thread_id"])


def run_turn(client: TestClient, thread_id: str, text: str = "こんにちは") -> None:
    resp = client.post(
        "/api/agui/run",
        json={"threadId": thread_id, "forwardedProps": {"text": text}},
        headers=auth_header(),
    )
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("text/event-stream")


def parse_sse(text: str) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    for block in text.strip().split("\n\n"):
        item: dict[str, Any] = {}
        for line in block.split("\n"):
            if line.startswith("id: "):
                item["id"] = line[4:]
            elif line.startswith("event: "):
                item["event"] = line[7:]
            elif line.startswith("data: "):
                item["data"] = json.loads(line[6:])
        events.append(item)
    return events


# ---------------------------------------------------------------------------
# 認証
# ---------------------------------------------------------------------------


def test_endpoints_require_basic_auth(client: TestClient) -> None:
    assert client.get("/api/agui/capabilities").status_code == 401
    assert client.get("/api/agui/run?thread_id=x").status_code == 401
    assert client.post("/api/agui/sessions/x/interrupt", json={}).status_code == 401


# ---------------------------------------------------------------------------
# capabilities
# ---------------------------------------------------------------------------


def test_capabilities_empty_when_tools_disabled(tmp_path: Path) -> None:
    # 両 switch を切ると tool なし (_rule_tool_names() == ())
    with _client_for(
        tmp_path, agent_rule_tools=False, demo_rule_tools=False
    ) as empty_client:
        resp = empty_client.get("/api/agui/capabilities", headers=auth_header())
        assert resp.status_code == 200
        assert resp.json() == {"tools": []}


def test_capabilities_lists_tools(client: TestClient) -> None:
    resp = client.get("/api/agui/capabilities", headers=auth_header())
    assert resp.status_code == 200
    tools = resp.json()["tools"]
    assert tools
    for tool in tools:
        assert set(tool) == {"approval_mode", "description", "name", "parameters"}
    assert len({tool["name"] for tool in tools}) == len(tools)


# ---------------------------------------------------------------------------
# POST /api/agui/run
# ---------------------------------------------------------------------------


def test_post_run_streams_frames_to_terminal(client: TestClient) -> None:
    thread_id = create_session(client)
    events = parse_sse(
        client.post(
            "/api/agui/run",
            json={"threadId": thread_id, "forwardedProps": {"text": "やあ"}},
            headers=auth_header(),
        ).text
    )
    names = [event["event"] for event in events]
    assert names == sorted(names, key=names.index)  # 順序は崩れない
    assert names[0] == "agent_run_started"
    assert "assistant_text_delta" in names
    assert "message_complete" in names
    assert names[-1] == "run_finished"
    # frame event 名でそのまま流れ、AG-UI 名への翻訳はない
    assert "interrupt" not in names
    first = events[0]["data"]
    assert first["turn_id"] == f"{thread_id}:t0"
    assert first["payload"]["text"] == "やあ"
    finished = events[-1]["data"]
    assert finished["turn_id"] == first["turn_id"]
    seqs = [int(event["id"]) for event in events if "id" in event]
    assert seqs == sorted(seqs)
    # join key: message_id は thread 基準
    assert finished["payload"]["message_id"].startswith(f"{thread_id}:m")


def test_post_run_unknown_thread_is_problem(client: TestClient) -> None:
    resp = client.post(
        "/api/agui/run",
        json={"threadId": "ghost", "forwardedProps": {"text": "x"}},
        headers=auth_header(),
    )
    assert resp.status_code == 404
    assert resp.json()["code"] == "unknown_error.thread_not_found"


def test_post_run_without_text_is_400(client: TestClient) -> None:
    thread_id = create_session(client)
    resp = client.post(
        "/api/agui/run",
        json={"threadId": thread_id, "forwardedProps": {}},
        headers=auth_header(),
    )
    assert resp.status_code == 400


# ---------------------------------------------------------------------------
# GET /api/agui/run (continuation)
# ---------------------------------------------------------------------------


def test_get_run_continuation_replays_to_terminal(client: TestClient) -> None:
    thread_id = create_session(client)
    run_turn(client, thread_id)
    resp = client.get(
        f"/api/agui/run?thread_id={thread_id}&after_seq=0", headers=auth_header()
    )
    assert resp.status_code == 200
    events = parse_sse(resp.text)
    # session_created は turn 開始前の frame ですべての replay 先頭に現れる
    assert events[0]["event"] == "session_created"
    assert any(event["event"] == "agent_run_started" for event in events)
    assert events[-1]["event"] == "run_finished"
    # reducer が読む frame 形がそのまま乗っている
    assert events[-1]["data"]["payload"]["session_id"]


# ---------------------------------------------------------------------------
# resume
# ---------------------------------------------------------------------------


def test_post_run_resume_resolves_then_continues(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    thread_id = create_session(client)
    run_turn(client, thread_id)  # 1 ターン完了済み (continuation の replay 用)

    service = client.app.state.chat_service
    calls: list[dict[str, Any]] = []

    async def fake_resolve(
        approval_id: str,
        *,
        approved: bool,
        decided_by: str = "family",
        feedback: str | None = None,
    ) -> dict[str, Any]:
        calls.append(
            {
                "approval_id": approval_id,
                "approved": approved,
                "decided_by": decided_by,
                "feedback": feedback,
            }
        )
        return {"approval_id": approval_id}

    monkeypatch.setattr(service, "resolve_approval", fake_resolve)

    resp = client.post(
        "/api/agui/run",
        json={
            "threadId": thread_id,
            "forwardedProps": {"after_seq": 0},
            "resume": [
                {
                    "interruptId": "approval-1",
                    "status": "resolved",
                    "payload": {"approved": True},
                },
                {
                    "interruptId": "approval-2",
                    "status": "cancelled",
                },
            ],
        },
        headers=auth_header(),
    )
    assert resp.status_code == 200
    events = parse_sse(resp.text)
    assert events[-1]["event"] == "run_finished"
    assert calls == [
        {
            "approval_id": "approval-1",
            "approved": True,
            "decided_by": "family",
            "feedback": None,
        },
        {
            "approval_id": "approval-2",
            "approved": False,
            "decided_by": "family",
            "feedback": "キャンセルによる拒否",
        },
    ]


def test_interrupt_event_wire_shape() -> None:
    frame = {
        "seq": 9,
        "event_type": "approval_requested",
        "payload": {
            "approval": {
                "approval_id": "approval-7",
                "session_id": "sess-1",
                "tool_name": "apply_rule",
                "tool_call_id": "thread-1:t1:tool:1",
                "reason": "ルール変更の承認が必要です",
                "expires_at": "2026-12-01T00:00:00+09:00",
            }
        },
    }
    raw = _interrupt_event(frame, "thread-1")
    assert raw is not None
    parsed = parse_sse(raw)
    assert len(parsed) == 1
    assert parsed[0]["event"] == "interrupt"
    assert "id" not in parsed[0]
    interrupt = parsed[0]["data"]["interrupt"]
    assert interrupt["id"] == "approval-7"
    assert interrupt["reason"] == "awaiting_human_approval"
    assert interrupt["tool_call_id"] == "thread-1:t1:tool:1"
    assert interrupt["message"] == "ルール変更の承認が必要です"
    assert interrupt["expires_at"] == "2026-12-01T00:00:00+09:00"
    assert interrupt["response_schema"]["properties"]["approved"] == {"type": "boolean"}
    assert interrupt["metadata"] == {
        "thread_id": "thread-1",
        "session_id": "sess-1",
        "tool_name": "apply_rule",
        "expires_at": "2026-12-01T00:00:00+09:00",
    }


def test_interrupt_event_requires_approval_dict() -> None:
    assert (
        _interrupt_event({"event_type": "approval_requested", "payload": {}}, "t")
        is None
    )


# ---------------------------------------------------------------------------
# events (monitor stream)
# ---------------------------------------------------------------------------


def test_events_limit_caps_frames(client: TestClient) -> None:
    thread_id = create_session(client)
    run_turn(client, thread_id)
    resp = client.get(
        f"/api/agui/sessions/{thread_id}/events?after_seq=0&limit=3",
        headers=auth_header(),
    )
    assert resp.status_code == 200
    events = parse_sse(resp.text)
    assert [event["event"] for event in events] == [
        "session_created",
        "agent_run_started",
        "assistant_text_delta",
    ]


# ---------------------------------------------------------------------------
# events queue
# ---------------------------------------------------------------------------


def test_queue_events_returns_queued(client: TestClient) -> None:
    thread_id = create_session(client)
    resp = client.post(
        f"/api/agui/sessions/{thread_id}/events",
        json={"turns": [{"text": "1 つ目"}, {"text": "2 つ目"}]},
        headers=auth_header(),
    )
    assert resp.status_code == 202
    queued = resp.json()["queued"]
    assert [item["turn_id"] for item in queued] == [
        f"{thread_id}:t0",
        f"{thread_id}:t1",
    ]
    assert all(isinstance(item["seq"], int) for item in queued)


def test_queue_events_timeout_is_429(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    thread_id = create_session(client)
    service = client.app.state.chat_service
    monkeypatch.setattr(agui, "QUEUE_WAIT_TIMEOUT_SECONDS", 0.0)
    monkeypatch.setattr(service, "active_turn_id", lambda tid: f"{tid}:t9")
    resp = client.post(
        f"/api/agui/sessions/{thread_id}/events",
        json={"turns": [{"text": "待つ"}]},
        headers=auth_header(),
    )
    assert resp.status_code == 429
    assert resp.json()["code"] == "unknown_error.concurrency_limit"


# ---------------------------------------------------------------------------
# §4 aliases
# ---------------------------------------------------------------------------


def test_interrupt_alias_idle_is_404(client: TestClient) -> None:
    thread_id = create_session(client)
    resp = client.post(
        f"/api/agui/sessions/{thread_id}/interrupt",
        json={"reason": "user_stop"},
        headers=auth_header(),
    )
    assert resp.status_code == 404
    assert resp.json()["code"] == "unknown_error.no_active_turn"


def test_rename_alias_returns_thread(client: TestClient) -> None:
    thread_id = create_session(client)
    resp = client.patch(
        f"/api/agui/sessions/{thread_id}/events/session",
        json={"title": "新しい題名"},
        headers=auth_header(),
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["thread_id"] == thread_id
    assert body["title"] == "新しい題名"


def test_fork_alias_returns_forked_thread(client: TestClient) -> None:
    thread_id = create_session(client)
    resp = client.post(
        f"/api/agui/sessions/{thread_id}/events/fork",
        json={"title": "fork 先"},
        headers=auth_header(),
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["forked_from_thread_id"] == thread_id
    assert body["thread"]["title"] == "fork 先"
    assert body["thread"]["thread_id"] != thread_id
