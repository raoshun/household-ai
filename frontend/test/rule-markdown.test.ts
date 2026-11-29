import { describe, expect, it } from "vitest";
import {
  buildRuleMarkdown,
  buildRuleList,
  currentRuleMarkdown,
  detailToFormValues,
  EMPTY_RULE_FORM,
  validateRuleForm,
  yamlQuoted,
} from "@/components/rules/markdown";
import { SAMPLE_RULE_DETAIL } from "./rules-fixtures";

describe("buildRuleMarkdown", () => {
  it("front matter と 4 見出しのルール Markdown を組み立てる", () => {
    const text = buildRuleMarkdown({
      ...EMPTY_RULE_FORM,
      title: '就寝時間を守る',
      category: "parenting",
      ruleType: "principle",
      priority: "high",
      applicableTo: "child, weekday",
      tags: "sleep",
      basicPolicy: "平日は21時までに就寝する。",
      applicableConditions: "平日の夕方以降。",
      exceptionConditions: "体調不良時。",
      decisionCriteria: "保護者合意があれば延長可。",
    });
    const lines = text.split("\n");
    expect(lines[0]).toBe("---");
    expect(lines[1]).toBe('title: "就寝時間を守る"');
    expect(lines[2]).toBe("category: parenting");
    expect(lines[3]).toBe("rule_type: principle");
    expect(lines[4]).toBe('priority: "high"');
    expect(lines[5]).toBe('applicable_to: ["child", "weekday"]');
    expect(lines[6]).toBe('tags: ["sleep"]');
    expect(lines[7]).toBe("---");
    const headings = lines.filter((line) => line.startsWith("# "));
    expect(headings).toEqual(["# 基本方針", "# 適用条件", "# 例外条件", "# 判断基準"]);
    expect(text).toContain("平日は21時までに就寝する。");
    // server 管理属性は送らない
    expect(text).not.toMatch(/^id:/m);
    expect(text).not.toMatch(/^status:/m);
    expect(text).not.toMatch(/^version:/m);
  });

  it("アプリリストは YAML flow list、空なら []", () => {
    expect(buildRuleList("")).toBe("[]");
    expect(buildRuleList(" a , b ")).toBe('["a", "b"]');
  });

  it("YAML escape: バックスラッシュとダブルクォート", () => {
    expect(yamlQuoted('a"b\\c')).toBe('"a\\"b\\\\c"');
  });

  it("priority 未入力は normal", () => {
    const text = buildRuleMarkdown({ ...EMPTY_RULE_FORM, priority: "  " });
    expect(text).toContain('priority: "normal"');
  });

  it("詳細 response から再構築した Markdown も同じ形式", () => {
    const text = currentRuleMarkdown(SAMPLE_RULE_DETAIL);
    expect(text).toContain('title: "就寝時間を守る"');
    expect(text).toContain('applicable_to: ["child", "weekday"]');
    expect(detailToFormValues(SAMPLE_RULE_DETAIL).applicableTo).toBe("child, weekday");
  });
});

describe("validateRuleForm", () => {
  it("空の必須項目にエラーを返す", () => {
    const errors = validateRuleForm(EMPTY_RULE_FORM);
    expect(errors.title).toBeDefined();
    expect(errors.basicPolicy).toBeDefined();
    expect(errors.decisionCriteria).toBeDefined();
  });

  it("本文が全部埋まると合格", () => {
    const errors = validateRuleForm({
      ...EMPTY_RULE_FORM,
      title: "x",
      basicPolicy: "a",
      applicableConditions: "b",
      exceptionConditions: "c",
      decisionCriteria: "d",
    });
    expect(Object.keys(errors)).toHaveLength(0);
  });
});
