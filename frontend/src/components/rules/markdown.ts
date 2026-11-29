/**
 * ルール Markdown (README §4.2・§4.3) の組み立て。
 *
 * backend の POST/PUT /api/rules は front matter + 4 見出し本文の全文を
 * raw text で受け取るため、フォーム値から同じ体裁の text を組む。
 * server 管理属性 (id・version・status・承認者・timestamp・created_by) は
 * 送らない (server が上書き / 采番する)。
 */
import type { RuleDetailDto } from "@/lib/types";

export type RuleBodySectionKey =
  | "basicPolicy"
  | "applicableConditions"
  | "exceptionConditions"
  | "decisionCriteria";

/** 本文 4 節の (フォーム key, 見出し名)。README §4.2 の順・表記固定。 */
export const RULE_BODY_SECTIONS: ReadonlyArray<{
  key: RuleBodySectionKey;
  heading: string;
}> = [
  { key: "basicPolicy", heading: "基本方針" },
  { key: "applicableConditions", heading: "適用条件" },
  { key: "exceptionConditions", heading: "例外条件" },
  { key: "decisionCriteria", heading: "判断基準" },
];

/** フォーム値。applicableTo/tags はカンマ区切り text。 */
export interface RuleFormValues {
  title: string;
  category: string;
  ruleType: string;
  priority: string;
  applicableTo: string;
  tags: string;
  basicPolicy: string;
  applicableConditions: string;
  exceptionConditions: string;
  decisionCriteria: string;
}

/** 新規作成時の初期値。 */
export const EMPTY_RULE_FORM: RuleFormValues = {
  title: "",
  category: "general",
  ruleType: "guideline",
  priority: "normal",
  applicableTo: "",
  tags: "",
  basicPolicy: "",
  applicableConditions: "",
  exceptionConditions: "",
  decisionCriteria: "",
};

/** 詳細 response → フォーム値 (改訂時の prefill)。 */
export function detailToFormValues(detail: RuleDetailDto): RuleFormValues {
  return {
    title: detail.title,
    category: detail.category,
    ruleType: detail.ruleType,
    priority: detail.priority,
    applicableTo: detail.applicableTo.join(", "),
    tags: detail.tags.join(", "),
    basicPolicy: detail.body.basicPolicy,
    applicableConditions: detail.body.applicableConditions,
    exceptionConditions: detail.body.exceptionConditions,
    decisionCriteria: detail.body.decisionCriteria,
  };
}

/** YAML double-quote scalar。`\` と `"` を escape する。 */
export function yamlQuoted(value: string): string {
  return `"${value.replace(/\\/g, "\\\\").replace(/"/g, '\\"')}"`;
}

export function splitRuleListField(value: string): string[] {
  return value
    .split(",")
    .map((item) => item.trim())
    .filter((item) => item !== "");
}

export function buildRuleList(value: string): string {
  return `[${splitRuleListField(value).map(yamlQuoted).join(", ")}]`;
}

/** フォーム値 → ルール Markdown 全文。 */
export function buildRuleMarkdown(values: RuleFormValues): string {
  const frontMatter = [
    "---",
    `title: ${yamlQuoted(values.title.trim())}`,
    `category: ${values.category}`,
    `rule_type: ${values.ruleType}`,
    `priority: ${yamlQuoted(values.priority.trim() === "" ? "normal" : values.priority.trim())}`,
    `applicable_to: ${buildRuleList(values.applicableTo)}`,
    `tags: ${buildRuleList(values.tags)}`,
    "---",
  ];
  const body = RULE_BODY_SECTIONS.map(
    ({ key, heading }) => `# ${heading}\n${values[key].trim()}`,
  ).join("\n\n");
  return `${frontMatter.join("\n")}\n\n${body}\n`;
}

/** 詳細 response → 現在の Markdown (編集画面の差分「前」表示用)。 */
export function currentRuleMarkdown(detail: RuleDetailDto): string {
  return buildRuleMarkdown(detailToFormValues(detail));
}

/** フォーム値の必須 check。key → error 文言 (該当なしなら空)。 */
export function validateRuleForm(
  values: RuleFormValues,
): Partial<Record<keyof RuleFormValues, string>> {
  const errors: Partial<Record<keyof RuleFormValues, string>> = {};
  if (values.title.trim() === "") {
    errors.title = "タイトルを入力してください。";
  }
  for (const { key, heading } of RULE_BODY_SECTIONS) {
    if (values[key].trim() === "") {
      errors[key] = `「${heading}」を入力してください。`;
    }
  }
  return errors;
}
