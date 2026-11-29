import type { BadgeTone } from "@/lib/format";

const LABELS: Record<string, string> = {
  ok: "OK",
  connected: "接続OK",
  pending: "承認待ち",
  pending_approval: "承認待ち",
  draft: "下書き",
  archived: "アーカイブ済み",
  active: "有効",
  approved: "承認済み",
  accepted: "受理",
  rejected: "却下",
  denied: "却下",
  expired: "期限切れ",
  consumed: "消費済み",
  cancelled: "キャンセル",
  canceled: "キャンセル",
  tombstoned: "削除済み",
  resolved: "解決済み",
  running: "稼働中",
  idle: "アイドル",
  closed: "停止済み",
  completed: "完了",
  failed: "失敗",
  error: "エラー",
  interrupted: "中断",
  aborted: "中断済み",
  sending: "送信中",
  streaming: "応答中",
  "awaiting_permission": "権限承認待ち",
  "awaiting_approval": "承認待ち",
  policy_approved: "自動承認",
  "policy-timeout": "タイムアウト自動承認",
  "family-approved": "家族が承認",
  "family-rejected": "家族が却下",
  "policy-auto-approved": "ポリシー自動承認",
  family: "家族",
  agent_runtime: "エージェント",
  agent: "エージェント",
  migration: "移行",
  family_ui: "家族 UI",
  chat_ui: "チャット-ui",
  agui: "agui",
  monitor_api: "モニター-api",
  end_turn: "end_turn",
  turn_timeout: "turn_timeout",
  send_failed: "send_failed",
  permission_required: "permission_required",
  wildcard: "wildcard",
  builtin: "組み込みのみ",
  none: "なし",
  strict: "strict",
  input: "入力",
  output: "出力",
  thinking: "思考",
  total_cost: "総コスト",
};

const TONES: Record<string, BadgeTone> = {
  ok: "green",
  connected: "green",
  active: "green",
  approved: "green",
  accepted: "green",
  completed: "green",
  resolved: "green",
  policy_approved: "blue",
  pending: "amber",
  pending_approval: "amber",
  consumed: "amber",
  "awaiting_permission": "amber",
  "awaiting_approval": "amber",
  running: "blue",
  sending: "blue",
  streaming: "blue",
  idle: "gray",
  closed: "gray",
  cancelled: "gray",
  canceled: "gray",
  tombstoned: "gray",
  rejected: "red",
  denied: "red",
  expired: "red",
  failed: "red",
  error: "red",
  interrupted: "red",
  aborted: "red",
};

export function statusLabelJa(status: string | null | undefined): string {
  if (!status) return "不明";
  return LABELS[status] ?? status;
}

export function badgeToneForStatus(status: string | null | undefined): BadgeTone {
  if (!status) return "gray";
  return TONES[status] ?? "gray";
}

/** rule.category 6 値 (README §3)。 */
export const RULE_CATEGORY_LABELS_JA: Record<string, string> = {
  parenting: "子育て",
  education: "教育",
  health: "健康",
  lifestyle: "生活",
  finance: "お金",
  general: "全般",
};

/** rule.rule_type 5 値 (README §4.4)。 */
export const RULE_TYPE_LABELS_JA: Record<string, string> = {
  strict: "厳格",
  principle: "原則",
  preference: "好み",
  guideline: "指針",
  exception: "例外",
};

export function ruleCategoryLabelJa(category: string | null | undefined): string {
  if (!category) return "不明";
  return RULE_CATEGORY_LABELS_JA[category] ?? category;
}

export function ruleTypeLabelJa(ruleType: string | null | undefined): string {
  if (!ruleType) return "不明";
  return RULE_TYPE_LABELS_JA[ruleType] ?? ruleType;
}

/** PermissionOutcome.source / metadata.permission_source 7 値 (UI契約 §5)。 */
export const PERMISSION_SOURCE_LABELS_JA: Record<string, string> = {
  "pre-execution-allow-list": "実行前許可リスト",
  "agent-reflect": "エージェント自省",
  "rule-precedence": "ルール優先",
  approved_interactively: "対話承認",
  auto_executed: "自動実行",
  "policy-timeout": "ポリシー時間切れ",
  rejected_interactively: "対話却下",
};

/** PermissionRecord.decided_by 6 値 (UI契約 §5)。 */
export const DECIDED_BY_LABELS_JA: Record<string, string> = {
  family: "家族",
  policy: "ポリシー",
  agent: "エージェント",
  system: "システム",
  "policy-timeout": "ポリシー時間切れ",
  "session-closed": "セッション終了",
};

export function permissionSourceLabelJa(source: string | null | undefined): string {
  if (!source) return "不明";
  return PERMISSION_SOURCE_LABELS_JA[source] ?? source;
}

export function decidedByLabelJa(decidedBy: string | null | undefined): string {
  if (!decidedBy) return "未解決";
  return DECIDED_BY_LABELS_JA[decidedBy] ?? decidedBy;
}
