"use client";

/**
 * 1 thread の実行本体: subscribeMonitor で frames を追従し (契約 §3 の
 * 「`POST …/turns` → frames 再購読」に相当)、TranscriptState へ reduce して
 * 表示する。送信は `POST /api/chat/sessions/{thread_id}/turns`、承認解決は
 * `POST /api/approvals/{id}/approve|reject` で、その後の continuance は
 * 既存購読が自動で追う (client 切断 ≠ turn cancel)。
 */
import { useCallback, useEffect, useMemo, useReducer, useRef, useState } from "react";
import {
  applyMonitorFrames,
  createTranscriptState,
  type TranscriptState,
} from "@/lib/agui/reducer";
import type { ApprovalId, ThreadId } from "@/lib/types";
import type { MonitorConnectionStatus } from "@/lib/monitor";
import { Transcript } from "./Transcript";
import { type ChatRuntime, describeError } from "./runtime";
import styles from "./ChatThread.module.css";

const CONNECTION_LABEL: Record<MonitorConnectionStatus, string> = {
  idle: "接続待機",
  connecting: "接続中",
  open: "接続中",
  reconnecting: "再接続中",
  stalled: "応答なし (再接続待ち)",
  closed: "接続終了",
  error: "接続エラー",
};

export interface ChatThreadProps {
  threadId: ThreadId;
  runtime: ChatRuntime;
  /** 送信・承認解決後に thread 一覧の pending 数などへ反映させる。 */
  onSessionsChanged?: () => void;
}

export function ChatThread({ threadId, runtime, onSessionsChanged }: ChatThreadProps) {
  const stateRef = useRef<TranscriptState>(createTranscriptState(threadId));
  const [, bump] = useReducer((x: number) => x + 1, 0);
  const [status, setStatus] = useState<MonitorConnectionStatus>("idle");
  const [streamError, setStreamError] = useState<string | null>(null);
  const [draft, setDraft] = useState("");
  const [sending, setSending] = useState(false);
  const [sendError, setSendError] = useState<string | null>(null);
  const endRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    stateRef.current = createTranscriptState(threadId);
    setStatus("idle");
    setStreamError(null);
    setSendError(null);
    bump();
    const subscription = runtime.subscribeMonitor({
      threadId,
      onFrames: (frames) => {
        stateRef.current = applyMonitorFrames(stateRef.current, frames);
        bump();
      },
      onStatus: (info) => setStatus(info.status),
      onError: (err) => setStreamError(describeError(err)),
    });
    return () => {
      subscription.close();
    };
  }, [threadId, runtime]);

  useEffect(() => {
    endRef.current?.scrollIntoView?.({ behavior: "smooth", block: "end" });
  });

  const send = useCallback(async () => {
    const text = draft.trim();
    if (text === "" || sending) {
      return;
    }
    setSending(true);
    setSendError(null);
    try {
      await runtime.postTurn(threadId, text);
      setDraft("");
      onSessionsChanged?.();
    } catch (err) {
      setSendError(describeError(err));
    } finally {
      setSending(false);
    }
  }, [draft, sending, runtime, threadId, onSessionsChanged]);

  const interrupt = useCallback(async () => {
    setSendError(null);
    try {
      await runtime.interruptTurn(threadId);
      onSessionsChanged?.();
    } catch (err) {
      setSendError(describeError(err));
    }
  }, [runtime, threadId, onSessionsChanged]);

  const resolve = useCallback(
    async (approvalId: ApprovalId, approved: boolean, feedback?: string): Promise<void> => {
      try {
        await runtime.resolveApproval(approvalId, approved, feedback);
        onSessionsChanged?.();
      } catch (err) {
        throw err instanceof Error ? err : new Error(String(err));
      }
    },
    [runtime, onSessionsChanged],
  );

  const state = stateRef.current;
  // state は in-place 変更されるため memo 化しない (bump の再レンダーごとに再計算)。
  const busy = state.turnOrder.some((turnId) => {
    const turn = state.turns.get(turnId);
    return (
      turn !== undefined &&
      turn.status !== "finished" &&
      turn.status !== "cancelled" &&
      turn.status !== "error"
    );
  });

  return (
    <div className={styles.thread}>
      <header className={styles.header}>
        <span className={styles.connection} data-status={status}>
          {CONNECTION_LABEL[status] ?? status}
        </span>
        {streamError ? (
          <span className={styles.streamError} role="alert">
            {streamError}
          </span>
        ) : null}
        <button
          type="button"
          data-variant="danger"
          className={styles.interruptButton}
          disabled={!busy}
          onClick={() => void interrupt()}
        >
          中断
        </button>
      </header>
      <div className={styles.scrollArea}>
        <Transcript state={state} onResolve={resolve} />
        <div ref={endRef} />
      </div>
      <form
        className={styles.composer}
        onSubmit={(event) => {
          event.preventDefault();
          void send();
        }}
      >
        <textarea
          aria-label="メッセージ"
          placeholder="メッセージを入力 (Ctrl+Enter で送信)"
          rows={2}
          value={draft}
          onChange={(event) => setDraft(event.target.value)}
          onKeyDown={(event) => {
            if ((event.ctrlKey || event.metaKey) && event.key === "Enter") {
              event.preventDefault();
              void send();
            }
          }}
        />
        <div className={styles.composerActions}>
          {sendError ? (
            <span className={styles.sendError} role="alert">
              {sendError}
            </span>
          ) : null}
          <button type="submit" data-variant="primary" disabled={sending || draft.trim() === ""}>
            送信
          </button>
        </div>
      </form>
    </div>
  );
}
