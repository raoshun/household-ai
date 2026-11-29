/**
 * ルール管理画面が使う side effect の注入点 (`/` チャットの runtime と同じ形)。
 *
 * 既定実装は `src/lib/api` の rule 関数そのもの。テストでは fake を差し替えて
 * fetch なしで振る舞いを検証する。
 */
import {
  createRule,
  fetchRuleDetail,
  fetchRuleVersions,
  fetchRules,
  searchRules,
  updateRule,
} from "@/lib/api";
import type {
  RuleDetailDto,
  RuleSearchHitDto,
  RuleSummaryDto,
  RuleVersionDto,
} from "@/lib/types";

export interface RulesRuntime {
  fetchRules: (options?: {
    status?: string;
    category?: string;
    signal?: AbortSignal;
  }) => Promise<RuleSummaryDto[]>;
  searchRules: (options: {
    q: string;
    status?: string;
    category?: string;
    limit?: number;
    signal?: AbortSignal;
  }) => Promise<RuleSearchHitDto[]>;
  fetchRuleDetail: (ruleId: string, signal?: AbortSignal) => Promise<RuleDetailDto>;
  fetchRuleVersions: (ruleId: string, signal?: AbortSignal) => Promise<RuleVersionDto[]>;
  createRule: (text: string, signal?: AbortSignal) => Promise<RuleDetailDto>;
  updateRule: (ruleId: string, text: string, signal?: AbortSignal) => Promise<RuleDetailDto>;
}

export const defaultRulesRuntime: RulesRuntime = {
  fetchRules,
  searchRules,
  fetchRuleDetail,
  fetchRuleVersions,
  createRule,
  updateRule,
};

/** 401 のサインイン促し等、共通のエラー表示文言 (chat と同一)。 */
export { describeError } from "../chat/runtime";
