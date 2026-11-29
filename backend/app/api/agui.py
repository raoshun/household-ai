"""AG-UI bridge API の endpoint (決定 3.4 / Phase 3 契約 §4 aliases)。

- フロントエンド read-only 層 (reducer.ts / monitor.ts) が既に「frame event 名」で
  switch しているため、SSE は monitor frame のパススルス直列化する
  (`id: <seq>` / `event: <frame event_type>` / `data: <frame JSON>`)。
  AG-UI プロトコル名への翻訳は行わない (reducer が語彙の正)。
- `approval_requested` frame の直後には疑似イベント `event: interrupt`
  (`data: {"interrupt": {...}}`) を追加し、reducer の interrupt 分岐
  (`payload["interrupt"]`) と InterruptWirePayload 形 (contract §3) に応える。
- run 系 endpoint は turn 終端 (TERMINAL_FRAME_EVENTS) か approval / permission
  要求で停止し、GET continuation で任意 seq から再開できる。
  events 系 (monitor) は終端で止めず heartbeat も流す (§4 監視 SSE と同義)。
- §4 の別名 endpoint は api/chat.py と同一 service・同一 shape を返す薄いラッパ。
- 業務 exception は ProblemEmitter.default() が contract §4 の status/code へ
  変換するため、ここでは catch しない。HTTP Basic 認証は rules と同じ決定 1.27。
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from typing import Any

from fastapi import APIRouter, Depends, Query
from fastapi.responses import StreamingResponse
from pydantic import AliasChoices, BaseModel, ConfigDict, Field

from app.api.chat import ChatServiceDep
from app.api.rules import require_api_user
from app.services.chat import TERMINAL_FRAME_EVENTS, ChatService
from app.services.exceptions import ConcurrencyLimitError, InvalidRequestError

router = APIRouter(tags=["agui"], dependencies=[Depends(require_api_user)])

APPROVAL_FRAME_EVENT = "approval_requested"
PERMISSION_FRAME_EVENT = "permission_requested"
INTERRUPT_FRAME_EVENT = "interrupt"

QUEUE_WAIT_TIMEOUT_SECONDS = 30.0
QUEUE_POLL_INTERVAL_SECONDS = 0.1


# ---------------------------------------------------------------------------
# request bodies (AG-UI RunAgentInput は camelCase。未知 field は無視)
# ---------------------------------------------------------------------------


class ResumeItem(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    interrupt_id: str = Field(
        validation_alias=AliasChoices("interrupt_id", "interruptId")
    )
    status: str
    payload: dict[str, Any] | None = None


class RunAgentInput(BaseModel):
    model_config = ConfigDict(extra="ignore", populate_by_name=True)

    thread_id: str = Field(validation_alias=AliasChoices("thread_id", "threadId"))
    forwarded_props: dict[str, Any] = Field(
        default_factory=dict,
        validation_alias=AliasChoices("forwarded_props", "forwardedProps"),
    )
    resume: list[ResumeItem] = Field(default_factory=list)


class QueuedTurn(BaseModel):
    text: str
    turn_id: str | None = None


class QueueEventsRequest(BaseModel):
    turns: list[QueuedTurn]


class InterruptBody(BaseModel):
    reason: str | None = None


class RenameBody(BaseModel):
    title: str


class ForkBody(BaseModel):
    title: str | None = None


# ---------------------------------------------------------------------------
# SSE helpers
# ---------------------------------------------------------------------------


def _sse(frame: dict[str, Any]) -> str:
    """monitor frame を SSE 1 イベントへ (event 名は frame の event_type)."""
    seq = frame.get("seq")
    lines = []
    if seq:
        lines.append(f"id: {seq}")
    lines.append(f"event: {frame['event_type']}")
    lines.append(f"data: {json.dumps(frame, ensure_ascii=False)}")
    return "\n".join(lines) + "\n\n"


def _interrupt_from_record(record: dict[str, Any], thread_id: str) -> dict[str, Any]:
    """PermissionRecord → InterruptWirePayload (contract §3 の snake_case)."""
    tool_name = str(record.get("tool_name") or "")
    return {
        "id": str(record.get("approval_id") or ""),
        "reason": "awaiting_human_approval",
        "tool_call_id": record.get("tool_call_id") or "",
        "message": record.get("reason") or f"{tool_name} の承認が必要です",
        "expires_at": record.get("expires_at"),
        "response_schema": {
            "type": "object",
            "properties": {
                "approved": {"type": "boolean"},
                "feedback": {"type": ["string", "null"]},
            },
        },
        "metadata": {
            "thread_id": thread_id,
            "session_id": record.get("session_id") or "",
            "tool_name": tool_name,
            "expires_at": record.get("expires_at"),
        },
    }


def _interrupt_event(frame: dict[str, Any], thread_id: str) -> str | None:
    """approval_requested frame から interrupt 疑似イベントを作る (他は None)."""
    approval = (frame.get("payload") or {}).get("approval")
    if not isinstance(approval, dict):
        return None
    payload = {"interrupt": _interrupt_from_record(approval, thread_id)}
    return (
        f"event: {INTERRUPT_FRAME_EVENT}\n"
        f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"
    )


def _require_text(forwarded_props: dict[str, Any]) -> str:
    text = forwarded_props.get("text")
    if not isinstance(text, str) or not text.strip():
        raise InvalidRequestError("forwardedProps.text がありません")
    return text


async def _stream(
    service: ChatService,
    thread_id: str,
    *,
    next_seq: int,
    turn_id: str | None = None,
    stop_at_terminal: bool = False,
    close_on_approval: bool = False,
    max_frames: int | None = None,
) -> AsyncIterator[str]:
    """subscribe_frames を SSE イベント列へ。frame パススルス + interrupt 疑似イベント.

    - stop_at_terminal: turn 終端 frame (run_finished / run_cancelled / error) で停止
    - close_on_approval: 承認・権限要求 frame も停止点 (resume で continuation 可)
    - max_frames: heartbeat を数えずに渡した frame 数上限 (events の limit 相当)
    """
    agen = service.subscribe_frames(thread_id, next_seq=next_seq, turn_id=turn_id)
    held = 0
    try:
        async for frame in agen:
            yield _sse(frame)
            if frame["event_type"] != "heartbeat":
                held += 1
            if frame["event_type"] == APPROVAL_FRAME_EVENT:
                hint = _interrupt_event(frame, thread_id)
                if hint:
                    yield hint
            if close_on_approval and frame["event_type"] in (
                APPROVAL_FRAME_EVENT,
                PERMISSION_FRAME_EVENT,
            ):
                return
            if stop_at_terminal and frame["event_type"] in TERMINAL_FRAME_EVENTS:
                return
            if max_frames is not None and held >= max_frames:
                return
    finally:
        await agen.aclose()


# ---------------------------------------------------------------------------
# run endpoints (決定 3.4)
# ---------------------------------------------------------------------------


@router.post("/api/agui/run")
async def run_agent(service: ChatServiceDep, body: RunAgentInput) -> StreamingResponse:
    """RunAgentInput 消費: resume なら承認解決→継続、text なら post_turn→SSE."""
    thread_id = body.thread_id
    if body.resume:
        for item in body.resume:
            payload = item.payload or {}
            approved = item.status == "resolved" and bool(payload.get("approved"))
            feedback = payload.get("feedback") or (
                "キャンセルによる拒否" if item.status == "cancelled" else None
            )
            await service.resolve_approval(
                item.interrupt_id,
                approved=approved,
                decided_by="family",
                feedback=feedback,
            )
        next_seq = int(body.forwarded_props.get("after_seq") or 0)
        return StreamingResponse(
            _stream(
                service,
                thread_id,
                next_seq=next_seq,
                stop_at_terminal=True,
                close_on_approval=True,
            ),
            media_type="text/event-stream",
        )

    frame = await service.post_turn(
        thread_id,
        _require_text(body.forwarded_props),
        turn_id=body.forwarded_props.get("turn_id"),
    )
    return StreamingResponse(
        _stream(
            service,
            thread_id,
            next_seq=int(frame["seq"]) - 1,
            turn_id=frame.get("turn_id"),
            stop_at_terminal=True,
            close_on_approval=True,
        ),
        media_type="text/event-stream",
    )


@router.get("/api/agui/run")
async def follow_run(
    service: ChatServiceDep,
    thread_id: str = Query(..., alias="thread_id"),
    after_seq: int = Query(default=0, ge=0),
) -> StreamingResponse:
    """RUN_ERROR で切れた run の continuation。terminal まで再接続し続ける (§3.4)."""
    return StreamingResponse(
        _stream(
            service,
            thread_id,
            next_seq=after_seq,
            stop_at_terminal=True,
            close_on_approval=True,
        ),
        media_type="text/event-stream",
    )


@router.get("/api/agui/capabilities")
async def capabilities(service: ChatServiceDep) -> dict[str, Any]:
    """provider を起動せずに登録 tool の capabilities を返す."""
    return {"tools": service.tool_capabilities()}


# ---------------------------------------------------------------------------
# monitor-style events endpoints (決定 3.4 / §4 監視 SSE と同義)
# ---------------------------------------------------------------------------


@router.get("/api/agui/sessions/{thread_id}/events")
async def follow_events(
    service: ChatServiceDep,
    thread_id: str,
    after_seq: int = Query(default=0, ge=0),
    limit: int | None = Query(default=None, ge=1),
) -> StreamingResponse:
    """監視 SSE: heartbeat + frame を終端止めなしに流す。limit で frame 数上限."""
    return StreamingResponse(
        _stream(service, thread_id, next_seq=after_seq, max_frames=limit),
        media_type="text/event-stream",
    )


@router.post("/api/agui/sessions/{thread_id}/events", status_code=202)
async def queue_events(
    service: ChatServiceDep, thread_id: str, body: QueueEventsRequest
) -> dict[str, Any]:
    """turn 列を順に投入。実行中は前の turn が終わるまで待ってから post (§4 queue).

    待機中に上限時間過ぎたら ConcurrencyLimitError (429)。
    """
    queued: list[dict[str, Any]] = []
    for item in body.turns:
        waited = 0.0
        while service.active_turn_id(thread_id) is not None:
            if waited >= QUEUE_WAIT_TIMEOUT_SECONDS:
                running = service.active_turn_id(thread_id)
                raise ConcurrencyLimitError(
                    "queued turn の実行枠が空きません",
                    running_turn_ids=(running,) if running else (),
                )
            await asyncio.sleep(QUEUE_POLL_INTERVAL_SECONDS)
            waited += QUEUE_POLL_INTERVAL_SECONDS
        frame = await service.post_turn(thread_id, item.text, turn_id=item.turn_id)
        queued.append({"turn_id": frame["turn_id"], "seq": frame["seq"]})
    return {"queued": queued}


@router.post("/api/agui/sessions/{thread_id}/interrupt")
async def interrupt_session(
    service: ChatServiceDep, thread_id: str, body: InterruptBody | None = None
) -> dict[str, Any]:
    """§4 interrupt の別名 (同一 service・同一 shape)."""
    reason = body.reason if body and body.reason else "client_requested"
    frame = await service.cancel_turn(thread_id, reason=reason)
    return {"turn_id": frame.get("turn_id"), "cancelled": True}


# ---------------------------------------------------------------------------
# session aliases (§4 と同一 service・同一 shape)
# ---------------------------------------------------------------------------


@router.patch("/api/agui/sessions/{thread_id}/events/session")
async def rename_session(
    service: ChatServiceDep, thread_id: str, body: RenameBody
) -> dict[str, Any]:
    thread = service.rename_thread(thread_id, body.title)
    return thread.to_dict()


@router.post("/api/agui/sessions/{thread_id}/events/fork")
async def fork_session(
    service: ChatServiceDep, thread_id: str, body: ForkBody | None = None
) -> dict[str, Any]:
    forked = await service.fork_thread(thread_id, title=body.title if body else None)
    return {"forked_from_thread_id": thread_id, "thread": forked.to_dict()}
