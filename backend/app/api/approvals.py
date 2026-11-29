"""HITL 承認 API の endpoint (Phase 3 契約 決定 3.2)。

rule version の承認・却下 は `POST /api/rules/{rule_id}/approve|reject` へ 移設 した
(旧 /api/approvals/{rule_id}/* は 互換期間 なし で 削除)。本 router は PermissionBroker
の HITL approval 専用 で、ChatService の 承認 queue へ wiring する。

- 全 endpoint で HTTP Basic 認証 を 要求 する (決定 1.27)。
- 一覧・1 件 取得 の payload は §5 permission metadata の `to_dict()` を 正 と する。
  一覧 の wrapper key ("approvals") は 実装 判断 (frontend は approvals/items/裸 配列
  すべて 許容)。
- 決着 body は `{feedback?}` のみ (決定 3.2)。feedback 省略 は broker 既定文 を 使う。
  decided_by は human 操作 = "family"、resolve-pending は UI 上 の policy 相当 操作
  なので "policy"。
- error mapping は PermissionBrokerFacade の 契約 の まま (404 approval_not_found /
  409 approval_not_resolvable / 503 agent_error.permission_stale。emitter 登録 済み)。
"""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, ConfigDict

from app.api.chat import ChatServiceDep
from app.api.rules import require_api_user

router = APIRouter(tags=["approvals"], dependencies=[Depends(require_api_user)])


class ApprovalDecisionSubmission(BaseModel):
    """決着 が 受け取る 唯一 の body (決定 3.2)。feedback は option。"""

    model_config = ConfigDict(extra="forbid")

    feedback: str | None = None


class ResolvePendingSubmission(BaseModel):
    """残 pending の 一括決着 body (決定 3.2)。approved 必須。"""

    model_config = ConfigDict(extra="forbid")

    approved: bool


@router.get("/api/approvals")
def list_approvals(
    chat: ChatServiceDep,
    status: Annotated[str | None, Query()] = None,
) -> dict[str, list[dict[str, Any]]]:
    """approval 一覧 (§10.3)。status 省略 で 全件、指定 で filter。"""

    return {"approvals": chat.approvals(status=status)}


@router.get("/api/approvals/{approval_id}")
def get_approval(chat: ChatServiceDep, approval_id: str) -> dict[str, Any]:
    """approval 1 件。不在 は 404 unknown_error.approval_not_found。"""

    return chat.approval(approval_id)


async def _resolve(
    chat: ChatServiceDep, approval_id: str, *, approved: bool, feedback: str | None
) -> dict[str, Any]:
    """1 件 決着。解决済み 再決着 は 409、session 失効 stale は 503 へ 写る。"""

    return await chat.resolve_approval(
        approval_id, approved=approved, feedback=feedback
    )


@router.post("/api/approvals/{approval_id}/approve")
async def approve_approval(
    chat: ChatServiceDep,
    approval_id: str,
    submission: ApprovalDecisionSubmission | None = None,
) -> dict[str, Any]:
    """pending を 承認 する。解決済み なら 409 approval_not_resolvable。"""

    return await _resolve(
        chat,
        approval_id,
        approved=True,
        feedback=None if submission is None else submission.feedback,
    )


@router.post("/api/approvals/{approval_id}/reject")
async def reject_approval(
    chat: ChatServiceDep,
    approval_id: str,
    submission: ApprovalDecisionSubmission | None = None,
) -> dict[str, Any]:
    """pending を 却下 する。feedback は agent へ 渡す 指摘 文 (§12.4)。"""

    return await _resolve(
        chat,
        approval_id,
        approved=False,
        feedback=None if submission is None else submission.feedback,
    )


@router.post("/api/approvals/resolve-pending")
async def resolve_pending(
    chat: ChatServiceDep, submission: ResolvePendingSubmission
) -> dict[str, list[dict[str, Any]]]:
    """残 pending すべて を 一括 決着 する (policy 相当 の UI 操作)。

    空 pending なら `{"resolved": []}` (409 には しない)。
    """

    pending = chat.pending_approvals()
    approval_ids = [str(item["approval_id"]) for item in pending]
    resolved = await chat.resolve_many(
        approval_ids, approved=submission.approved, decided_by="policy"
    )
    return {"resolved": resolved}
