"""ChatService turn pump (_start_turn / _pump_turn) の振る舞い (contract §3/§4/§7.1).

post_turn は ledger を queued → started にし AGENT_RUN_STARTED frame を払って
202 で戻る。runtime stream の消費と terminal (MESSAGE_COMPLETE / ERROR /
RUN_FINISHED) は background pump が担い、ledger を terminal 化して active を
掃除する。busy / closed / 空 text は契約通りの exception で断る。
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncIterator, Sequence
from datetime import timedelta
from typing import Any

import pytest

from app.agent.events import AgentEvent, AgentEventType
from app.agent.permissions import PermissionPrompt
from app.agent.provider import ProviderHealth, SessionRequest
from app.agent.runtime import AgentRuntime
from app.clock import tokyo_now
from app.config import Settings
from app.services.chat import ChatService
from app.services.exceptions import (
    InvalidRequestError,
    ThreadClosedError,
    TurnIdConflictError,
    TurnInProgressError,
)

MODEL = "gemma4:e2b"
BLOCK = "BLOCK"


def _settings(**overrides: Any) -> Settings:
    values: dict[str, Any] = {"model": MODEL, "provider": "ollama"}
    values.update(overrides)
    return Settings(**values)


class PumpSession:
    """stream(prompt) で AgentEvent を流す fake session.

    events の要素が BLOCK 文字列なら release() まで待つ (cancel / timeout
    経路を検証するため)。
    """

    def __init__(self, session_id: str, events: Sequence[Any]) -> None:
        self.session_id = session_id
        self.model = MODEL
        self.events = list(events)
        self.prompts: list[str] = []
        self._release = asyncio.Event()

    def release(self) -> None:
        self._release.set()

    async def stream(self, prompt: str) -> AsyncIterator[AgentEvent]:
        self.prompts.append(prompt)
        for event in self.events:
            if event == BLOCK:
                await self._release.wait()
                continue
            yield event

    async def abort(self) -> None:
        self.release()

    async def send(self, prompt: str) -> None:  # pragma: no cover
        raise NotImplementedError

    async def snapshot(self) -> dict[str, Any]:  # pragma: no cover
        return {}


class PumpProvider:
    """注入用 fake provider. events を session に渡して stream 可能にする."""

    def __init__(self, events: Sequence[Any]) -> None:
        self.events = list(events)
        self.sessions: dict[str, PumpSession] = {}
        self.interrupts: list[str] = []
        self.requests: list[SessionRequest] = []

    async def start(self) -> None:
        return None

    async def stop(self) -> None:
        self.sessions.clear()

    async def create_session(self, request: SessionRequest) -> PumpSession:
        self.requests.append(request)
        session = PumpSession(f"session-{len(self.sessions) + 1}", self.events)
        self.sessions[session.session_id] = session
        return session

    async def close_session(self, session_id: str) -> None:
        self.sessions.pop(session_id, None)

    async def interrupt_session(self, session_id: str) -> None:
        self.interrupts.append(session_id)
        session = self.sessions.get(session_id)
        if session is not None:
            session.release()

    async def session_ids(self) -> Sequence[str]:
        return list(self.sessions)

    async def list_models(self) -> Sequence[str]:
        return [MODEL]

    async def health_check(self) -> ProviderHealth:
        return ProviderHealth(
            ready=True,
            provider="fake",
            model=MODEL,
            sessions=len(self.sessions),
            detail="fake provider",
        )


async def _service_with(
    events: Sequence[Any], **setting_overrides: Any
) -> tuple[ChatService, PumpProvider]:
    settings = _settings(**setting_overrides)
    provider = PumpProvider(events)
    runtime = AgentRuntime(settings, provider=provider)
    service = ChatService(runtime=runtime, settings=settings)
    await service._runtime.start()
    return service, provider


def _frame_types(service: ChatService, thread_id: str) -> list[str]:
    return [frame_item["event_type"] for frame_item in service.frames(thread_id)]


def _permission_events() -> list[AgentEvent]:
    return [
        AgentEvent(type=AgentEventType.PERMISSION_REQUEST, tool_name="propose_rule"),
        AgentEvent(type=AgentEventType.SESSION_IDLE),
    ]


async def _finish_pump(service: ChatService, thread_id: str) -> None:
    task = service._active_pumps.get(thread_id)
    assert task is not None
    await asyncio.wait_for(task, timeout=60)


async def test_post_turn_streams_frames_and_completes_ledger() -> None:
    service, _ = await _service_with(
        [
            AgentEvent(type=AgentEventType.DELTA, text="こんにちは"),
            AgentEvent(type=AgentEventType.DELTA, text="家族"),
            AgentEvent(type=AgentEventType.SESSION_IDLE),
        ]
    )
    thread = await service.create_thread(title="相談")

    started = await service.post_turn(thread.thread_id, "おふろの相談")
    assert started["event_type"] == "agent_run_started"
    turn_id = started["turn_id"]
    await _finish_pump(service, thread.thread_id)

    types = _frame_types(service, thread.thread_id)
    assert types[0] == "session_created"
    assert types.index("agent_run_started") == 1
    assert types.count("assistant_text_delta") == 2
    assert types.index("message_complete") < types.index("run_finished")
    assert types[-1] == "run_finished"

    frames = service.frames(thread.thread_id)
    finished = frames[-1]
    assert finished["turn_id"] == turn_id
    assert finished["payload"]["stop_reason"] == "end_turn"
    assert finished["payload"]["session_id"] == thread.session_id
    assert finished["payload"]["message_id"]

    ledger = service._logs.get_turn(turn_id)
    assert ledger is not None
    assert ledger.status == "completed"
    assert ledger.stop_reason == "end_turn"
    assert ledger.assistant_text == "こんにちは家族"
    assert ledger.message_id == finished["payload"]["message_id"]
    assert service._active_turns.get(thread.thread_id) is None
    assert service._active_pumps.get(thread.thread_id) is None


async def test_usage_from_raw_propagates_to_frame_and_ledger() -> None:
    usage = {"input_tokens": 10, "output_tokens": 4}
    service, _ = await _service_with(
        [
            AgentEvent(
                type=AgentEventType.ASSISTANT_MESSAGE,
                text="全体応答",
                raw={"usage": usage},
            ),
            AgentEvent(type=AgentEventType.SESSION_IDLE),
        ]
    )
    thread = await service.create_thread()
    started = await service.post_turn(thread.thread_id, "質問")
    await _finish_pump(service, thread.thread_id)

    frames = service.frames(thread.thread_id)
    deltas = [
        f["payload"]["delta"]
        for f in frames
        if f["event_type"] == "assistant_text_delta"
    ]
    assert "".join(deltas) == "全体応答"
    finished = frames[-1]
    assert finished["event_type"] == "run_finished"
    assert finished["payload"]["usage"] == usage
    ledger = service._logs.get_turn(started["turn_id"])
    assert ledger is not None
    assert ledger.usage == usage


async def test_tool_call_frames_lift_tool_call_id() -> None:
    service, _ = await _service_with(
        [
            AgentEvent(
                type=AgentEventType.TOOL_CALL,
                tool_name="rules_search",
                tool_arguments={"q": "おふろ"},
                raw={"tool_call_id": "call-1"},
            ),
            AgentEvent(
                type=AgentEventType.TOOL_RESULT,
                tool_name="rules_search",
                raw={"tool_call_id": "call-1", "result": "ok"},
            ),
            AgentEvent(type=AgentEventType.SESSION_IDLE),
        ]
    )
    thread = await service.create_thread()
    started = await service.post_turn(thread.thread_id, "ルール検索")
    await _finish_pump(service, thread.thread_id)

    frames = service.frames(thread.thread_id)
    tool_frames = [
        f
        for f in frames
        if f["event_type"] in ("tool_call_started", "tool_call_complete")
    ]
    assert [f["event_type"] for f in tool_frames] == [
        "tool_call_started",
        "tool_call_complete",
    ]
    for frame_item in tool_frames:
        assert frame_item["tool_call_id"] == "call-1"
        assert frame_item["payload"]["tool_call_id"] == "call-1"
        assert frame_item["payload"]["tool_name"] == "rules_search"
    ledger = service._logs.get_turn(started["turn_id"])
    assert ledger is not None
    assert ledger.tool_call_refs == ["call-1"]
    assert ledger.tool_calls["call-1"]["status"] == "complete"


async def test_session_error_publishes_error_then_send_failed_finish() -> None:
    service, _ = await _service_with(
        [
            AgentEvent(
                type=AgentEventType.SESSION_ERROR,
                error_type="provider_down",
                error_message="provider が落ちた",
            )
        ]
    )
    thread = await service.create_thread()
    started = await service.post_turn(thread.thread_id, "発話")
    await _finish_pump(service, thread.thread_id)

    frames = service.frames(thread.thread_id)
    assert frames[-2]["event_type"] == "error"
    assert frames[-1]["event_type"] == "run_finished"
    assert frames[-1]["payload"]["stop_reason"] == "send_failed"
    assert frames[-2]["payload"]["error_type"] == "provider_down"
    ledger = service._logs.get_turn(started["turn_id"])
    assert ledger is not None
    assert ledger.status == "failed"
    assert ledger.stop_reason == "send_failed"


async def test_second_post_while_pumping_is_busy() -> None:
    service, _ = await _service_with(
        [BLOCK, AgentEvent(type=AgentEventType.SESSION_IDLE)]
    )
    thread = await service.create_thread()
    await service.post_turn(thread.thread_id, "最初")
    await asyncio.sleep(0)

    with pytest.raises(TurnInProgressError):
        await service.post_turn(thread.thread_id, "二人目")

    task = service._active_pumps.get(thread.thread_id)
    assert task is not None
    await service.cancel_turn(thread.thread_id, reason="test-cleanup")
    with contextlib.suppress(asyncio.CancelledError):
        await task


async def test_cancel_marks_interrupted_and_publishes_run_cancelled() -> None:
    service, provider = await _service_with([BLOCK])
    thread = await service.create_thread()
    started = await service.post_turn(thread.thread_id, "長い turn")
    await asyncio.sleep(0)
    task = service._active_pumps.get(thread.thread_id)
    assert task is not None

    frame_item = await service.cancel_turn(
        thread.thread_id, reason="client_disconnected"
    )
    assert frame_item["event_type"] == "run_cancelled"
    assert frame_item["turn_id"] == started["turn_id"]
    assert provider.interrupts == [thread.session_id]

    with pytest.raises(asyncio.CancelledError):
        await task

    ledger = service._logs.get_turn(started["turn_id"])
    assert ledger is not None
    assert ledger.status == "interrupted"
    assert service._active_turns.get(thread.thread_id) is None
    assert "run_cancelled" in _frame_types(service, thread.thread_id)


async def test_timeout_finalizes_with_turn_timeout() -> None:
    # turn_timeout_seconds の最小 (10s) を使い、pump が実際に timeout するのを待つ
    service, provider = await _service_with([BLOCK], turn_timeout_seconds=10)
    thread = await service.create_thread()
    started = await service.post_turn(thread.thread_id, "応答なし")
    await _finish_pump(service, thread.thread_id)

    frames = service.frames(thread.thread_id)
    assert frames[-2]["event_type"] == "error"
    assert frames[-2]["payload"]["code"] == "turn_timeout"
    assert frames[-1]["event_type"] == "run_finished"
    assert frames[-1]["payload"]["stop_reason"] == "turn_timeout"
    assert frames[-1]["payload"]["timed_out"] is True
    ledger = service._logs.get_turn(started["turn_id"])
    assert ledger is not None
    assert ledger.status == "timed_out"
    assert provider.interrupts == [thread.session_id]


async def test_closed_thread_rejects_turn() -> None:
    service, _ = await _service_with([AgentEvent(type=AgentEventType.SESSION_IDLE)])
    thread = await service.create_thread()
    await service.close_thread(thread.thread_id)

    with pytest.raises(ThreadClosedError):
        await service.post_turn(thread.thread_id, "再開")


async def test_blank_text_rejected() -> None:
    service, _ = await _service_with([AgentEvent(type=AgentEventType.SESSION_IDLE)])
    thread = await service.create_thread()

    with pytest.raises(InvalidRequestError):
        await service.post_turn(thread.thread_id, "   ")


async def test_client_turn_id_conflict_rejected() -> None:
    service, _ = await _service_with(
        [
            AgentEvent(type=AgentEventType.DELTA, text="a"),
            AgentEvent(type=AgentEventType.SESSION_IDLE),
        ]
    )
    thread = await service.create_thread()
    started = await service.post_turn(thread.thread_id, "一回目")
    await _finish_pump(service, thread.thread_id)

    with pytest.raises(TurnIdConflictError):
        await service.post_turn(thread.thread_id, "再投下", turn_id=started["turn_id"])


def _frames_by_type(
    service: ChatService, thread_id: str, event_type: str
) -> list[dict[str, Any]]:
    return [
        frame_item
        for frame_item in service.frames(thread_id)
        if frame_item["event_type"] == event_type
    ]


async def test_reap_once_closes_idle_session_only() -> None:
    """idle 超过: provider session だけを閉じ、thread / 履歴はそのまま (§7.3).

    contract #10 の session_reaped payload {conversation_id, session_id,
    reason: "idle_timeout"} を frame として払い、session_id を None に戻す。
    再 reap はしない。
    """
    service, provider = await _service_with(
        [AgentEvent(type=AgentEventType.SESSION_IDLE)],
        session_idle_timeout_seconds=10,
        turn_timeout_seconds=10,
    )
    thread = await service.create_thread(title="相談")
    session_id = thread.session_id
    assert session_id is not None

    reaped = await service._reap_once(now=tokyo_now() + timedelta(seconds=11))
    assert reaped == [thread.thread_id]
    assert thread.session_id is None
    assert session_id not in provider.sessions

    frames = _frames_by_type(service, thread.thread_id, "session_reaped")
    assert len(frames) == 1
    assert frames[0]["payload"] == {
        "conversation_id": thread.thread_id,
        "session_id": session_id,
        "reason": "idle_timeout",
    }
    assert await service._reap_once(now=tokyo_now() + timedelta(seconds=12)) == []


async def test_reap_once_skips_fresh_and_active_sessions() -> None:
    """開局直後 / turn 実行中の session は reap しない."""
    service, provider = await _service_with(
        [AgentEvent(type=AgentEventType.SESSION_IDLE)],
        session_idle_timeout_seconds=600,
    )
    thread = await service.create_thread(title="相談")

    assert await service._reap_once(now=tokyo_now()) == []
    assert thread.session_id is not None

    # idle 超過でも turn 実行中なら対象外
    service._session_activity[thread.thread_id] = (
        tokyo_now() - timedelta(seconds=601)
    ).isoformat()
    service._active_turns[thread.thread_id] = "turn-running"
    assert await service._reap_once() == []
    assert thread.session_id is not None

    service._active_turns.pop(thread.thread_id)
    assert await service._reap_once() == [thread.thread_id]
    assert thread.session_id is None
    assert provider.sessions == {}


async def test_permission_request_notifies_when_hook_absent() -> None:
    """hook 非結線の注入 runtime では slice A 互換の自動解決通知 frame を保つ."""
    service, _ = await _service_with(_permission_events())
    thread = await service.create_thread(title="相談")
    await service.post_turn(thread.thread_id, "ゴミ出しのルールを作って")
    await _finish_pump(service, thread.thread_id)

    frames = service.frames(thread.thread_id)
    permission = [f for f in frames if f["event_type"] == "permission_requested"]
    assert len(permission) == 1
    assert permission[0]["payload"]["auto_approved"] is True


async def test_permission_request_frame_suppressed_when_hooked() -> None:
    """permission_hook 結線済みでは broker 側の approval_requested に譲る.

    自動解決を騙す permission_requested frame が出ないことだけを検証する
    (broker 経由の承認 frame 自体は test_ui_bridge_monitor_approval_frames が担う)。
    """
    service, _ = await _service_with(_permission_events())
    service._hitl_hooked = True
    thread = await service.create_thread(title="相談")
    await service.post_turn(thread.thread_id, "ゴミ出しのルールを作って")
    await _finish_pump(service, thread.thread_id)

    assert "permission_requested" not in _frame_types(service, thread.thread_id)


def test_default_runtime_wires_broker_as_permission_hook() -> None:
    """既定構成 (§2.5.4) は provider へ broker.request_permission を結ぶ."""
    service = ChatService(settings=_settings())
    assert service._hitl_hooked is True
    hook = service._runtime._provider.permission_hook
    assert hook is not None
    assert hook.__self__ is service._broker
    assert hook.__name__ == "request_permission"


@pytest.mark.asyncio
async def test_resolve_approval_writes_audit_entry() -> None:
    """resolve_approval は AuditTrail.record 契約 (kind/actor/target) で監査する.

    以前は存在しない kwargs で呼び TypeError になっていた回归 (承認 REST が 500)。
    """
    service, _ = await _service_with(
        _permission_events(), session_idle_timeout_seconds=0
    )
    thread = await service.create_thread(title="相談")
    service._sessions["sess-audit"] = thread.thread_id
    prompt = PermissionPrompt(
        prompt_id="appr-audit",
        session_id="sess-audit",
        tool_name="propose_rule",
    )
    pending = asyncio.create_task(
        service._broker.request_permission(prompt, tool_call_id="call-a")
    )
    await asyncio.sleep(0)

    result = await service.resolve_approval("appr-audit", approved=True)
    outcome = await pending
    assert result["status"] == "approved"
    assert outcome.approved is True

    entries = service._audit.entries("approval")
    assert len(entries) == 1
    assert entries[0].action == "approval_resolved"
    assert entries[0].actor == "family"
    assert entries[0].detail["approval_id"] == "appr-audit"
    assert entries[0].detail["conversation_id"] == thread.thread_id


@pytest.mark.asyncio
async def test_approval_frames_bridge_to_thread_series() -> None:
    """broker の承認 frame がスレッド series にも届く (AG-UI は hub を読まない).

    ApprovalBroadcaster は MonitorHub 専用配信なので、ChatService が
    listener を bridging しないと UI の承認カードが出ない。resolve 側も
    同様に approval_resolved が series へ流れること。
    """
    service, _ = await _service_with(
        _permission_events(), session_idle_timeout_seconds=0
    )
    await service.start()
    try:
        thread = await service.create_thread(title="相談")
        service._sessions["sess-bridge"] = thread.thread_id
        prompt = PermissionPrompt(
            prompt_id="appr-bridge",
            session_id="sess-bridge",
            tool_name="propose_rule",
            tool_call_id="call-1",
        )
        pending = asyncio.create_task(
            service._broker.request_permission(prompt, tool_call_id="call-1")
        )
        await asyncio.sleep(0)

        requested = [
            frame_item
            for frame_item in service.frames(thread.thread_id)
            if frame_item["event_type"] == "approval_requested"
        ]
        assert len(requested) == 1
        assert requested[0]["payload"]["approval"]["approval_id"] == "appr-bridge"
        assert requested[0]["payload"]["approval"]["tool_call_id"] == "call-1"

        await service.resolve_approval("appr-bridge", approved=True)
        await pending
        resolved = [
            frame_item
            for frame_item in service.frames(thread.thread_id)
            if frame_item["event_type"] == "approval_resolved"
        ]
        assert resolved
        assert resolved[0]["payload"]["action"] == "family"
        assert resolved[0]["payload"]["approval"]["status"] == "approved"

        # session 未対応 (他 thread の承認) は別 thread series を汚さない
        orphan = PermissionPrompt(
            prompt_id="appr-orphan",
            session_id="sess-nowhere",
            tool_name="propose_rule",
        )
        orphan_task = asyncio.create_task(
            service._broker.request_permission(orphan, tool_call_id="call-2")
        )
        await asyncio.sleep(0)
        leaked = [
            frame_item
            for frame_item in service.frames(thread.thread_id)
            if frame_item["event_type"].startswith("approval_")
            and frame_item["payload"]["approval"]["approval_id"] == "appr-orphan"
        ]
        assert leaked == []
        await service.resolve_approval("appr-orphan", approved=False)
        await orphan_task
    finally:
        await service.stop()
