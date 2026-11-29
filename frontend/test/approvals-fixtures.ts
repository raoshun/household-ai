import type { ApprovalRecord, RuleSummaryDto } from "@/lib/types";

export const SAMPLE_HITL_APPROVALS: ApprovalRecord[] = [
  {
    approval_id: "apr-1",
    prompt_id: null,
    session_id: "thread-1",
    tool_name: "web_search",
    arguments: { query: "就寝時間 小学生" },
    tool_call_id: "call-1",
    turn_id: "turn-1",
    message_id: null,
    parent_message_id: null,
    status: "pending",
    decided_by: null,
    reason: "ルールにない外部ツール実行のため",
    permission_source: null,
    feedback: null,
    created_at: "2026-11-30T10:00:00+09:00",
    updated_at: null,
    resolved_at: null,
    expires_at: "2026-11-30T10:05:00+09:00",
    timeout_seconds: 300,
    sequence: 4
  },
  {
    approval_id: "apr-2",
    prompt_id: null,
    session_id: "thread-2",
    tool_name: "send_message",
    arguments: {},
    tool_call_id: "call-2",
    turn_id: "turn-2",
    message_id: null,
    parent_message_id: null,
    status: "pending",
    decided_by: null,
    reason: null,
    permission_source: "pre-execution-allow-list",
    feedback: null,
    created_at: "2026-11-30T10:01:00+09:00",
    updated_at: null,
    resolved_at: null,
    expires_at: null,
    timeout_seconds: null,
    sequence: 7
  }
];

export const SAMPLE_PENDING_RULES: RuleSummaryDto[] = [
  {
    ruleId: "screen-time",
    title: "スクリーンタイムは1日1時間",
    category: "lifestyle",
    status: "pending_approval",
    ruleType: "guideline",
    priority: "normal",
    version: 3,
    updatedAt: "2026-11-30T09:00:00+09:00"
  }
];
