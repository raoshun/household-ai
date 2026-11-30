"""AG-UI thread / chat session を agent-runtime へ bridge する service (§9 / §10).

- thread_id == conversation_id（transcript / audit / tool / approval の join key）
- 1 thread に 1 Copilot session（tool 群は thread 専属の RuleToolContext で bind）
- turn frames を asyncio.Queue で fan-out (REST monitor と AG-UI run が同一 series)
- HITL: 実行中の permission prompt は monitor frame と AG-UI interrupt
  (`outcome.type=interrupt`) の両方で提示し、解決は approval REST / `resume`
  どちらでも行える (README §10.3 / §12.4)
- README §7.1 準拠: terminal event で閉じ、中断時は partial + terminal の 1 系列
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections import deque
from collections.abc import AsyncIterator, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from app.agent import AgentRuntime, CopilotAgentProvider
from app.agent.events import AgentEvent, AgentEventType
from app.agent.permissions import PermissionBroker, PermissionRecord
from app.clock import tokyo_iso, tokyo_now
from app.config import Settings, load_settings
from app.services.advisor import HOUSEHOLD_ADVISOR_SYSTEM_MESSAGE
from app.services.agent_tools import AgentRuleContext, build_agent_rule_tools
from app.services.audit import (
    AUDIT_ACTORS,
    AuditTrail,
    ConversationLog,
    ConversationTurn,
    JudgmentStore,
)
from app.services.conversation_store import ConversationStore, StoredMessage
from app.services.exceptions import (
    ChatServiceError,
    ConcurrencyLimitError,
    ForkNotFoundError,
    InvalidRequestError,
    ThreadClosedError,
    TurnInProgressError,
    UnknownApprovalError,
    UnknownResolverError,
    UnknownThreadError,
    UnknownTurnError,
)
from app.services.hub import ApprovalBroadcaster, MonitorHub
from app.services.judgment_logs import JudgmentLogStore, TurnJudgmentRecorder
from app.services.permissions_api import PermissionBrokerFacade
from app.services.rules import RuleStore
from app.services.session_events import (
    SESSION_EVENT_FRAME_TYPES,
    MonitorEventType,
    format_context_usage,
    frame,
    group_by_turn,
    latest_status_by_turn,
)
from app.services.tools import RuleToolContext, build_rule_tools

logger = logging.getLogger("household-ai.services.chat")

TERMINAL_TYPES: frozenset[AgentEventType] = frozenset(
    {AgentEventType.SESSION_ERROR, AgentEventType.SESSION_IDLE}
)
DEFAULT_TITLE = "新しい家族会話"
TERMINAL_FRAME_EVENTS: frozenset[str] = frozenset(
    {
        MonitorEventType.RUN_CANCELLED,
        MonitorEventType.RUN_FINISHED,
        MonitorEventType.ERROR,
    }
)
# README §12.4 / §6.5 で human/policy/system が区別できるように絞る approval 解決者。
RESOLVERS: frozenset[str] = frozenset(
    {
        "family",
        "policy",
        "policy-timeout",
        "session-closed",
        "stale-session",
        "turn-cancelled",
        "system",
        "agent",
    }
)


# chat service 系の例外は app.services.exceptions が canonical home
# (contract §4 の taxonomy)。
# chat.py は existing import 経路との互換のため同名を re-export する。
__all__ = [
    "ChatService",
    "ChatServiceError",
    "ConcurrencyLimitError",
    "ForkNotFoundError",
    "MonitorEventType",
    "Thread",
    "ThreadClosedError",
    "UnknownApprovalError",
    "UnknownResolverError",
    "UnknownThreadError",
    "UnknownTurnError",
]


@dataclass(slots=True)
class Thread:
    thread_id: str
    session_id: str | None
    title: str
    created_at: str
    closed_at: str | None = None
    forked_from: str | None = None
    model: str | None = None
    closed: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "closed_at": self.closed_at,
            "created_at": self.created_at,
            "forked_from": self.forked_from,
            "model": self.model,
            "session_id": self.session_id,
            "thread_id": self.thread_id,
            "title": self.title,
        }


@dataclass(slots=True)
class TurnSubscription:
    frames: asyncio.Queue[Any]
    next_seq: int
    queue_limit: int
    thread_id: str


@dataclass(slots=True)
class _PumpState:
    """``_pump_turn`` が stream 消費中に accumulate する可変状態 (§7.1)."""

    full_text: str = ""
    usage: dict[str, Any] | None = None
    stop_reason: str = "end_turn"
    error_payload: dict[str, Any] | None = None
    tool_seq: int = 0


@dataclass(slots=True)
class _TurnRecord:
    conversation_id: str
    session_id: str | None
    text: str
    turn_id: str
    created_at: str = field(default_factory=tokyo_iso)
    completed_at: str | None = None
    stop_reason: str | None = None
    error: str | None = None
    usage: dict[str, Any] | None = None
    messages: list[dict[str, Any]] = field(default_factory=list)
    tool_calls: list[dict[str, Any]] = field(default_factory=list)
    tool_calls_by_id: dict[str, dict[str, Any]] = field(default_factory=dict)
    cancel_reason: str | None = None
    interrupt_info: dict[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "completed_at": self.completed_at,
            "conversation_id": self.conversation_id,
            "created_at": self.created_at,
            "error": self.error,
            "messages": list(self.messages),
            "session_id": self.session_id,
            "stop_reason": self.stop_reason,
            "text": self.text,
            "tool_calls": list(self.tool_calls),
            "turn_id": self.turn_id,
            "usage": dict(self.usage) if self.usage is not None else None,
        }


def thread_public_id(thread: Thread) -> str:
    return thread.thread_id


class ChatService:
    """AG-UI thread + chat session + turn fan-out を 1 か所で管理する.

    contract §1 の frame series (thread 内で単調 increasing な ``seq``) は
    ChatService が ``_publish_monitor`` 経由で払い出す。hub へも同じ ``event_id``
    で写しを publish するため、UI 側は ``dedupe_frames`` / ``merge_frames`` で
    monitor SSE と thread frames を join できる。

    contract §7 の設定値 (``monitor_replay_limit`` / ``monitor_heartbeat_seconds``
    / ``max_concurrent_turns``) は ``__init__`` で実際の処理へ結線する。
    """

    def __init__(
        self,
        *,
        runtime: AgentRuntime | None = None,
        broker: PermissionBroker | None = None,
        rules: RuleStore | None = None,
        logs: ConversationLog | None = None,
        judgments: JudgmentStore | None = None,
        judgment_logs: JudgmentLogStore | None = None,
        audit: AuditTrail | None = None,
        hub: MonitorHub | None = None,
        settings: Settings | None = None,
        conversation_store: ConversationStore | None = None,
        monitor_heartbeat_seconds: float | None = None,
    ) -> None:
        self._settings = settings if settings is not None else load_settings()
        # Phase 4 決定 4.3: 注入時のみ conversations/messages へ鏡像書き込みする。
        self._conversation_store = conversation_store
        # chat glue が呼ぶ approvals(session_id=...) / resolve_permission は
        # permissions_api.PermissionBrokerFacade 側の名前 (§4/§5)。
        self._broker = (
            broker
            if broker is not None
            else PermissionBrokerFacade(
                timeout_seconds=self._settings.permission_timeout_seconds
            )
        )
        self._owns_runtime = runtime is None
        # §2.5.4: approval_mode="ask" tool を family 判断で待機させる。runtime を
        # 渡さない既定構成では broker の request_permission を permission_hook に
        # 結ぶ (§12.4 slice A の自動解決は Phase 3 で終了)。外部注入 runtime は
        # 呼び出し側の結線に従う。
        self._hitl_hooked = False
        if runtime is not None:
            self._runtime = runtime
        else:
            self._runtime = AgentRuntime(
                self._settings,
                provider=CopilotAgentProvider(
                    self._settings,
                    permission_hook=self._broker.request_permission,
                ),
            )
            self._hitl_hooked = True
        self._rules = rules if rules is not None else RuleStore()
        self._logs = logs if logs is not None else ConversationLog()
        self._judgments = judgments if judgments is not None else JudgmentStore()
        self._judgment_logs = (
            judgment_logs
            if judgment_logs is not None
            else JudgmentLogStore(self._settings.database_path)
        )
        self._turn_judgments = TurnJudgmentRecorder()
        self._audit = audit if audit is not None else AuditTrail()
        self._hub = (
            hub
            if hub is not None
            else MonitorHub(replay_limit=self._settings.monitor_replay_limit)
        )
        self._approvals = ApprovalBroadcaster(self._hub)
        self._threads: dict[str, Thread] = {}
        self._sessions: dict[str, str] = {}
        self._queues: dict[str, asyncio.Queue[Any]] = {}
        self._seq: dict[str, int] = {}
        self._turns: dict[str, list[_TurnRecord]] = {}
        self._turn_by_id: dict[str, _TurnRecord] = {}
        self._messages: dict[str, list[dict[str, Any]]] = {}
        # thread 別 frame series (ring buffer, contract §1) と subscribe 先 queue.
        self._frames: dict[str, deque[dict[str, Any]]] = {}
        self._subscriptions: dict[str, list[TurnSubscription]] = {}
        self._active_pumps: dict[str, asyncio.Task[None]] = {}
        self._active_turns: dict[str, str] = {}
        self._queued: dict[str, asyncio.Queue[str]] = {}
        self._locks: dict[str, asyncio.Lock] = {}
        self._turn_seq: dict[str, int] = {}
        self._tool_ctx: dict[str, RuleToolContext | AgentRuleContext] = {}
        self._last_usage: dict[str, dict[str, Any]] = {}
        # thread 最後の session activity (reaper の idle 判定用, §7.3)
        self._session_activity: dict[str, str] = {}
        self._monitor_heartbeat = (
            self._settings.monitor_heartbeat_seconds
            if monitor_heartbeat_seconds is None
            else monitor_heartbeat_seconds
        )
        self._max_concurrent_turns = max(self._settings.max_concurrent_turns, 1)
        self._started = False
        self._reaper: asyncio.Task[None] | None = None

    # ------------------------------------------------------------------ lifecycle

    async def start(self) -> None:
        if self._started:
            return
        if self._owns_runtime:
            await self._runtime.start()
        # 承認 frame は MonitorHub だけでなくスレッド series にも流す。
        # AG-UI のスレッド購読は hub を参照しないため、ここへ bridging
        # しないと UI に承認カードが届かない。
        self._broker.set_listeners(
            on_publish=self._on_approval_publish,
            on_resolve=self._on_approval_resolve,
        )
        self._started = True
        if self._settings.session_idle_timeout_seconds > 0:
            self._reaper = asyncio.create_task(
                self._reap_idle_sessions(), name="session-reaper"
            )
        logger.info("chat service started provider=%s", self._settings.provider)

    async def stop(self) -> None:
        if self._reaper is not None:
            self._reaper.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._reaper
            self._reaper = None
        for task in list(self._active_pumps.values()):
            task.cancel()
        for thread in list(self._threads.values()):
            if thread.session_id is not None and not thread.closed:
                with contextlib.suppress(Exception):
                    await self._runtime.close_session(thread.session_id)
        self._active_pumps.clear()
        if self._owns_runtime:
            with contextlib.suppress(Exception):
                await self._runtime.stop()
        self._started = False

    async def _reap_idle_sessions(self) -> None:
        """session_idle_timeout_seconds 超过の idle thread の provider session を閉じる.

        contract §7.3: 閉じるのは provider session だけで thread / frame / message
        履歴はそのまま残り、次の turn で session は lazily に開き直される。1 件の
        close 失敗で reaper を死なせない (§10.3 session_reaped 通知は best effort)。
        """
        timeout = self._settings.session_idle_timeout_seconds
        interval = max(min(timeout / 2.0, 60.0), 1.0)
        while True:
            await asyncio.sleep(interval)
            try:
                await self._reap_once()
            except asyncio.CancelledError:
                raise
            except Exception:  # reaper は常時回し続ける
                logger.warning("idle session reap に失敗しまた", exc_info=True)

    async def _reap_once(self, *, now: datetime | None = None) -> list[str]:
        """idle 超过の session を 1 度 sweep し、reaped thread_id を返す (テスト用)."""
        timeout = self._settings.session_idle_timeout_seconds
        if timeout <= 0:
            return []
        moment = now if now is not None else tokyo_now()
        reaped: list[str] = []
        for thread_id, thread in list(self._threads.items()):
            if thread.closed or thread.session_id is None:
                continue
            if thread_id in self._active_turns:
                continue
            last = self._session_activity.get(thread_id)
            if last is None:
                continue
            elapsed = (moment - datetime.fromisoformat(last)).total_seconds()
            if elapsed < timeout:
                continue
            session_id = thread.session_id
            self._hub.set_current_turn(session_id=session_id, turn_id=None)
            self._broker.mark_stale(session_id)
            with contextlib.suppress(Exception):
                await self._runtime.close_session(session_id)
            self._sessions.pop(session_id, None)
            self._tool_ctx.pop(session_id, None)
            self._hub.unbind_session(session_id=session_id)
            thread.session_id = None
            self._publish_monitor(
                thread,
                MonitorEventType.SESSION_REAPED,
                {
                    "conversation_id": thread_id,
                    "session_id": session_id,
                    "reason": "idle_timeout",
                },
            )
            reaped.append(thread_id)
        return reaped

    # -------------------------------------------------------------------- frames

    def _require_thread(self, thread_id: str) -> Thread:
        thread = self._threads.get(thread_id)
        if thread is None:
            raise UnknownThreadError(f"thread が見つかりません: {thread_id}")
        return thread

    def _append_message(
        self, thread_id: str, record: Mapping[str, Any]
    ) -> dict[str, Any]:
        """ConversationLog の entry を thread の message 形へ正規化する.

        ConversationLog.record_message は {content, created_at, role, source} を
        返し seq を持たないため、thread 側で採番し UI が読む key (text) へ寄る。
        """
        messages = self._messages.setdefault(thread_id, [])
        entry: dict[str, Any] = {
            "seq": len(messages) + 1,
            "role": str(record.get("role", "user")),
            "text": str(record.get("text", record.get("content", ""))),
            "created_at": str(record.get("created_at", tokyo_iso())),
            "source": str(record.get("source", "chat")),
        }
        turn_id = record.get("turn_id")
        if turn_id is not None:
            entry["turn_id"] = str(turn_id)
        messages.append(entry)
        return entry

    # ----------------------------------------------------- persistence mirrors

    def _persist_thread_created(self, thread: Thread) -> None:
        """Thread 作成に対応する conversations 行を追加する (決定 4.3)。"""
        store = self._conversation_store
        if store is None:
            return
        with contextlib.suppress(Exception):
            store.create(
                thread.thread_id,
                created_at=thread.created_at,
                model=thread.model,
                title=thread.title,
            )

    def _persist_thread_renamed(self, thread_id: str, title: str) -> None:
        store = self._conversation_store
        if store is None:
            return
        with contextlib.suppress(Exception):
            store.rename(thread_id, title=title, updated_at=tokyo_iso())

    def _persist_thread_deleted(self, thread_id: str) -> None:
        """delete_thread で DB 行を削除する (close は削除しない)。"""
        store = self._conversation_store
        if store is None:
            return
        with contextlib.suppress(Exception):
            store.delete(thread_id)

    def _persist_forked_message(
        self, thread_id: str, message: Mapping[str, Any]
    ) -> None:
        """fork replay で複製したメッセージを messages 行に残す (turn なし)。"""
        store = self._conversation_store
        if store is None:
            return
        with contextlib.suppress(Exception):
            store.append_message(
                f"{thread_id}:f{message['seq']}",
                thread_id,
                content=str(message["text"]),
                created_at=str(message.get("created_at") or tokyo_iso()),
                metadata={"source": "fork"},
                role=str(message["role"]),
            )

    def _persist_turn(self, ledger: ConversationTurn, record: _TurnRecord) -> None:
        """完走 turn の user / assistant メッセージを messages 行へ残す (決定 4.3)。

        user 行には terminal 情報 (stop_reason / terminal_at) も metadata へ持つ。
        assistant 本文が空の turn でも user 行があるため、再起動後に同じ
        canonical turn id を再開できる。永続化失敗でチャットを止めない。
        """
        store = self._conversation_store
        if store is None:
            return
        terminal_at = ledger.completed_at or record.completed_at or tokyo_iso()
        base_meta: dict[str, Any] = {
            "source": "chat",
            "stop_reason": record.stop_reason or ledger.stop_reason,
            "turn_id": ledger.turn_id,
        }
        with contextlib.suppress(Exception):
            store.append_message(
                f"{ledger.turn_id}:user",
                ledger.conversation_id,
                content=ledger.user_text,
                created_at=ledger.started_at,
                metadata={**base_meta, "terminal_at": terminal_at},
                role="user",
            )
            if ledger.message_id:
                store.append_message(
                    ledger.message_id,
                    ledger.conversation_id,
                    content=record.text,
                    created_at=record.completed_at or terminal_at,
                    metadata=base_meta,
                    role="assistant",
                )

    def rehydrate(self) -> int:
        """DB から会話と messages を復元する (決定 4.3、起動時のみ呼ぶ)。

        provider session は復元できないため session_id は None のまま。
        _start_turn が session を遅延オープンするので「続けて発言」は可能。
        中断・キャンセルで未完走だった turn は永続化されていないため復元しない。
        返り値は復元した会話数。
        """
        store = self._conversation_store
        if store is None:
            return 0
        restored = 0
        for conversation in store.load():
            if conversation.conversation_id in self._threads:
                continue
            thread_id = conversation.conversation_id
            self._threads[thread_id] = Thread(
                created_at=conversation.created_at,
                model=conversation.model or self._settings.model,
                session_id=None,
                thread_id=thread_id,
                title=conversation.title,
            )
            self._logs.start_conversation(thread_id, title=conversation.title)
            self._restore_messages(thread_id, conversation.messages)
            restored += 1
        return restored

    def _restore_messages(
        self, thread_id: str, messages: Sequence[StoredMessage]
    ) -> None:
        """messages 行をメモリ構造 (message 列 + turn 台帳) へ replay する。"""
        pending_user: StoredMessage | None = None
        pending_text = ""
        pending_message_id = ""

        def flush() -> None:
            nonlocal pending_user, pending_text, pending_message_id
            if pending_user is None:
                return
            turn_id = str(pending_user.metadata.get("turn_id", ""))
            if not turn_id:
                pending_user = None
                return
            stop_reason = str(pending_user.metadata.get("stop_reason") or "end_turn")
            completed_at = str(
                pending_user.metadata.get("terminal_at") or pending_user.created_at
            )
            self._logs.restore_turn(
                assistant_text=pending_text,
                completed_at=completed_at,
                conversation_id=thread_id,
                message_id=pending_message_id,
                started_at=pending_user.created_at,
                stop_reason=stop_reason,
                turn_id=turn_id,
                user_text=pending_user.content,
            )
            record = _TurnRecord(
                completed_at=completed_at,
                conversation_id=thread_id,
                created_at=pending_user.created_at,
                session_id=None,
                stop_reason=stop_reason,
                text=pending_text,
                turn_id=turn_id,
            )
            self._turns.setdefault(thread_id, []).append(record)
            self._turn_by_id[turn_id] = record
            # 復元会話の transcript は frame replay で描画されるため、終端 turn の
            # frame を決まった順で再払い出す (決定 4.7: 再起動後も会話本文を残す).
            thread = self._threads.get(thread_id)
            if thread is not None:
                self._publish_monitor(
                    thread,
                    MonitorEventType.AGENT_RUN_STARTED,
                    {
                        "text": pending_user.content,
                        "input_preview": pending_user.content,
                    },
                    turn_id=turn_id,
                )
                if pending_message_id:
                    # 復元 frame の本文は frontend の frame 正規化が読む
                    # text_preview でも保持する (通常 stream と違い delta が無いため).
                    self._publish_monitor(
                        thread,
                        MonitorEventType.MESSAGE_COMPLETE,
                        {
                            "message_id": pending_message_id,
                            "text": pending_text,
                            "text_preview": pending_text,
                        },
                        turn_id=turn_id,
                    )
                self._publish_monitor(
                    thread,
                    MonitorEventType.RUN_FINISHED,
                    {
                        "message_id": pending_message_id or None,
                        "session_id": None,
                        "stop_reason": stop_reason,
                        "timed_out": False,
                    },
                    turn_id=turn_id,
                )
            pending_user = None
            pending_text = ""
            pending_message_id = ""

        for message in messages:
            turn_id = message.metadata.get("turn_id")
            if message.role == "user" and turn_id:
                flush()
                pending_user = message
            elif (
                message.role == "assistant"
                and pending_user is not None
                and turn_id == pending_user.metadata.get("turn_id")
            ):
                # turn を又がない assistant 行 (fork 由来想定) は本文へ足さない
                pending_text = message.content
                pending_message_id = message.message_id
            self._append_message(
                thread_id,
                {
                    "created_at": message.created_at,
                    "role": message.role,
                    "source": str(message.metadata.get("source", "chat")),
                    "text": message.content,
                    **({"turn_id": turn_id} if turn_id else {}),
                },
            )
        flush()

    def _frame_history(self, thread_id: str) -> deque[dict[str, Any]]:
        history = self._frames.get(thread_id)
        if history is None:
            history = deque(maxlen=max(self._settings.max_frames_per_thread, 1))
            self._frames[thread_id] = history
        return history

    def _require_turn_capacity(self, thread: Thread) -> None:
        """新しいターンを開始して良いか max_concurrent_turns で確かめる (§4/§7).

        thread 単位の busy と service 全体の同時実行上限を順に確かめる。ターン
        開始そのものは Phase 1 側実装のため、ここでは受け入れ可否だけを契約
        通りの exception で断る。

        Args:
            thread: ターンを開始しようとしている thread.

        Raises:
            TurnInProgressError: 同じ thread ですでにターンが動いている場合 (409)。
            ConcurrencyLimitError: 同時実行ターンが上限へ達している場合 (429)。
        """
        running_turn_id = self._active_turns.get(thread.thread_id)
        if running_turn_id is not None:
            raise TurnInProgressError(turn_id=running_turn_id)
        if len(self._active_turns) >= self._max_concurrent_turns:
            raise ConcurrencyLimitError(
                running_turn_ids=sorted(self._active_turns.values())
            )

    def _publish_monitor(
        self,
        thread: Thread,
        event_type: MonitorEventType | str,
        payload: Mapping[str, Any] | None = None,
        *,
        turn_id: str | None = None,
    ) -> dict[str, Any]:
        """thread frame series 起点で frame を払い出し hub と購読先へ配る.

        seq は thread 内で単調 increasing (contract §1)。hub 側の write は monitor
        SSE 用の写しで、同じ event_id を保つため UI は dedupe / merge で join できる。
        hub には nested ではなく merged 形 (README §10.3 の平文 payload) で書く。
        """
        body = dict(payload or {})
        resolved_turn = (
            turn_id if turn_id is not None else self._active_turns.get(thread.thread_id)
        )
        event = self._hub.publish(
            event_type,
            conversation_id=thread.thread_id,
            frame_style="merged",
            session_id=thread.session_id,
            payload=body,
            turn_id=resolved_turn,
        )
        frame_dict = frame(
            event.event_type,
            seq=self._next_frame_seq(thread.thread_id),
            conversation_id=thread.thread_id,
            created_at=event.created_at,
            event_id=event.event_id,
            payload=body,
            session_id=thread.session_id,
            thread_id=thread.thread_id,
            turn_id=resolved_turn,
        )
        tool_call_id = body.get("tool_call_id")
        if isinstance(tool_call_id, str) and tool_call_id:
            # UI / tool_calls_by_turn は frame を直読みするため payload を足す.
            frame_dict["tool_call_id"] = tool_call_id
        self._frame_history(thread.thread_id).append(frame_dict)
        if frame_dict["event_type"] in TERMINAL_FRAME_EVENTS:
            self._finalize_turn_judgment(thread, frame_dict)
        for subscription in list(self._subscriptions.get(thread.thread_id, ())):
            queue = subscription.frames
            if queue.full():
                # ring buffer と同じ truncation semantics で最新 frame を保つ.
                with contextlib.suppress(asyncio.QueueEmpty):
                    queue.get_nowait()
            with contextlib.suppress(asyncio.QueueFull):
                queue.put_nowait(dict(frame_dict))
        return frame_dict

    def _on_approval_publish(self, record: PermissionRecord) -> None:
        self._approvals.on_publish(record)
        self._bridge_approval_frame(MonitorEventType.APPROVAL_REQUESTED, record)

    def _on_approval_resolve(
        self,
        record: PermissionRecord,
        *,
        resolved_by: str,
    ) -> None:
        self._approvals.on_resolve(record, resolved_by=resolved_by)
        self._bridge_approval_frame(
            MonitorEventType.APPROVAL_RESOLVED,
            record,
            action=resolved_by,
        )

    def _bridge_approval_frame(
        self,
        event_type: MonitorEventType,
        record: PermissionRecord,
        *,
        action: str | None = None,
    ) -> None:
        """承認 frame を対応スレッドの series にも配信する.

        ApprovalBroadcaster は MonitorHub 専用なので AG-UI のスレッド購読へ
        届かない. payload は broadcaster と同一 shape (nested approval) で
        reducer の recordApproval が読む form に揃える.
        """
        thread_id = self._sessions.get(record.prompt.session_id)
        if thread_id is None:
            return
        thread = self._threads.get(thread_id)
        if thread is None:
            return
        payload: dict[str, Any] = {"approval": record.to_dict()}
        if action is not None:
            payload["action"] = action
        self._publish_monitor(thread, event_type, payload)

    def _next_frame_seq(self, thread_id: str) -> int:
        seq = self._seq.get(thread_id, 0) + 1
        self._seq[thread_id] = seq
        return seq

    def _finalize_turn_judgment(
        self, thread: Thread, frame_dict: dict[str, Any]
    ) -> None:
        """terminal frame でターン中の判断ログを judgment_logs へ 1 行保存する (§11.6).

        pump 未実装のため message_id は未解決のまま残り、frame の turn_id を
        代用に使う (contract §7 既定の session 解決待ちと同じ扱い)。
        """
        turn_id = frame_dict.get("turn_id")
        if not isinstance(turn_id, str) or not turn_id:
            return
        record = self._turn_by_id.get(turn_id)
        conversation_id = (
            record.conversation_id if record is not None else thread.thread_id
        )
        message_id = frame_dict["payload"].get("message_id")
        self.finalize_turn_judgment(
            conversation_id,
            turn_id,
            message_id=message_id if isinstance(message_id, str) else None,
            model=thread.model,
        )

    def finalize_turn_judgment(
        self,
        conversation_id: str,
        turn_key: str,
        *,
        message_id: str | None = None,
        model: str | None = None,
    ) -> int | None:
        """recorder 蓄積を judgment_logs へ書き、行 id を返す (蓄積なしは None)."""
        applied = self._turn_judgments.take(turn_key)
        if not applied:
            return None
        return self._judgment_logs.record(
            conversation_id=conversation_id,
            message_id=message_id,
            applied_rules=applied,
            provider=self._settings.provider.value,
            model=model,
        )

    def _rule_tool_names(self) -> Sequence[str] | None:
        """demo ルール tool を session へ載せるか (§7 DEMO_RULE_TOOLS)."""
        return None if self._settings.demo_rule_tools else ()

    def frames(self, thread_id: str, *, after_seq: int = 0) -> list[dict[str, Any]]:
        """thread frame series の seq > after_seq を時順で返す (§4 events replay)."""
        thread = self._require_thread(thread_id)
        return [
            dict(frame_item)
            for frame_item in self._frames.get(thread.thread_id, ())
            if int(frame_item["seq"]) > after_seq
        ]

    def monitor_frames(self, thread: Thread) -> list[dict[str, Any]]:
        """snapshot の session_events へ出す lifecycle / ルール frame だけ抽出する."""
        return [
            frame_item
            for frame_item in self.frames(thread.thread_id)
            if frame_item["event_type"] in SESSION_EVENT_FRAME_TYPES
        ]

    def context_usage(self, thread: Thread) -> dict[str, Any]:
        """thread frame series と turn record から §6 の usage 集計を作る.

        turn record が usage を持つ場合はそれを正本とし、frame 側の usage は record
        未踏の turn 分だけ補う (§6 二重集計回避)。
        """
        turns = [record.to_dict() for record in self._turns.get(thread.thread_id, ())]
        reported = {
            record["turn_id"]
            for record in turns
            if isinstance(record.get("usage"), Mapping)
        }
        usages: list[Mapping[str, Any]] = []
        for frame_item in self.frames(thread.thread_id):
            if frame_item["event_type"] != MonitorEventType.RUN_FINISHED:
                continue
            payload_usage = frame_item["payload"].get("usage")
            if not isinstance(payload_usage, Mapping):
                continue
            if frame_item["turn_id"] in reported:
                continue
            usages.append(dict(payload_usage))
        return format_context_usage(
            session_id=thread.session_id or "",
            turns=turns,
            usages=usages,
        )

    async def subscribe_frames(
        self,
        thread_id: str,
        *,
        next_seq: int = 0,
        turn_id: str | None = None,
    ) -> AsyncIterator[dict[str, Any]]:
        """thread frame series を replay → live で購読する (GET .../events SSE 部材)."""
        thread = self._require_thread(thread_id)
        limit = max(self._settings.max_frames_per_thread, 1)
        subscription = TurnSubscription(
            frames=asyncio.Queue(maxsize=limit),
            next_seq=next_seq,
            queue_limit=limit,
            thread_id=thread_id,
        )
        self._subscriptions.setdefault(thread_id, []).append(subscription)
        self._queues[thread_id] = subscription.frames
        last_seq = next_seq
        try:
            for frame_item in self.frames(thread_id, after_seq=next_seq):
                if (
                    turn_id is not None
                    and frame_item.get("turn_id") is not None
                    and frame_item["turn_id"] != turn_id
                ):
                    continue
                last_seq = int(frame_item["seq"])
                subscription.next_seq = last_seq
                yield frame_item
            while True:
                if self._monitor_heartbeat > 0:
                    try:
                        frame_item = await asyncio.wait_for(
                            subscription.frames.get(), timeout=self._monitor_heartbeat
                        )
                    except TimeoutError:
                        frame_item = self._heartbeat_frame(thread)
                else:
                    frame_item = await subscription.frames.get()
                seq = int(frame_item["seq"])
                if seq <= last_seq:
                    # heartbeat 配給で自分に再入った分は seq で捨てる.
                    continue
                frame_turn = frame_item.get("turn_id")
                if (
                    turn_id is not None
                    and frame_turn is not None
                    and frame_turn != turn_id
                ):
                    continue
                last_seq = seq
                subscription.next_seq = seq
                yield frame_item
        finally:
            subscriptions = self._subscriptions.get(thread_id)
            if subscriptions is not None:
                with contextlib.suppress(ValueError):
                    subscriptions.remove(subscription)
                if not subscriptions:
                    self._subscriptions.pop(thread_id, None)
            if self._queues.get(thread_id) is subscription.frames:
                self._queues.pop(thread_id, None)
            subscription.next_seq = last_seq

    def _heartbeat_frame(self, thread: Thread) -> dict[str, Any]:
        """無動作 session でも stream を閉じないための heartbeat frame (§2 / §10.3)."""
        pending = self.pending_approvals(thread_id=thread.thread_id)
        return self._publish_monitor(
            thread,
            MonitorEventType.HEARTBEAT,
            {
                "active_turn_id": self._active_turns.get(thread.thread_id),
                "conversation_id": thread.thread_id,
                "pending_approval_ids": [item["approval_id"] for item in pending],
                "session_id": thread.session_id,
                "status": "active",
                "timestamp": tokyo_iso(),
            },
        )

    # ------------------------------------------------------------------ sessions

    async def _open_session(
        self, conversation_id: str, *, model: str | None = None
    ) -> str:
        """provider に session を作らせ thread と hub / tool ctx を結ぶ."""
        if self._owns_runtime and not self._runtime.started:
            # start() を呼んでいなくても thread を作れる (HTTP 層 start 前でも動く).
            await self._runtime.start()
        if self._settings.agent_rule_tools and not self._settings.demo_rule_tools:
            tool_ctx: RuleToolContext | AgentRuleContext = AgentRuleContext(
                audit=self._audit,
                broker=self._broker,
                conversation_id=conversation_id,
                db_path=self._settings.database_path,
                rules_root=self._settings.rules_dir,
                judgment_recorder=self._turn_judgments,
            )
            tools = build_agent_rule_tools(tool_ctx)
        else:
            tool_ctx = RuleToolContext(
                audit=self._audit,
                broker=self._broker,
                conversation_id=conversation_id,
                judgments=self._judgments,
                store=self._rules,
            )
            tools = build_rule_tools(tool_ctx, only=self._rule_tool_names())
        handle = await self._runtime.create_session(
            model=model or self._settings.model,
            system_message=HOUSEHOLD_ADVISOR_SYSTEM_MESSAGE,
            tools=tools,
        )
        self._sessions[handle.session_id] = conversation_id
        self._hub.bind_session(
            session_id=handle.session_id,
            conversation_id=conversation_id,
        )
        tool_ctx.bind_session(handle.session_id)
        self._tool_ctx[handle.session_id] = tool_ctx
        self._session_activity[conversation_id] = tokyo_iso()
        return handle.session_id

    def tool_capabilities(self) -> list[dict[str, Any]]:
        """provider を起動せずに登録 tool の capabilities 一覧を返す (決定 3.4).

        ``_open_session`` と同じ分岐で CustomToolDeclaration だけは作る。
        conversation_id は placeholder で handler は実行しないため副作用はない。
        """
        placeholder = "__capabilities__"
        if self._settings.agent_rule_tools and not self._settings.demo_rule_tools:
            ctx: RuleToolContext | AgentRuleContext = AgentRuleContext(
                audit=self._audit,
                broker=self._broker,
                conversation_id=placeholder,
                db_path=self._settings.database_path,
                rules_root=self._settings.rules_dir,
                judgment_recorder=self._turn_judgments,
            )
            tools = build_agent_rule_tools(ctx)
        else:
            ctx = RuleToolContext(
                audit=self._audit,
                broker=self._broker,
                conversation_id=placeholder,
                judgments=self._judgments,
                store=self._rules,
            )
            tools = build_rule_tools(ctx, only=self._rule_tool_names())
        return [
            {
                "approval_mode": tool.approval_mode,
                "description": tool.description,
                "name": tool.name,
                "parameters": dict(tool.parameters or {}),
            }
            for tool in tools
        ]

    # ------------------------------------------------------------------ threads

    async def create_thread(
        self,
        *,
        title: str | None = None,
        thread_id: str | None = None,
        model: str | None = None,
        forked_from: str | None = None,
    ) -> Thread:
        conversation_id = thread_id or self._logs.new_conversation_id()
        if (
            conversation_id in self._threads
            and not self._threads[conversation_id].closed
        ):
            return self._threads[conversation_id]
        session_id = await self._open_session(conversation_id, model=model)
        thread = Thread(
            created_at=tokyo_iso(),
            forked_from=forked_from,
            model=model or self._settings.model,
            session_id=session_id,
            thread_id=conversation_id,
            title=title or DEFAULT_TITLE,
        )
        self._threads[conversation_id] = thread
        self._sessions[session_id] = conversation_id
        self._logs.start_conversation(conversation_id, title=thread.title)
        self._persist_thread_created(thread)
        # 契約 決定 4.4: セッション 作成 は kind=session / actor=family で 監査。
        self._audit.record(
            action="session_created",
            actor="family",
            kind="session",
            target=conversation_id,
        )
        self._hub.bind_session(conversation_id=conversation_id, session_id=session_id)
        self._publish_monitor(
            thread,
            MonitorEventType.SESSION_CREATED,
            {"session_id": session_id, "title": thread.title},
        )
        return thread

    async def close_thread(self, thread_id: str) -> Thread:
        thread = self._require_thread(thread_id)
        if thread.closed:
            return thread
        task = self._active_pumps.pop(thread_id, None)
        if task is not None:
            task.cancel()
        self._hub.set_current_turn(session_id=thread.session_id, turn_id=None)
        if thread.session_id is not None:
            self._broker.mark_stale(thread.session_id)
            with contextlib.suppress(Exception):
                await self._runtime.close_session(thread.session_id)
            self._sessions.pop(thread.session_id, None)
        thread.closed = True
        thread.closed_at = tokyo_iso()
        self._hub.unbind_session(session_id=thread.session_id)
        self._publish_monitor(
            thread,
            MonitorEventType.SESSION_CLOSED,
            {"session_id": thread.session_id},
        )
        # 契約 決定 4.4: DELETE endpoint (= close) を セッション 削除 と みなし、
        # kind=session / actor=family で 監査 する。
        self._audit.record(
            action="session_deleted",
            actor="family",
            kind="session",
            target=thread_id,
        )
        return thread

    async def delete_thread(self, thread_id: str) -> None:
        await self.close_thread(thread_id)
        self._persist_thread_deleted(thread_id)
        if thread_id in self._threads:
            self._threads[thread_id].closed_at = (
                self._threads[thread_id].closed_at or tokyo_iso()
            )

    async def fork_thread(
        self,
        thread_id: str,
        *,
        title: str | None = None,
        from_seq: int = 0,
    ) -> Thread:
        """§10 の fork (message replay で fork 前の文脈を新しい session へ複製)."""
        source = self._require_thread(thread_id)
        messages = [
            m for m in self._messages.get(thread_id, []) if m["seq"] >= from_seq
        ]
        forked = await self.create_thread(
            title=title or f"{source.title} (fork)", model=source.model
        )
        forked.forked_from = thread_id
        replayed = 0
        for message in messages:
            if message["role"] != "user":
                continue
            record = self._logs.record_message(
                conversation_id=forked.thread_id,
                content=message["text"],
                role="user",
                source="fork",
            )
            entry = self._append_message(forked.thread_id, record)
            self._persist_forked_message(forked.thread_id, entry)
            replayed += 1
        self._publish_monitor(
            forked,
            MonitorEventType.SESSION_FORKED,
            {"replayed_messages": replayed, "source_thread_id": thread_id},
        )
        return forked

    def rename_thread(self, thread_id: str, title: str) -> Thread:
        thread = self._require_thread(thread_id)
        thread.title = title
        self._logs.rename_conversation(thread_id, title)
        self._persist_thread_renamed(thread_id, title)
        # 契約 決定 4.4: セッション リネーム は kind=session / actor=family で 監査。
        self._audit.record(
            action="session_renamed",
            actor="family",
            kind="session",
            target=thread_id,
        )
        self._publish_monitor(
            thread, MonitorEventType.SESSION_EVENT_RECORDED, {"title": title}
        )
        return thread

    def threads(self) -> list[Thread]:
        return sorted(self._threads.values(), key=lambda t: t.created_at)

    def thread(self, thread_id: str) -> Thread:
        return self._require_thread(thread_id)

    def turn_count(self, thread_id: str) -> int:
        return len(self._turns.get(thread_id, ()))

    def active_turn_id(self, thread_id: str) -> str | None:
        """実行中 turn があればその id (§4 events queue の待ち合わせ用)."""
        self._require_thread(thread_id)
        return self._active_turns.get(thread_id)

    async def health(self, thread_id: str | None = None) -> dict[str, Any]:
        """runtime の起動状態 (+ 必要なら thread に紐づく実行中 turn 情報)."""
        agent = await self._runtime.health_check()
        health: dict[str, Any] = {
            "detail": agent.detail,
            "model": agent.model,
            "provider": agent.provider,
            "ready": agent.ready,
            "sessions": agent.sessions,
        }
        if thread_id is not None:
            thread = self._require_thread(thread_id)
            health["running_turn_id"] = self._active_turns.get(thread_id)
            health["session_id"] = thread.session_id
        return health

    @property
    def judgments(self) -> JudgmentStore:
        """turn 記録と同じ JudgmentStore (决定 3.5 の HTTP surface と共有)."""
        return self._judgments

    def monitor_health(self) -> dict[str, Any]:
        """monitor hub の健全性 (Phase 3 决定 3.5、per-session は Phase 4)."""
        return {
            "healthy": True,
            "hub": {
                "replay_limit": self._hub.replay_limit,
                "subscribers": self._hub.subscription_count(),
            },
        }

    def snapshot(self, thread_id: str) -> dict[str, Any]:
        thread = self._require_thread(thread_id)
        frames = self.frames(thread_id)
        grouped = group_by_turn(frames)
        turns = [t.to_dict() for t in self._turns.get(thread_id, [])]
        approvals = [record.to_dict() for record in self._broker.approvals()]
        latest = latest_status_by_turn(frames)
        return {
            "approvals": approvals,
            "context_usage": self.context_usage(thread),
            "frames": frames,
            "latest_status_by_turn": latest,
            "messages": list(self._messages.get(thread_id, [])),
            "session": thread.to_dict(),
            "session_events": self.monitor_frames(thread),
            "tool_calls_by_turn": {
                turn_id: [f for f in items if f.get("tool_call_id") is not None]
                for turn_id, items in grouped.items()
            },
            "turns": turns,
        }

    # ------------------------------------------------------------------ turns

    async def run_turn(
        self,
        thread_id: str,
        text: str,
        *,
        turn_id: str | None = None,
    ) -> AsyncIterator[dict[str, Any]]:
        """1 turn を実行し frame series を yield する（terminal frame で閉じる）."""
        thread = self._require_thread(thread_id)
        self._require_turn_capacity(thread)
        started = await self._start_turn(thread, text, turn_id=turn_id)
        yield started
        async for frame_item in self.subscribe_frames(
            thread_id,
            next_seq=int(started["seq"]) + 1,
            turn_id=started["turn_id"],
        ):
            if frame_item["event_type"] == MonitorEventType.HEARTBEAT:
                continue
            yield frame_item
            if (
                frame_item.get("turn_id") == started["turn_id"]
                and frame_item["event_type"] in TERMINAL_FRAME_EVENTS
            ):
                return

    async def post_turn(
        self, thread_id: str, text: str, *, turn_id: str | None = None
    ) -> dict[str, Any]:
        """background pump で turn を走らせ、起跑 frame dict を返す（SSE client 用）."""
        thread = self._require_thread(thread_id)
        self._require_turn_capacity(thread)
        return await self._start_turn(thread, text, turn_id=turn_id)

    async def _start_turn(
        self,
        thread: Thread,
        text: str,
        *,
        turn_id: str | None = None,
    ) -> dict[str, Any]:
        """ConversationLog で turn を採番し background pump を起動する (§7.1).

        queued → started の ledger 更新と AGENT_RUN_STARTED frame の起跑までを
        行い、runtime stream の消費と terminal frame は ``_pump_turn`` task が
        担う。busy / 上限 / closed / turn_id 衝突は契約通りの exception で断る。
        """
        if thread.closed:
            msg = f"closed thread では turn を開始できません: {thread.thread_id}"
            raise ThreadClosedError(msg, thread_id=thread.thread_id)
        if not text.strip():
            msg = "text は必須です (空は受け付けません)"
            raise InvalidRequestError(msg)
        self._require_turn_capacity(thread)

        session_id = thread.session_id
        if session_id is None:
            session_id = await self._open_session(thread.thread_id, model=thread.model)
            thread.session_id = session_id

        ledger_turn = self._logs.queue_turn(
            conversation_id=thread.thread_id,
            user_text=text,
            turn_id=turn_id,
            session_id=session_id,
        )
        ledger_turn = self._logs.mark_started(ledger_turn.turn_id)

        record = _TurnRecord(
            conversation_id=thread.thread_id,
            session_id=session_id,
            text="",
            turn_id=ledger_turn.turn_id,
        )
        self._turns.setdefault(thread.thread_id, []).append(record)
        self._turn_by_id[record.turn_id] = record
        self._append_message(
            thread.thread_id,
            {
                "role": "user",
                "source": "chat",
                "text": text,
                "turn_id": record.turn_id,
            },
        )
        tool_ctx = self._tool_ctx.get(session_id)
        if isinstance(tool_ctx, AgentRuleContext):
            # 判断ログ (§11.6) を turn_id key で terminal frame から引けるように結ぶ.
            tool_ctx.turn_key = record.turn_id

        self._active_turns[thread.thread_id] = record.turn_id
        self._session_activity[thread.thread_id] = tokyo_iso()
        self._hub.set_current_turn(session_id=session_id, turn_id=record.turn_id)
        started = self._publish_monitor(
            thread,
            MonitorEventType.AGENT_RUN_STARTED,
            # input_preview は Transcript の user 発言描画が読む key (決定 4.5).
            {"text": text, "input_preview": text},
            turn_id=record.turn_id,
        )
        # _active_turns 登録後に task を起動し、finally の掃除と競合させない.
        self._active_pumps[thread.thread_id] = asyncio.create_task(
            self._pump_turn(thread, record, user_text=text),
            name=f"turn-pump:{thread.thread_id}:{record.turn_id}",
        )
        return started

    async def _pump_turn(
        self, thread: Thread, record: _TurnRecord, *, user_text: str
    ) -> None:
        """runtime stream を消費して frame を fan-out し ledger を閉じる (§7.1).

        assistant delta / tool call / permission / error を monitor frame へ写し、
        terminal では MESSAGE_COMPLETE → ERROR → RUN_FINISHED の順で publishes する。
        cancel_turn からの task.cancel() では ledger を interrupted 化して抜ける
        (RUN_CANCELLED frame 自体は cancel_turn 側が払う)。
        """
        thread_id = record.conversation_id
        turn_id = record.turn_id
        session_id = record.session_id or ""
        state = _PumpState()
        timed_out = False
        try:
            try:
                async with asyncio.timeout(self._settings.turn_timeout_seconds):
                    await self._consume_stream(
                        thread,
                        record,
                        state,
                        session_id=session_id,
                        user_text=user_text,
                    )
            except TimeoutError:
                timed_out = True
                state.stop_reason = "turn_timeout"
                state.error_payload = {
                    "code": "turn_timeout",
                    "error_type": "turn_timeout",
                    "message": (
                        f"turn が {self._settings.turn_timeout_seconds}s を超過し"
                        "たため中断しました"
                    ),
                    "recoverable": False,
                }
                with contextlib.suppress(Exception):
                    await self._runtime.interrupt_session(session_id)
        except asyncio.CancelledError:
            # cancel_turn / stop() 由来。ledger を interrupted にして抜ける。
            ledger = self._logs.get_turn(turn_id)
            if ledger is not None and ledger.status not in {
                "completed",
                "interrupted",
                "failed",
            }:
                with contextlib.suppress(Exception):
                    self._logs.interrupt_turn(turn_id)
            raise
        finally:
            if self._active_turns.get(thread_id) == turn_id:
                self._active_turns.pop(thread_id, None)
            if self._active_pumps.get(thread_id) is asyncio.current_task():
                self._active_pumps.pop(thread_id, None)
            self._hub.set_current_turn(session_id=session_id, turn_id=None)
            self._session_activity[thread_id] = tokyo_iso()

        self._finish_turn(thread, record, state, timed_out=timed_out)

    async def _consume_stream(
        self,
        thread: Thread,
        record: _TurnRecord,
        state: _PumpState,
        *,
        session_id: str,
        user_text: str,
    ) -> None:
        """runtime stream の event を monitor frame へ写す (terminal で return)."""
        async for event in self._runtime.stream_message(session_id, user_text):
            self._capture_usage(state, event)
            if event.type in (
                AgentEventType.DELTA,
                AgentEventType.REASONING,
                AgentEventType.ASSISTANT_MESSAGE,
            ):
                self._apply_text_event(thread, record, state, event)
            elif event.type in (
                AgentEventType.TOOL_CALL,
                AgentEventType.TOOL_RESULT,
            ):
                self._apply_tool_event(thread, record, state, event)
            elif event.type is AgentEventType.PERMISSION_REQUEST:
                # permission_hook を結んだ構成では broker 側の approval_requested
                # frame が承認 UI を駆動するため、自動解決を騙す通知は出さない。
                # hook 非接続の runtime を注入した構成 (slice A 互換) では従来どおり
                # 自動解決の通知 frame に留める (§12.4)。
                if not self._hitl_hooked:
                    self._publish_monitor(
                        thread,
                        MonitorEventType.PERMISSION_REQUESTED,
                        {
                            "auto_approved": True,
                            "message": f"tool 実行の承認要求: {event.tool_name}",
                            "tool_name": event.tool_name or "",
                        },
                        turn_id=record.turn_id,
                    )
            elif event.type is AgentEventType.SESSION_ERROR:
                state.error_payload = {
                    "code": "provider_session_error",
                    "error_type": event.error_type or "runtime_error",
                    "message": (
                        event.error_message
                        or "provider session で error が発生しました"
                    ),
                    "recoverable": False,
                }
                state.stop_reason = "send_failed"
                return
            elif event.type is AgentEventType.SESSION_IDLE:
                return

    @staticmethod
    def _capture_usage(state: _PumpState, event: AgentEvent) -> None:
        """最初に届いた raw.usage を 1 回だけ保持する (§9.4 context 表示用)."""
        if state.usage is not None:
            return
        raw = event.raw if isinstance(event.raw, Mapping) else {}
        if isinstance(raw.get("usage"), Mapping):
            state.usage = dict(raw["usage"])

    def _apply_text_event(
        self,
        thread: Thread,
        record: _TurnRecord,
        state: _PumpState,
        event: AgentEvent,
    ) -> None:
        """DELTA / REASONING / ASSISTANT_MESSAGE を delta frame へ写す."""
        turn_id = record.turn_id
        if event.type is AgentEventType.DELTA:
            if event.text:
                state.full_text += event.text
                self._logs.append_assistant_text(turn_id, event.text)
                self._publish_monitor(
                    thread,
                    MonitorEventType.ASSISTANT_TEXT_DELTA,
                    {"delta": event.text},
                    turn_id=turn_id,
                )
        elif event.type is AgentEventType.REASONING:
            if event.text:
                self._publish_monitor(
                    thread,
                    MonitorEventType.THINKING_DELTA,
                    {"delta": event.text},
                    turn_id=turn_id,
                )
        else:  # ASSISTANT_MESSAGE
            pending = self._assistant_tail(state.full_text, event.text)
            if pending is not None:
                state.full_text = event.text or ""
                if pending:
                    self._logs.append_assistant_text(turn_id, pending)
                    self._publish_monitor(
                        thread,
                        MonitorEventType.ASSISTANT_TEXT_DELTA,
                        {"delta": pending},
                        turn_id=turn_id,
                    )

    def _apply_tool_event(
        self,
        thread: Thread,
        record: _TurnRecord,
        state: _PumpState,
        event: AgentEvent,
    ) -> None:
        """TOOL_CALL / TOOL_RESULT を tool frame へ写す."""
        turn_id = record.turn_id
        if event.type is AgentEventType.TOOL_CALL:
            state.tool_seq += 1
            entry = self._track_tool_call(
                record, event, turn_id=turn_id, tool_seq=state.tool_seq
            )
            self._publish_monitor(
                thread,
                MonitorEventType.TOOL_CALL_STARTED,
                {
                    "arguments": entry["arguments"],
                    "status": "started",
                    "tool_call_id": str(entry["tool_call_id"]),
                    "tool_name": str(entry["tool_name"]),
                },
                turn_id=turn_id,
            )
        else:
            entry = self._finish_tool_call(record, event)
            self._publish_monitor(
                thread,
                MonitorEventType.TOOL_CALL_COMPLETE,
                {
                    "result": event.raw.get("result")
                    if isinstance(event.raw, Mapping)
                    else None,
                    "status": "complete",
                    "tool_call_id": str(entry["tool_call_id"]),
                    "tool_name": str(entry["tool_name"]),
                },
                turn_id=turn_id,
            )

    def _finish_turn(
        self,
        thread: Thread,
        record: _TurnRecord,
        state: _PumpState,
        *,
        timed_out: bool,
    ) -> None:
        """ledger を terminal 化し MESSAGE_COMPLETE / ERROR / RUN_FINISHED を払う.

        pump が CancelledError で抜けた後は到達しない (raise 済み)。ledger が
        既に terminal (cancel 済 / 二重完了) の場合も何もしない。
        """
        thread_id = record.conversation_id
        turn_id = record.turn_id
        session_id = record.session_id or ""
        ledger = self._logs.get_turn(turn_id)
        if ledger is None or ledger.status not in {"queued", "started"}:
            return

        record.text = state.full_text
        record.stop_reason = state.stop_reason
        record.error = (
            state.error_payload.get("message") if state.error_payload else None
        )
        record.usage = state.usage
        record.completed_at = tokyo_iso()
        message_id = self._record_assistant_message(thread_id, record, ledger)

        self._logs.complete_turn(
            turn_id,
            stop_reason=state.stop_reason,
            error=state.error_payload,
            usage=state.usage,
        )
        self._persist_turn(ledger, record)

        if message_id is not None:
            self._publish_monitor(
                thread,
                MonitorEventType.MESSAGE_COMPLETE,
                {"message_id": message_id, "text": state.full_text},
                turn_id=turn_id,
            )
        if state.error_payload is not None:
            self._publish_monitor(
                thread,
                MonitorEventType.ERROR,
                dict(state.error_payload),
                turn_id=turn_id,
            )
        finished_payload: dict[str, Any] = {
            "message_id": message_id,
            "session_id": session_id,
            "stop_reason": state.stop_reason,
            "timed_out": timed_out,
        }
        if state.usage is not None:
            finished_payload["usage"] = state.usage
            self._last_usage[thread_id] = state.usage
        self._publish_monitor(
            thread,
            MonitorEventType.RUN_FINISHED,
            finished_payload,
            turn_id=turn_id,
        )

    def _record_assistant_message(
        self, thread_id: str, record: _TurnRecord, ledger: ConversationTurn
    ) -> str | None:
        """assistant 発話を message log に足して message_id を返す (空 text は None)."""
        if not record.text:
            return None
        entry = self._append_message(
            thread_id,
            {
                "role": "assistant",
                "source": "chat",
                "text": record.text,
                "turn_id": record.turn_id,
            },
        )
        message_id = f"{thread_id}:m{entry['seq']}"
        ledger.message_id = message_id
        if ledger.tool_calls:
            record_tool_ids = {
                str(item.get("tool_call_id")) for item in record.tool_calls
            }
            ledger.tool_call_refs = [
                ref for ref in ledger.tool_call_refs if ref in record_tool_ids
            ] or ledger.tool_call_refs
        return message_id

    @staticmethod
    def _assistant_tail(accumulated: str, whole: str | None) -> str | None:
        """ASSISTANT_MESSAGE が delta 済みの先頭続きなら差分、同一なら None を返す."""
        if whole is None or whole == accumulated:
            return None
        if whole.startswith(accumulated):
            return whole[len(accumulated) :]
        return whole

    def _track_tool_call(
        self,
        record: _TurnRecord,
        event: AgentEvent,
        *,
        turn_id: str,
        tool_seq: int,
    ) -> dict[str, Any]:
        """TOOL_CALL を turn record と ConversationLog の ledger へ登録する."""
        raw = event.raw if isinstance(event.raw, Mapping) else {}
        tool_call_id = str(raw.get("tool_call_id") or f"{turn_id}:tool{tool_seq}")
        entry: dict[str, Any] = {
            "tool_call_id": tool_call_id,
            "tool_name": event.tool_name or "",
            "arguments": event.tool_arguments,
            "status": "started",
        }
        record.tool_calls.append(entry)
        record.tool_calls_by_id[tool_call_id] = entry
        ledger = self._logs.get_turn(turn_id)
        if ledger is not None:
            ledger.tool_calls[tool_call_id] = dict(entry)
            ledger.tool_call_refs.append(tool_call_id)
        return entry

    def _finish_tool_call(
        self, record: _TurnRecord, event: AgentEvent
    ) -> dict[str, Any]:
        """TOOL_RESULT を対応する tool call record へ反映する."""
        raw = event.raw if isinstance(event.raw, Mapping) else {}
        tool_call_id = raw.get("tool_call_id")
        entry: dict[str, Any] | None = None
        if isinstance(tool_call_id, str):
            entry = record.tool_calls_by_id.get(tool_call_id)
        if entry is None:
            # id を返さない runtime では最後の started call を結ぶ.
            for candidate in reversed(record.tool_calls):
                if candidate.get("status") == "started":
                    entry = candidate
                    break
        if entry is None:
            entry = self._track_tool_call(
                record, event, turn_id=record.turn_id, tool_seq=len(record.tool_calls)
            )
        entry["status"] = "complete"
        ledger = self._logs.get_turn(record.turn_id)
        if ledger is not None:
            known = ledger.tool_calls.get(str(entry["tool_call_id"]))
            if isinstance(known, dict):
                known["status"] = "complete"
        return entry

    async def subscribe_run(
        self,
        thread_id: str,
        *,
        next_seq: int = 0,
        turn_id: str | None = None,
        stop_at_terminal: bool = True,
        max_frames: int | None = None,
    ) -> AsyncIterator[dict[str, Any]]:
        """run 系列 frame を replay + live で購読する（AG-UI run SSE 用）."""
        thread = self._require_thread(thread_id)
        limit = (
            max_frames
            if max_frames is not None
            else self._settings.max_frames_per_thread
        )
        count = 0
        async for frame_item in self.subscribe_frames(
            thread_id, next_seq=next_seq, turn_id=turn_id
        ):
            if frame_item["event_type"] == MonitorEventType.HEARTBEAT:
                yield frame_item
                continue
            yield frame_item
            count += 1
            if (
                stop_at_terminal
                and frame_item.get("turn_id") == turn_id
                and frame_item["event_type"] in TERMINAL_FRAME_EVENTS
            ):
                return
            if count >= limit:
                yield self._publish_monitor(
                    thread,
                    MonitorEventType.ERROR,
                    {
                        "code": "max_frames_exceeded",
                        "error_type": "frame_limit_exceeded",
                        "limit": limit,
                        "message": f"frame 上限 {limit} に達したため stream を閉じた",
                        "recoverable": False,
                        "turn_id": turn_id,
                    },
                    turn_id=turn_id,
                )
                return

    async def cancel_turn(
        self, thread_id: str, *, reason: str = "client_disconnected"
    ) -> dict[str, Any]:
        """進行中 turn を中断し cancel frame を返す（README §10.3 クライアント切断）."""
        thread = self._require_thread(thread_id)
        turn_id = self._active_turns.get(thread_id)
        if turn_id is None:
            msg = f"進行中 turn がありません: {thread_id}"
            raise UnknownTurnError(msg)
        record = self._turn_by_id.get(turn_id)
        if record is not None:
            record.cancel_reason = reason
        # 割込直後の再 POST が 409 にならないよう、pump 終了を待たず即時解除する
        if self._active_turns.get(thread_id) == turn_id:
            self._active_turns.pop(thread_id, None)
        task = self._active_pumps.pop(thread_id, None)
        if task is not None:
            task.cancel()
        if thread.session_id is not None:
            for approval in self._broker.approvals(session_id=thread.session_id):
                if approval.status == "pending":
                    with contextlib.suppress(Exception):
                        await self._broker.resolve_permission(
                            approval.approval_id,
                            approved=False,
                            decided_by="turn-cancelled",
                            feedback=f"turn を中断 ({reason})",
                        )
            with contextlib.suppress(Exception):
                await self._runtime.interrupt_session(thread.session_id)
        return self._publish_monitor(
            thread,
            MonitorEventType.RUN_CANCELLED,
            {
                "message": f"turn を中断した: {reason}",
                "reason": reason,
                "session_id": thread.session_id,
                "turn_id": turn_id,
            },
            turn_id=turn_id,
        )

    # ------------------------------------------------------------------ HITL 承認

    def approvals(
        self, *, thread_id: str | None = None, status: str | None = None
    ) -> list[dict[str, Any]]:
        """PermissionBroker の approval record 一覧 (§10.3 /approvals 相当)."""
        session_id = None
        if thread_id is not None:
            session_id = self._require_thread(thread_id).session_id
        records = self._broker.approvals(session_id=session_id)
        out = [record.to_dict() for record in records]
        if status is not None:
            out = [item for item in out if item["status"] == status]
        return out

    def pending_approvals(
        self, *, thread_id: str | None = None
    ) -> list[dict[str, Any]]:
        return self.approvals(thread_id=thread_id, status="pending")

    def approval(self, approval_id: str) -> dict[str, Any]:
        record = self._broker.get_approval(approval_id)
        if record is None:
            raise UnknownApprovalError(approval_id=approval_id)
        return record.to_dict()

    async def resolve_approval(
        self,
        approval_id: str,
        *,
        approved: bool,
        decided_by: str = "family",
        feedback: str | None = None,
    ) -> dict[str, Any]:
        """§9.1 承認待ち list UI / §12.4 human approval の解決経路."""
        if decided_by not in RESOLVERS:
            msg = f"未Known の decided_by: {decided_by}"
            raise UnknownResolverError(msg)
        if self._broker.get_approval(approval_id) is None:
            raise UnknownApprovalError(approval_id=approval_id)
        record = await self._broker.resolve_permission(
            approval_id,
            approved=approved,
            decided_by=decided_by,
            feedback=feedback,
        )
        conversation_id = self._sessions.get(record.prompt.session_id)
        if conversation_id is not None and conversation_id in self._threads:
            # policy-* 等は audit actor 規格に寄せて、元値は detail に残す。
            actor = (
                decided_by
                if decided_by in AUDIT_ACTORS
                else "policy"
                if decided_by.startswith("policy")
                else "system"
            )
            self._audit.record(
                action="approval_resolved" if approved else "approval_rejected",
                actor=actor,
                detail={
                    "approval_id": approval_id,
                    "conversation_id": conversation_id,
                    "decided_by": decided_by,
                    "session_id": record.prompt.session_id,
                    "tool_name": record.prompt.tool_name,
                },
                kind="approval",
                target=approval_id,
            )
        return record.to_dict()

    async def resolve_many(
        self, approval_ids: Iterable[str], *, approved: bool, decided_by: str = "policy"
    ) -> list[dict[str, Any]]:
        """session 断絶/timeout で pending 一括解決（§6.5 stale 処理）."""
        records = await self._broker.resolve_many(
            list(approval_ids), approved=approved, decided_by=decided_by
        )
        return [record.to_dict() for record in records]
