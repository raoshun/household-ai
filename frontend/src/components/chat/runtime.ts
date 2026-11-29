/**
 * `/` チャット画面が使う side effect の注入点。
 *
 * 既定実装は `src/lib` の API 関数そのもの。テストでは fake を差し替えて
 * fetch / SSE なしで振る舞いを検証する。
 */
import {
  closeSession,
  createSession,
  deleteSession,
  forkSession,
  type SessionsPage,
  fetchSessions,
  postTurn,
  renameSession,
  resolveApproval,
} from "@/lib/api";
import type { ApprovalId, ChatSessionDto } from "@/lib/types";
import { type MonitorOptions, type MonitorSubscription, subscribeMonitor } from "@/lib/monitor";

export interface ChatRuntime {
  fetchSessions: (signal?: AbortSignal) => Promise<SessionsPage>;
  createSession: (
    input?: { title?: string; source?: string },
    signal?: AbortSignal,
  ) => Promise<ChatSessionDto>;
  forkSession: typeof forkSession;
  renameSession: typeof renameSession;
  deleteSession: typeof deleteSession;
  postTurn: typeof postTurn;
  interruptTurn: typeof closeSession;
  resolveApproval: (
    approvalId: ApprovalId,
    approved: boolean,
    feedback?: string,
    signal?: AbortSignal,
  ) => ReturnType<typeof resolveApproval>;
  subscribeMonitor: (options: MonitorOptions) => MonitorSubscription;
}

export const defaultChatRuntime: ChatRuntime = {
  fetchSessions,
  createSession,
  forkSession,
  renameSession,
  deleteSession,
  postTurn,
  interruptTurn: closeSession,
  resolveApproval,
  subscribeMonitor,
};

/** ApiError の HTTP ステータス (ProblemDetail を保持しているもののみ)。 */
export function errorStatus(err: unknown): number | null {
  if (typeof err === "object" && err !== null && "status" in err) {
    const value = (err as { status?: unknown }).status;
    if (typeof value === "number") {
      return value;
    }
  }
  return null;
}

/** エラー → 表示文言。401 はサインイン促し (契約 §3 認証)。 */
export function describeError(err: unknown): string {
  if (errorStatus(err) === 401) {
    return "認証が必要です。ブラウザに表示されるログイン欄へユーザー名/パスワードを入力して再読み込みしてください。";
  }
  if (errorStatus(err) === 403) {
    return "この操作を行う権限がありません。";
  }
  if (err instanceof Error && err.message !== "") {
    return err.message;
  }
  return "不明なエラーが発生しました。";
}
