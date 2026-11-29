"use client";

/**
 * スレッド内承認カード (契約 §3 / 決定 3.3)。
 * feedback を添えて `POST /api/approvals/{id}/approve|reject` を叩く。
 * 解決後の continuance は frame 購読側 (ChatThread) が自動で追従する。
 */
import { useState } from "react";
import type { ApprovalRecord } from "@/lib/types";
import styles from "./ApprovalCard.module.css";

export interface ApprovalCardProps {
  record: Pick<ApprovalRecord, "approval_id" | "tool_name" | "arguments" | "reason">;
  /** 解決送信中 true。 */
  onSubmit: (approved: boolean, feedback?: string) => Promise<void>;
}

export function ApprovalCard({ record, onSubmit }: ApprovalCardProps) {
  const [feedback, setFeedback] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const submit = async (approved: boolean): Promise<void> => {
    setSubmitting(true);
    setError(null);
    try {
      await onSubmit(approved, feedback.trim() === "" ? undefined : feedback.trim());
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setSubmitting(false);
    }
  };

  const argsText = (() => {
    try {
      return JSON.stringify(record.arguments ?? {}, null, 2);
    } catch {
      return String(record.arguments);
    }
  })();

  return (
    <div className={styles.approval} role="group" aria-label="承認待ち">
      <div className={styles.head}>
        <span>承認待ち:</span>
        <span className={styles.toolName}>{record.tool_name || "tool"}</span>
      </div>
      {record.reason ? <div>{record.reason}</div> : null}
      <pre className={styles.args}>{argsText}</pre>
      <textarea
        className={styles.feedback}
        placeholder="feedback (任意)"
        aria-label="feedback"
        value={feedback}
        disabled={submitting}
        onChange={(event) => setFeedback(event.target.value)}
      />
      <div className={styles.actions}>
        <button
          type="button"
          data-variant="primary"
          disabled={submitting}
          onClick={() => void submit(true)}
        >
          承認
        </button>
        <button
          type="button"
          data-variant="danger"
          disabled={submitting}
          onClick={() => void submit(false)}
        >
          却下
        </button>
        {error ? (
          <span className={styles.error} role="alert">
            {error}
          </span>
        ) : null}
      </div>
    </div>
  );
}
