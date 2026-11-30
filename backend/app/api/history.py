"""history / monitor 残り surface の endpoint (Phase 3 決定 3.5)。

- `GET /api/history/judgments` → ChatService の JudgmentStore.list。thread 絞り込み
  key は `thread` / `thread_id` の両形を受ける (Phase 3 は in-memory store のため
  値の filtering は行わず、unknown query を弾かない事だけを固定する)。
- `POST /api/judgments` → 同一 JudgmentStore へ record。201 を返す。
- `GET /api/monitor/health` → monitor hub の健全性 (per-session は Phase 4)。
- Phase 4 決定 4.5: `GET /api/audit`・`GET /api/audit/timeline`・
  `GET /api/history/judgment-logs` は DB 台帳の直接読み出し (上記と別物)。
- 認証は rules / chat と同じ HTTP Basic (決定 1.27)。
"""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel

from app.api.chat import get_chat_service
from app.api.rules import require_api_user
from app.services.audit_logs import AuditLogRepository
from app.services.chat import ChatService
from app.services.judgment_logs import JudgmentLogStore

ChatServiceDep = Annotated[ChatService, Depends(get_chat_service)]

history_router = APIRouter(tags=["history"], dependencies=[Depends(require_api_user)])
monitor_router = APIRouter(tags=["monitor"], dependencies=[Depends(require_api_user)])


class JudgmentCreateRequest(BaseModel):
    judgment_id: str | None = None
    kind: str
    decision: str
    basis: list[dict[str, Any]] | None = None
    human_confirmation: dict[str, Any] | None = None
    rule_refs: list[dict[str, Any]] | None = None
    approval_refs: list[str] | None = None
    audit_refs: list[str] | None = None
    tool_call_refs: list[str] | None = None
    session_event_refs: list[str] | None = None
    created_at: str | None = None
    missing: list[str] | None = None
    notes: str = ""


@history_router.get("/api/history/judgments")
async def list_judgments(
    service: ChatServiceDep,
    thread: Annotated[str | None, Query()] = None,
    thread_id: Annotated[str | None, Query()] = None,
) -> dict[str, Any]:
    """保存済み judgment 一覧。`thread` / `thread_id` 両形の key を受理する。"""
    # Phase 3: store に thread index が無いため全件。UI は client 側で絞る。
    del thread, thread_id
    return {"judgments": [record.to_dict() for record in service.judgments.list()]}


@history_router.post("/api/judgments", status_code=201)
async def create_judgment(
    service: ChatServiceDep, body: JudgmentCreateRequest
) -> dict[str, Any]:
    """judgment を 1 件記録して 201。`judgment_id` 省略時は連番を採番する。"""
    store = service.judgments
    record = store.record(
        judgment_id=body.judgment_id or store.next_id(),
        kind=body.kind,
        decision=body.decision,
        basis=body.basis,
        human_confirmation=body.human_confirmation,
        rule_refs=body.rule_refs,
        approval_refs=body.approval_refs,
        audit_refs=body.audit_refs,
        tool_call_refs=body.tool_call_refs,
        session_event_refs=body.session_event_refs,
        created_at=body.created_at,
        missing=body.missing,
        notes=body.notes,
    )
    return record.to_dict()


@monitor_router.get("/api/monitor/health")
async def monitor_health(service: ChatServiceDep) -> dict[str, Any]:
    """monitor hub の subscriber 数と replay limit (決定 3.5)。"""
    return service.monitor_health()


# ---------------------------------------------------------------------------
# 監査・judgment_logs 閲覧 REST (Phase 4 決定 4.5)
# ---------------------------------------------------------------------------

LimitQuery = Annotated[int, Query(ge=1, le=500)]
OffsetQuery = Annotated[int, Query(ge=0)]


def _audit_repository(request: Request) -> AuditLogRepository:
    return AuditLogRepository(request.app.state.rules_db_path)


def _judgment_log_store(request: Request) -> JudgmentLogStore:
    return JudgmentLogStore(request.app.state.rules_db_path)


@history_router.get("/api/audit")
async def list_audit(
    request: Request,
    kind: Annotated[str | None, Query()] = None,
    actor: Annotated[str | None, Query()] = None,
    resource_id: Annotated[str | None, Query()] = None,
    limit: LimitQuery = 50,
    offset: OffsetQuery = 0,
) -> dict[str, Any]:
    """audit_logs 一覧 (新しい順 id DESC)。行は §11.7 列 + parse 済み details。"""
    entries, total = _audit_repository(request).list_page(
        kind=kind, actor=actor, resource_id=resource_id, limit=limit, offset=offset
    )
    return {"entries": entries, "total": total}


@history_router.get("/api/audit/timeline")
async def get_audit_timeline(
    request: Request,
    session_id: Annotated[str, Query(min_length=1)],
    limit: LimitQuery = 50,
    offset: OffsetQuery = 0,
) -> dict[str, Any]:
    """detail.session_id 完全一致の audit_logs (AuditTrail.timeline の永続版)。"""
    entries, total = _audit_repository(request).list_page(
        session_id=session_id, limit=limit, offset=offset
    )
    return {"entries": entries, "total": total}


@history_router.get("/api/history/judgment-logs")
async def list_judgment_logs(
    request: Request,
    conversation_id: Annotated[str | None, Query()] = None,
    limit: LimitQuery = 50,
    offset: OffsetQuery = 0,
) -> dict[str, Any]:
    """judgment_logs 一覧 (新しい順 id DESC)。rich judgments とは別物 (決定 4.5)。"""
    logs, total = _judgment_log_store(request).list_page(
        conversation_id=conversation_id, limit=limit, offset=offset
    )
    return {"logs": logs, "total": total}
