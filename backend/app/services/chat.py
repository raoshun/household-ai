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
from typing import Any

from app.agent import AgentRuntime
from app.agent.events import AgentEventType
from app.agent.permissions import PermissionBroker
from app.clock import tokyo_iso
from app.config import Settings, load_settings
from app.services.advisor import HOUSEHOLD_ADVISOR_SYSTEM_MESSAGE
from app.services.agent_tools import AgentRuleContext, build_agent_rule_tools
from app.services.audit import AuditTrail, ConversationLog, JudgmentStore
from app.services.exceptions import (
    ChatServiceError,
    ConcurrencyLimitError,
    ForkNotFoundError,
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
        monitor_heartbeat_seconds: float | None = None,
    ) -> None:
        self._settings = settings if settings is not None else load_settings()
        self._owns_runtime = runtime is None
        self._runtime = runtime if runtime is not None else AgentRuntime(self._settings)
        # chat glue が呼ぶ approvals(session_id=...) / resolve_permission は
        # permissions_api.PermissionBrokerFacade 側の名前 (§4/§5)。
        self._broker = (
            broker
            if broker is not None
            else PermissionBrokerFacade(
                timeout_seconds=self._settings.permission_timeout_seconds
            )
        )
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
        self._broker.set_listeners(
            on_publish=self._approvals.on_publish,
            on_resolve=self._approvals.on_resolve,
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
        return handle.session_id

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
        return thread

    async def delete_thread(self, thread_id: str) -> None:
        await self.close_thread(thread_id)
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
            self._append_message(forked.thread_id, record)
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
        self._publish_monitor(
            thread, MonitorEventType.SESSION_EVENT_RECORDED, {"title": title}
        )
        return thread

    def threads(self) -> list[Thread]:
        return sorted(self._threads.values(), key=lambda t: t.created_at)

    def thread(self, thread_id: str) -> Thread:
        return self._require_thread(thread_id)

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
            msg = f"approval が見つかりません: {approval_id}"
            raise UnknownApprovalError(msg)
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
            msg = f"approval が見つかりません: {approval_id}"
            raise UnknownApprovalError(msg)
        record = await self._broker.resolve_permission(
            approval_id,
            approved=approved,
            decided_by=decided_by,
            feedback=feedback,
        )
        conversation_id = self._sessions.get(record.session_id)
        if conversation_id is not None and conversation_id in self._threads:
            self._audit.record(
                "approval_resolved" if approved else "approval_rejected",
                actor=decided_by,
                approval_id=approval_id,
                conversation_id=conversation_id,
                session_id=record.session_id,
                tool_name=record.action,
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
