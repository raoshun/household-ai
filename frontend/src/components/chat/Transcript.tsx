"use client";

/**
 * スレッド表示 (transcript)。`TranscriptState` から turn 毎に
 * user 発話 (agent_run_started.input_preview) / assistant ストリーミングテキスト /
 * tool_call 進捗 / 承認カードを描画する。
 */
import type { ApprovalId } from "@/lib/types";
import type { ToolCallStatus, TranscriptState, TurnStatus } from "@/lib/agui/reducer";
import { ApprovalCard } from "./ApprovalCard";
import styles from "./Transcript.module.css";

const TURN_STATUS_LABEL: Record<TurnStatus, string | null> = {
  unknown: null,
  queued: "キュー待ち",
  running: "実行中",
  streaming: "生成中",
  awaiting_approval: "承認待ち",
  resuming: "再開中",
  finished: "完了",
  cancelled: "中断しました",
  error: "エラー",
};

const TOOL_STATUS_LABEL: Record<ToolCallStatus, string> = {
  started: "開始",
  streaming: "引数受信中",
  pending_approval: "承認待ち",
  approved_rejected: "可否確定",
  complete: "完了",
  error: "エラー",
};

export function userTextsOfState(state: TranscriptState): Map<string, string> {
  const texts = new Map<string, string>();
  for (const frame of state.frames) {
    if (frame.event_type !== "agent_run_started" || !frame.turn_id) {
      continue;
    }
    const payload = frame.payload as { input_preview?: unknown };
    const preview = typeof payload?.input_preview === "string" ? payload.input_preview : "";
    if (preview !== "") {
      texts.set(frame.turn_id, preview);
    }
  }
  return texts;
}

export interface TranscriptProps {
  state: TranscriptState;
  /** 承認/却下 (feedback 付き可)。解決済み ID の除去は frame 経由。 */
  onResolve: (approvalId: ApprovalId, approved: boolean, feedback?: string) => Promise<void>;
}

export function Transcript({ state, onResolve }: TranscriptProps) {
  // state は applyMonitorFrames が in-place で変更するため useMemo できない (同一参照のまま中身が変わる)。
  const userTexts = userTextsOfState(state);
  const hasContent =
    state.turnOrder.length > 0 ||
    state.pendingApprovalIds.some((id) => !turnOwnsApproval(state, id));

  if (!hasContent) {
    return (
      <div className={styles.empty}>
        <p>メッセージを送信すると、ここに応答が表示されます。</p>
      </div>
    );
  }

  const renderedApprovals = new Set<ApprovalId>();
  return (
    <div className={styles.transcript} aria-live="polite">
      {state.turnOrder.map((turnId) => {
        const turn = state.turns.get(turnId);
        if (!turn) {
          return null;
        }
        const statusLabel = TURN_STATUS_LABEL[turn.status];
        const approvalIds = [...new Set([...turn.pendingApprovalIds, ...turn.pendingPermissionIds])];
        for (const id of approvalIds) {
          renderedApprovals.add(id);
        }
        const userText = userTexts.get(turnId);
        return (
          <section className={styles.turn} key={turnId} data-turn-id={turnId}>
            {userText ? (
              <div className={styles.userMessage} data-role="user">
                {userText}
              </div>
            ) : null}
            <article className={styles.assistantMessage} data-role="assistant">
              {turn.text !== "" ? (
                <pre className={styles.text}>
                  {turn.text}
                  {isStreaming(turn.status) ? <span aria-hidden>▌</span> : null}
                </pre>
              ) : null}
              {turn.toolCalls.map((tool) => (
                <div className={styles.toolCall} key={tool.toolCallId} data-tool={tool.toolName}>
                  <span className={styles.toolName}>{tool.toolName}</span>
                  <span className={styles.toolStatus}>
                    {TOOL_STATUS_LABEL[tool.status] ?? tool.status}
                  </span>
                  {tool.argsText !== "" ? (
                    <details className={styles.toolArgs}>
                      <summary>引数</summary>
                      <code>{tool.argsText}</code>
                    </details>
                  ) : null}
                  {tool.status === "error" && tool.result ? (
                    <div className={styles.toolError}>{String(tool.result)}</div>
                  ) : null}
                </div>
              ))}
              {turn.error ? (
                <div className={styles.turnError} role="alert">
                  {turn.error.message || turn.error.errorType}
                </div>
              ) : null}
              {approvalIds.map((approvalId) => {
                const record = state.approvals.get(approvalId);
                if (!record || record.status !== "pending") {
                  return null;
                }
                return (
                  <ApprovalCard
                    key={approvalId}
                    record={{
                      approval_id: approvalId,
                      tool_name: record.tool_name,
                      arguments: record.arguments,
                      reason: record.reason,
                    }}
                    onSubmit={(approved, feedback) => onResolve(approvalId, approved, feedback)}
                  />
                );
              })}
              {statusLabel !== null ? (
                <div className={styles.turnStatus} data-status={turn.status}>
                  {statusLabel}
                </div>
              ) : null}
            </article>
          </section>
        );
      })}
    </div>
  );
}

function isStreaming(status: TurnStatus): boolean {
  return status === "running" || status === "streaming" || status === "resuming";
}

function turnOwnsApproval(state: TranscriptState, approvalId: ApprovalId): boolean {
  for (const turn of state.turns.values()) {
    if (turn.pendingApprovalIds.includes(approvalId) || turn.pendingPermissionIds.includes(approvalId)) {
      return true;
    }
  }
  return false;
}
