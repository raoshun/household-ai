import type {
  RuleDetailDto,
  RuleSearchHitDto,
  RuleSummaryDto,
  RuleVersionDto,
} from "@/lib/types";

export const SAMPLE_RULE_DETAIL: RuleDetailDto = {
  ruleId: "sleep-schedule",
  title: "就寝時間を守る",
  category: "parenting",
  ruleType: "principle",
  status: "active",
  priority: "high",
  applicableTo: ["child", "weekday"],
  tags: ["sleep", "schedule"],
  version: 3,
  currentVersion: 3,
  createdBy: "copilot",
  approvedBy: "parent-admin",
  createdAt: "2026-11-01T09:00:00+09:00",
  updatedAt: "2026-11-20T18:30:00+09:00",
  summary: "平日は21時就寝を基本とする",
  body: {
    basicPolicy: "平日は21時までに就寝する。",
    applicableConditions: "小学校に通う子どもの平日。",
    exceptionConditions: "体調不良・行事の前日。",
    decisionCriteria: "前倒しは可、後ろ倒しは保護者合意が必要。",
  },
  versions: [],
};

export const SAMPLE_RULE_SUMMARIES: RuleSummaryDto[] = [
  {
    ruleId: "sleep-schedule",
    title: "就寝時間を守る",
    category: "parenting",
    status: "active",
    ruleType: "principle",
    priority: "high",
    version: 3,
    updatedAt: "2026-11-20T18:30:00+09:00",
  },
  {
    ruleId: "screen-time",
    title: "スクリーンタイムは1日1時間",
    category: "lifestyle",
    status: "pending_approval",
    ruleType: "guideline",
    priority: "normal",
    version: 1,
    updatedAt: "2026-11-25T10:00:00+09:00",
  },
];

export const SAMPLE_SEARCH_HITS: RuleSearchHitDto[] = [
  {
    ruleId: "sleep-schedule",
    title: "就寝時間を守る",
    category: "parenting",
    status: "active",
    version: 3,
    summary: "平日は21時就寝を基本とする",
  },
];

export const SAMPLE_RULE_VERSIONS: RuleVersionDto[] = [
  {
    version: 3,
    summary: "例外条件を追加",
    changeReason: "内容変更",
    createdBy: "copilot",
    approvedBy: "parent-admin",
    createdAt: "2026-11-20T18:30:00+09:00",
  },
  {
    version: 2,
    summary: "判断基準を更新",
    changeReason: "内容変更",
    createdBy: "copilot",
    approvedBy: "parent-admin",
    createdAt: "2026-11-10T08:00:00+09:00",
  },
];
