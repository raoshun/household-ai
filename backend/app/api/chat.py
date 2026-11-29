"""Chat / session API の endpoint (Phase 0 UI 契約 §4「Chat / session」10 endpoint)。

- 全 endpoint で HTTP Basic 認証を要求する (rules と同じ決定 1.27)。
- service は lifespan で起動した `app.state.chat_service` (ChatService) から
  遅延参照する。業務 exception は ProblemEmitter.default() が contract §4 の
  status/code へ変換するため、ここでは catch しない。
- snapshot は service.snapshot() の output に契約が要求する key
  (`thread` / `frames_tail` / `pending_approvals` / `health`) を足し、
  messages には UI が key として読む `id` / `content` を補完する。
- POST turns は background pump 起跑のみで 202 を返し、frame は
  GET frames / SSE (slice B) で購読する (§4「client 切断 ≠ turn cancel」)。
"""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel

from app.api.rules import require_api_user
from app.services.chat import ChatService

router = APIRouter(tags=["chat"], dependencies=[Depends(require_api_user)])


def get_chat_service(request: Request) -> ChatService:
    """lifespan で起動した ChatService を返す (wiring 順制約のため遅延参照)."""
    return request.app.state.chat_service


ChatServiceDep = Annotated[ChatService, Depends(get_chat_service)]


# ---------------------------------------------------------------------------
# request bodies
# ---------------------------------------------------------------------------


class CreateSessionRequest(BaseModel):
    title: str | None = None
    model: str | None = None


class ForkRequest(BaseModel):
    title: str | None = None


class RenameRequest(BaseModel):
    title: str


class InterruptRequest(BaseModel):
    reason: str | None = None


class TurnRequest(BaseModel):
    text: str
    turn_id: str | None = None


# ---------------------------------------------------------------------------
# sessions
# ---------------------------------------------------------------------------


@router.post("/api/chat/sessions", status_code=201)
async def create_session(
    service: ChatServiceDep, body: CreateSessionRequest
) -> dict[str, Any]:
    thread = await service.create_thread(title=body.title, model=body.model)
    return thread.to_dict()


@router.get("/api/chat/sessions")
async def list_sessions(service: ChatServiceDep) -> dict[str, Any]:
    pending_by_thread = {
        thread.thread_id: service.pending_approvals(thread_id=thread.thread_id)
        for thread in service.threads()
    }
    sessions = [
        {
            "closed_at": thread.closed_at,
            "created_at": thread.created_at,
            "model": thread.model,
            "pending_approval_count": len(pending_by_thread[thread.thread_id]),
            "thread_id": thread.thread_id,
            "title": thread.title,
            "turn_count": service.turn_count(thread.thread_id),
        }
        for thread in service.threads()
    ]
    return {
        "sessions": sessions,
        "pending_approvals": {
            thread_id: len(pending) for thread_id, pending in pending_by_thread.items()
        },
    }


@router.get("/api/chat/sessions/{thread_id}")
async def session_snapshot(service: ChatServiceDep, thread_id: str) -> dict[str, Any]:
    snapshot = service.snapshot(thread_id)
    thread = service.thread(thread_id)
    messages = [
        {
            **message,
            "content": message.get("text", ""),
            "id": f"{thread_id}:m{message.get('seq')}",
        }
        for message in snapshot["messages"]
    ]
    return {
        **snapshot,
        "messages": messages,
        "frames_tail": snapshot["frames"],
        "health": await service.health(thread_id),
        "pending_approvals": service.pending_approvals(thread_id=thread_id),
        "thread": thread.to_dict(),
    }


@router.delete("/api/chat/sessions/{thread_id}")
async def close_session(service: ChatServiceDep, thread_id: str) -> dict[str, Any]:
    thread = await service.close_thread(thread_id)
    return thread.to_dict()


@router.post("/api/chat/sessions/{thread_id}/fork", status_code=201)
async def fork_session(
    service: ChatServiceDep, thread_id: str, body: ForkRequest | None = None
) -> dict[str, Any]:
    forked = await service.fork_thread(thread_id, title=body.title if body else None)
    return {"forked_from_thread_id": thread_id, "thread": forked.to_dict()}


@router.patch("/api/chat/sessions/{thread_id}")
async def rename_session(
    service: ChatServiceDep, thread_id: str, body: RenameRequest
) -> dict[str, Any]:
    thread = service.rename_thread(thread_id, body.title)
    return thread.to_dict()


@router.post("/api/chat/sessions/{thread_id}/interrupt")
async def interrupt_session(
    service: ChatServiceDep, thread_id: str, body: InterruptRequest | None = None
) -> dict[str, Any]:
    reason = body.reason if body and body.reason else "client_requested"
    frame = await service.cancel_turn(thread_id, reason=reason)
    return {"turn_id": frame.get("turn_id"), "cancelled": True}


@router.get("/api/chat/sessions/{thread_id}/frames")
async def session_frames(
    service: ChatServiceDep, thread_id: str, after_seq: int = Query(default=0, ge=0)
) -> dict[str, Any]:
    frames = service.frames(thread_id, after_seq=after_seq)
    # ring buffer の先頭が要求より後なら replay から落ちた frame がある (§10.3)
    replay_truncated = bool(frames) and int(frames[0]["seq"]) > after_seq + 1
    return {"frames": frames, "replay_truncated": replay_truncated}


@router.get("/api/chat/sessions/{thread_id}/context-usage")
async def session_context_usage(
    service: ChatServiceDep, thread_id: str
) -> dict[str, Any]:
    thread = service.thread(thread_id)
    return service.context_usage(thread)


@router.post("/api/chat/sessions/{thread_id}/turns", status_code=202)
async def post_turn(
    service: ChatServiceDep, thread_id: str, body: TurnRequest
) -> dict[str, Any]:
    frame = await service.post_turn(thread_id, body.text, turn_id=body.turn_id)
    return {"turn_id": frame.get("turn_id"), "started": True}
