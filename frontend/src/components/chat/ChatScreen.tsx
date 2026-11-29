"use client";

/**
 * `/` チャット画面の最上位 (契約 §3): スレッド一覧と 1 スレッド実行画面。
 * 選択中スレッドは `?thread=` と同期する (next/navigation を使わず
 * location を直接扱い、CSR ページの制約と両立させる)。
 */
import { useCallback, useEffect, useMemo, useState } from "react";
import type { ChatSessionDto, ThreadId } from "@/lib/types";
import { ThreadList } from "./ThreadList";
import { ChatThread } from "./ChatThread";
import { type ChatRuntime, defaultChatRuntime, describeError } from "./runtime";
import styles from "./ChatScreen.module.css";

export interface ChatScreenProps {
  /** 依存性注入: テストでは fake runtime を渡す。 */
  runtime?: Partial<ChatRuntime>;
}

function readThreadParam(): ThreadId | null {
  if (typeof window === "undefined") {
    return null;
  }
  return new URLSearchParams(window.location.search).get("thread");
}

export function ChatScreen({ runtime: runtimeOverride }: ChatScreenProps = {}) {
  const runtime = useMemo<ChatRuntime>(
    () => ({ ...defaultChatRuntime, ...runtimeOverride }),
    [runtimeOverride],
  );
  const [sessions, setSessions] = useState<ChatSessionDto[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [selectedThreadId, setSelectedThreadId] = useState<ThreadId | null>(() =>
    readThreadParam(),
  );

  const refresh = useCallback(async (): Promise<ChatSessionDto[] | null> => {
    try {
      const page = await runtime.fetchSessions();
      setSessions(page.sessions);
      setError(null);
      return page.sessions;
    } catch (err) {
      setError(describeError(err));
      return null;
    } finally {
      setLoading(false);
    }
  }, [runtime]);

  useEffect(() => {
    void refresh();
  }, [refresh]);

  const select = useCallback((threadId: ThreadId): void => {
    setSelectedThreadId(threadId);
    const url = new URL(window.location.href);
    url.searchParams.set("thread", threadId);
    window.history.replaceState(null, "", url.toString());
  }, []);

  const clearSelection = useCallback((): void => {
    setSelectedThreadId(null);
    const url = new URL(window.location.href);
    url.searchParams.delete("thread");
    window.history.replaceState(null, "", url.toString());
  }, []);

  const create = useCallback(async (): Promise<void> => {
    try {
      const created = await runtime.createSession({});
      setError(null);
      await refresh();
      select(created.threadId);
    } catch (err) {
      setError(describeError(err));
    }
  }, [runtime, refresh, select]);

  const rename = useCallback(
    async (threadId: ThreadId, title: string): Promise<void> => {
      try {
        await runtime.renameSession(threadId, title);
        await refresh();
      } catch (err) {
        setError(describeError(err));
      }
    },
    [runtime, refresh],
  );

  const fork = useCallback(
    async (threadId: ThreadId): Promise<void> => {
      try {
        const forked = await runtime.forkSession(threadId, {});
        setError(null);
        await refresh();
        select(forked.thread.threadId);
      } catch (err) {
        setError(describeError(err));
      }
    },
    [runtime, refresh, select],
  );

  const remove = useCallback(
    async (threadId: ThreadId): Promise<void> => {
      try {
        await runtime.deleteSession(threadId);
        setError(null);
        const remaining = await refresh();
        if (threadId === selectedThreadId) {
          const next = remaining?.find((session) => session.threadId !== threadId);
          if (next) {
            select(next.threadId);
          } else {
            clearSelection();
          }
        }
      } catch (err) {
        setError(describeError(err));
      }
    },
    [runtime, refresh, selectedThreadId, select, clearSelection],
  );

  return (
    <div className={styles.screen}>
      <aside className={styles.sidebar}>
        <ThreadList
          sessions={sessions}
          selectedThreadId={selectedThreadId}
          loading={loading}
          onSelect={select}
          onCreate={() => void create()}
          onRename={(threadId, title) => void rename(threadId, title)}
          onFork={(threadId) => void fork(threadId)}
          onDelete={(threadId) => void remove(threadId)}
        />
      </aside>
      <main className={styles.main}>
        {error ? (
          <p className={styles.error} role="alert">
            {error}
          </p>
        ) : null}
        {selectedThreadId ? (
          <ChatThread
            key={selectedThreadId}
            threadId={selectedThreadId}
            runtime={runtime}
            onSessionsChanged={() => void refresh()}
          />
        ) : (
          <div className={styles.placeholder}>
            <h2>チャット</h2>
            <p>左の一覧からスレッドを選ぶか、「新しいチャット」で会話を始めましょう。</p>
          </div>
        )}
      </main>
    </div>
  );
}
