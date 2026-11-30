"""ChatService の messages / conversations 永続化と起動時復元 (contract 決定 4.3)。

完走 turn のメッセージが DB に残り、リネーム/削除が行へ反映され、別
ChatService で rehydrate() するとスレッド一覧・会話本文・canonical turn id が
復元される。fork で複製したメッセージも source=fork で残る。
"""

from __future__ import annotations

import asyncio
import json
import sqlite3
from collections.abc import Sequence
from typing import Any

import pytest

from app.agent.events import AgentEvent, AgentEventType
from app.agent.provider import ProviderHealth, SessionRequest
from app.agent.runtime import AgentRuntime
from app.config import Settings
from app.db.database import init_database
from app.services.audit import ConversationTurn
from app.services.chat import ChatService
from app.services.conversation_store import ConversationStore

MODEL = "gemma4:e2b"


def _settings() -> Settings:
    return Settings(model=MODEL, provider="ollama")


class PersistSession:
    def __init__(self, session_id: str) -> None:
        self.session_id = session_id
        self.model = MODEL

    async def stream(self, prompt: str) -> Any:
        yield AgentEvent(type=AgentEventType.DELTA, text="了解")
        yield AgentEvent(type=AgentEventType.SESSION_IDLE)

    async def abort(self) -> None:
        return None


class PersistProvider:
    """1 会話 1 応答の fake provider (turn ごとに同じ delta + idle を返す)."""

    def __init__(self) -> None:
        self.sessions: dict[str, PersistSession] = {}

    async def start(self) -> None:
        return None

    async def stop(self) -> None:
        self.sessions.clear()

    async def create_session(self, request: SessionRequest) -> PersistSession:
        session = PersistSession(f"session-{len(self.sessions) + 1}")
        self.sessions[session.session_id] = session
        return session

    async def close_session(self, session_id: str) -> None:
        self.sessions.pop(session_id, None)

    async def interrupt_session(self, session_id: str) -> None:
        return None

    async def session_ids(self) -> Sequence[str]:
        return list(self.sessions)

    async def list_models(self) -> Sequence[str]:
        return [MODEL]

    async def health_check(self) -> ProviderHealth:
        return ProviderHealth(
            ready=True, provider="fake", model=MODEL, sessions=len(self.sessions)
        )


@pytest.fixture
def db_path(tmp_path):
    path = tmp_path / "household.db"
    init_database(path).close()
    return str(path)


async def _make_service(db_path: str) -> ChatService:
    settings = _settings()
    runtime = AgentRuntime(settings, provider=PersistProvider())
    service = ChatService(
        runtime=runtime,
        settings=settings,
        conversation_store=ConversationStore(db_path),
    )
    await service._runtime.start()
    return service


async def _complete_turn(
    service: ChatService, thread_id: str, text: str
) -> ConversationTurn:
    started = await service.post_turn(thread_id, text)
    pump = service._active_pumps.get(thread_id)
    assert pump is not None
    await asyncio.wait_for(pump, timeout=60)
    ledger = service._logs.get_turn(started["turn_id"])
    assert ledger is not None
    return ledger


def _fetch(db_path: str, sql: str, params: tuple = ()) -> list[tuple]:
    conn = sqlite3.connect(db_path)
    try:
        return conn.execute(sql, params).fetchall()
    finally:
        conn.close()


def _snapshot_messages(
    service: ChatService, thread_id: str
) -> list[tuple[int, str, str]]:
    return [
        (m["seq"], m["role"], m["text"]) for m in service._messages.get(thread_id, [])
    ]


def test_completed_turn_persists_rows(db_path: str) -> None:
    async def scenario() -> tuple[str, str]:
        service = await _make_service(db_path)
        thread = await service.create_thread(title="相談")
        ledger = await _complete_turn(service, thread.thread_id, "おふろの相談")
        return thread.thread_id, ledger.turn_id

    thread_id, turn_id = asyncio.run(scenario())

    conversations = _fetch(
        db_path, "SELECT id, title FROM conversations ORDER BY rowid"
    )
    assert conversations == [(thread_id, "相談")]

    rows = _fetch(
        db_path,
        "SELECT id, role, content, metadata_json FROM messages ORDER BY rowid",
    )
    assert len(rows) == 2
    user = next(row for row in rows if row[1] == "user")
    assistant = next(row for row in rows if row[1] == "assistant")
    assert user[0] == f"{turn_id}:user"
    assert user[2] == "おふろの相談"
    user_meta = json.loads(user[3])
    assert user_meta["source"] == "chat"
    assert user_meta["turn_id"] == turn_id
    assert user_meta["stop_reason"] == "end_turn"
    assert user_meta["terminal_at"]
    assert assistant[0] == f"{thread_id}:m2"  # user 行が m1 を先に採番
    assert assistant[2] == "了解"
    assert json.loads(assistant[3])["turn_id"] == turn_id


def test_rename_close_and_delete_reflect_rows(db_path: str) -> None:
    async def scenario() -> str:
        service = await _make_service(db_path)
        thread = await service.create_thread(title="相談")
        await _complete_turn(service, thread.thread_id, "おふろの相談")
        service.rename_thread(thread.thread_id, "入浴の相談")
        await service.close_thread(thread.thread_id)
        return thread.thread_id

    thread_id = asyncio.run(scenario())

    def titles() -> list[tuple[str, str]]:
        return _fetch(db_path, "SELECT id, title FROM conversations")

    assert titles() == [(thread_id, "入浴の相談")]
    assert _fetch(db_path, "SELECT COUNT(*) FROM messages")[0][0] == 2

    async def delete_scenario() -> None:
        service = await _make_service(db_path)
        service.rehydrate()
        await service.delete_thread(thread_id)

    asyncio.run(delete_scenario())

    assert titles() == []
    assert _fetch(db_path, "SELECT COUNT(*) FROM messages")[0][0] == 0


def test_rehydrate_restores_messages_and_turn_continuity(db_path: str) -> None:
    async def first_life() -> tuple[str, list[tuple[int, str, str]], dict[str, Any]]:
        service = await _make_service(db_path)
        thread = await service.create_thread(title="相談")
        await _complete_turn(service, thread.thread_id, "おふろの相談")
        expected = {
            "title": thread.title,
            "model": thread.model,
            "created_at": thread.created_at,
        }
        return thread.thread_id, _snapshot_messages(service, thread.thread_id), expected

    thread_id, before, expected = asyncio.run(first_life())

    async def second_life() -> None:
        service = await _make_service(db_path)
        assert service.rehydrate() == 1
        threads = service.threads()
        assert [t.thread_id for t in threads] == [thread_id]
        restored = threads[0]
        assert restored.title == expected["title"]
        assert restored.model == expected["model"]
        assert restored.created_at == expected["created_at"]
        assert restored.session_id is None
        assert restored.closed_at is None
        assert _snapshot_messages(service, thread_id) == before
        # 復元した turn の次の canonical id が途切れない
        assert service._logs.next_turn_id(thread_id) == f"{thread_id}:t1"

        ledger = await _complete_turn(service, thread_id, "ゴミ出しも")
        assert ledger.turn_id == f"{thread_id}:t1"
        assert ledger.session_id  # lazy session reopen
        assert _snapshot_messages(service, thread_id) == [
            *before,
            (3, "user", "ゴミ出しも"),
            (4, "assistant", "了解"),
        ]

    asyncio.run(second_life())

    rows = _fetch(
        db_path,
        "SELECT metadata_json FROM messages WHERE conversation_id = ? ORDER BY rowid",
        (thread_id,),
    )
    turn_ids = [json.loads(meta)["turn_id"] for (meta,) in rows]
    assert turn_ids.count(f"{thread_id}:t0") == 2
    assert turn_ids.count(f"{thread_id}:t1") == 2


def test_rehydrate_replays_transcript_frames(db_path: str) -> None:
    async def first_life() -> tuple[str, list[dict[str, Any]]]:
        service = await _make_service(db_path)
        thread = await service.create_thread(title="相談")
        await _complete_turn(service, thread.thread_id, "おふろの相談")
        return thread.thread_id, service.frames(thread.thread_id, after_seq=0)

    thread_id, live_frames = asyncio.run(first_life())

    async def second_life() -> list[dict[str, Any]]:
        service = await _make_service(db_path)
        assert service.rehydrate() == 1
        return service.frames(thread_id, after_seq=0)

    restored_frames = asyncio.run(second_life())
    assert restored_frames, "再起動後に frame replay が空では transcript が描画できない"

    def by_type(event_type: str) -> list[dict[str, Any]]:
        return [f for f in restored_frames if f["event_type"] == event_type]

    started = by_type("agent_run_started")
    completed = by_type("message_complete")
    finished = by_type("run_finished")
    assert len(started) == len(completed) == len(finished) == 1
    assert started[0]["turn_id"] == f"{thread_id}:t0"
    assert started[0]["payload"]["input_preview"] == "おふろの相談"
    assert completed[0]["payload"]["text"] == "了解"
    # frontend の frame 正規化は text_preview を読むため、復元 frame でも両_key を保つ
    assert completed[0]["payload"]["text_preview"] == "了解"
    assert completed[0]["payload"]["message_id"] == f"{thread_id}:m2"
    assert finished[0]["payload"]["stop_reason"] == "end_turn"

    seqs = [f["seq"] for f in restored_frames]
    assert seqs == sorted(seqs) and len(set(seqs)) == len(seqs)
    terminal_types = ("agent_run_started", "message_complete", "run_finished")
    assert {
        e: sum(1 for f in live_frames if f["event_type"] == e) for e in terminal_types
    } == {e: 1 for e in terminal_types}


def test_fork_copies_persist_and_rehydrate(db_path: str) -> None:
    async def scenario() -> str:
        service = await _make_service(db_path)
        thread = await service.create_thread(title="相談")
        await _complete_turn(service, thread.thread_id, "おふろの相談")
        forked = await service.fork_thread(thread.thread_id, title="分岐")
        return forked.thread_id

    forked_id = asyncio.run(scenario())

    rows = _fetch(
        db_path,
        "SELECT id, role, metadata_json FROM messages WHERE conversation_id = ?"
        " ORDER BY rowid",
        (forked_id,),
    )
    assert [row[0] for row in rows] == [f"{forked_id}:f1"]
    assert rows[0][1] == "user"
    assert json.loads(rows[0][2]) == {"source": "fork"}

    async def restart() -> None:
        service = await _make_service(db_path)
        assert service.rehydrate() == 2
        forked = service.thread(forked_id)
        assert forked.title == "分岐"
        # forked_from は conversations 列外なので復元対象外 (fork 本文は復元される)
        assert forked.forked_from is None
        assert _snapshot_messages(service, forked_id) == [(1, "user", "おふろの相談")]

    asyncio.run(restart())
