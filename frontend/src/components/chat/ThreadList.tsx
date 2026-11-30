"use client";

/**
 * スレッド一覧 (契約 §3): 新規作成・選択・リネーム・フォーク・削除。
 * pending approval 数は一覧バッジで示す (一覧が富情報になる程、UI の値が上がる)。
 */
import { useState } from "react";
import Link from "next/link";
import type { ChatSessionDto, ThreadId } from "@/lib/types";
import styles from "./ThreadList.module.css";

export interface ThreadListProps {
  sessions: ChatSessionDto[];
  selectedThreadId: ThreadId | null;
  loading?: boolean;
  onSelect: (threadId: ThreadId) => void;
  onCreate: () => void;
  onRename: (threadId: ThreadId, title: string) => void;
  onFork: (threadId: ThreadId) => void;
  onDelete: (threadId: ThreadId) => void;
}

export function ThreadList({
  sessions,
  selectedThreadId,
  loading = false,
  onSelect,
  onCreate,
  onRename,
  onFork,
  onDelete,
}: ThreadListProps) {
  const [renamingThreadId, setRenamingThreadId] = useState<ThreadId | null>(null);
  const [renameValue, setRenameValue] = useState("");
  const [confirmDeleteThreadId, setConfirmDeleteThreadId] = useState<ThreadId | null>(null);

  const startRename = (session: ChatSessionDto): void => {
    setConfirmDeleteThreadId(null);
    setRenamingThreadId(session.threadId);
    setRenameValue(session.title ?? "");
  };

  const submitRename = (threadId: ThreadId): void => {
    const title = renameValue.trim();
    setRenamingThreadId(null);
    if (title !== "") {
      onRename(threadId, title);
    }
  };

  return (
    <nav className={styles.list} aria-label="スレッド一覧">
      <div className={styles.header}>
        <button
          type="button"
          data-variant="primary"
          className={styles.createButton}
          onClick={onCreate}
        >
          新しいチャット
        </button>
        <Link className={styles.historyLink} href="/history">
          履歴
        </Link>
      </div>
      {loading ? <p className={styles.empty}>読み込み中…</p> : null}
      {!loading && sessions.length === 0 ? (
        <p className={styles.empty}>スレッドがありません。「新しいチャット」から始めましょう。</p>
      ) : null}
      <ul className={styles.items}>
        {sessions.map((session) => {
          const closed = session.closedAt != null;
          const selected = session.threadId === selectedThreadId;
          return (
            <li
              key={session.threadId}
              className={styles.item}
              data-selected={selected ? "true" : undefined}
              data-closed={closed ? "true" : undefined}
            >
              {renamingThreadId === session.threadId ? (
                <form
                  className={styles.renameForm}
                  onSubmit={(event) => {
                    event.preventDefault();
                    submitRename(session.threadId);
                  }}
                >
                  <input
                    aria-label="タイトル"
                    autoFocus
                    value={renameValue}
                    onChange={(event) => setRenameValue(event.target.value)}
                    onBlur={() => submitRename(session.threadId)}
                    onKeyDown={(event) => {
                      if (event.key === "Escape") {
                        setRenamingThreadId(null);
                      }
                    }}
                  />
                </form>
              ) : (
                <button
                  type="button"
                  className={styles.selectButton}
                  onClick={() => onSelect(session.threadId)}
                  onDoubleClick={() => startRename(session)}
                  title={session.title ?? session.threadId}
                >
                  <span className={styles.title}>{session.title ?? "(無題)"}</span>
                  {session.pendingApprovalCount > 0 ? (
                    <span className={styles.pendingBadge} title="承認待ち">
                      {session.pendingApprovalCount}
                    </span>
                  ) : null}
                  {closed ? <span className={styles.closedChip}>終了</span> : null}
                </button>
              )}
              <span className={styles.actions}>
                <button
                  type="button"
                  aria-label="リネーム"
                  title="リネーム"
                  onClick={() => startRename(session)}
                >
                  ✎
                </button>
                <button
                  type="button"
                  aria-label="フォーク"
                  title="この時点からフォーク"
                  onClick={() => onFork(session.threadId)}
                >
                  ⑂
                </button>
                {confirmDeleteThreadId === session.threadId ? (
                  <button
                    type="button"
                    data-variant="danger"
                    aria-label="削除確定"
                    onClick={() => {
                      setConfirmDeleteThreadId(null);
                      onDelete(session.threadId);
                    }}
                  >
                    削除?
                  </button>
                ) : (
                  <button
                    type="button"
                    aria-label="削除"
                    title="削除"
                    onClick={() => setConfirmDeleteThreadId(session.threadId)}
                  >
                    ×
                  </button>
                )}
              </span>
            </li>
          );
        })}
      </ul>
    </nav>
  );
}
