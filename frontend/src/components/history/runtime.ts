/**
 * `/history` 画面が使う side effect の注入点 (rules / approvals と同じ形)。
 *
 * 既定実装は `src/lib/api` の監査・judgment_logs 閲覧関数そのもの。
 * テストでは fake を差し替えて fetch なしで振る舞いを検証する。
 */
import { fetchAuditLogs, fetchJudgmentLogs } from "@/lib/api";

export interface HistoryRuntime {
  fetchJudgmentLogs: typeof fetchJudgmentLogs;
  fetchAuditLogs: typeof fetchAuditLogs;
}

export const defaultHistoryRuntime: HistoryRuntime = {
  fetchJudgmentLogs,
  fetchAuditLogs,
};

/** 401 のサインイン促し等、共通のエラー表示文言 (chat と同一)。 */
export { describeError } from "../chat/runtime";
