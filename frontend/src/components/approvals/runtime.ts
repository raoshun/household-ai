import {
  approveRule,
  fetchApprovals,
  fetchRules,
  rejectRule,
  resolveApproval,
  resolvePendingApprovals,
} from "@/lib/api";
import type { ApprovalId, ApprovalRecord, RuleSummaryDto } from "@/lib/types";

export interface ApprovalsRuntime {
  listApprovals: (status?: string) => Promise<ApprovalRecord[]>;
  resolveApproval: (
    approvalId: ApprovalId,
    approved: boolean,
    feedback?: string,
  ) => Promise<ApprovalRecord>;
  resolvePendingApprovals: (approved: boolean) => Promise<ApprovalRecord[]>;
  listPendingRules: () => Promise<RuleSummaryDto[]>;
  approveRule: (ruleId: string, reviewComment?: string) => Promise<unknown>;
  rejectRule: (ruleId: string, reviewComment?: string) => Promise<unknown>;
}

const defaultApprovalsRuntime: ApprovalsRuntime = {
  listApprovals: (status) => fetchApprovals(status ?? "pending"),
  resolveApproval,
  resolvePendingApprovals,
  listPendingRules: () =>
    fetchRules({ status: "pending_approval" }),
  approveRule: (ruleId, reviewComment) => approveRule(ruleId, reviewComment),
  rejectRule: (ruleId, reviewComment) => rejectRule(ruleId, reviewComment),
};

export default defaultApprovalsRuntime;

export { describeError } from "../chat/runtime";
