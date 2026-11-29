import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import RuleEditorScreen from "@/components/rules/RuleEditorScreen";
import { SAMPLE_RULE_DETAIL } from "./rules-fixtures";

function fillAll(editor: HTMLElement, overrides: Record<string, string> = {}) {
  const fill = (label: string, value: string) => {
    const el = screen.getByLabelText(label);
    fireEvent.change(el, { target: { value } });
  };
  fill("タイトル", overrides.title ?? "歯みがきは就寝前");
  fill("基本方針", overrides.basicPolicy ?? "毎晩就寝前に歯をみがく。");
  fill("適用条件", overrides.applicableConditions ?? "毎日就寝前。");
  fill("例外条件", overrides.exceptionConditions ?? "治療中の日は医師の指示に従う。");
  fill("判断基準", overrides.decisionCriteria ?? "保護者が認めた場合のみ短縮可。");
}

describe("RuleEditorScreen (新規)", () => {
  it("必須未入力では createRule を呼ばない", async () => {
    const createRule = vi.fn();
    render(<RuleEditorScreen runtime={{ createRule }} />);
    fireEvent.click(screen.getByRole("button", { name: "ルールを作成" }));
    expect(screen.getByText("必須項目を入力してください。")).toBeInTheDocument();
    expect(createRule).not.toHaveBeenCalled();
  });

  it("入力して作成するとルール Markdown が送られる", async () => {
    const createRule = vi.fn().mockResolvedValue({ ...SAMPLE_RULE_DETAIL, status: "pending_approval" });
    render(<RuleEditorScreen runtime={{ createRule }} />);
    fillAll(screen.getByRole("main"));
    fireEvent.click(screen.getByRole("button", { name: "ルールを作成" }));

    await waitFor(() => expect(createRule).toHaveBeenCalledTimes(1));
    const text = createRule.mock.calls[0][0] as string;
    expect(text).toContain('title: "歯みがきは就寝前"');
    expect(text).toContain("category: general");
    expect(text).toContain("# 基本方針");
    expect(text).toContain("# 判断基準");
    expect(text).not.toMatch(/^status:/m);
    expect(await screen.findByRole("status")).toHaveTextContent("ルールを作成しました");
  });

  it("422 validation_error はエラーBannerに表示", async () => {
    const err = Object.assign(new Error("front matter に不明な属性があります: foo"), {
      status: 422,
    });
    const createRule = vi.fn().mockRejectedValue(err);
    render(<RuleEditorScreen runtime={{ createRule }} />);
    fillAll(screen.getByRole("main"));
    fireEvent.click(screen.getByRole("button", { name: "ルールを作成" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("front matter");
  });
});

describe("RuleEditorScreen (編集)", () => {
  it("詳細で prefill し、diff を表示し、改訂を送る", async () => {
    const fetchRuleDetail = vi.fn().mockResolvedValue(SAMPLE_RULE_DETAIL);
    const updateRule = vi.fn().mockResolvedValue({ ...SAMPLE_RULE_DETAIL, currentVersion: 4 });
    render(
      <RuleEditorScreen ruleId="sleep-schedule" runtime={{ fetchRuleDetail, updateRule }} />,
    );

    expect(
      await screen.findByDisplayValue("就寝時間を守る"),
    ).toBeInTheDocument();
    // カテゴリは変更不可
    expect(screen.getByLabelText(/カテゴリ/)).toBeDisabled();

    fireEvent.change(screen.getByLabelText("基本方針"), {
      target: { value: "平日は21時30分までに就寝する。" },
    });
    await waitFor(() =>
      expect(screen.getAllByText(/平日は21時30分までに就寝する/).length).toBeGreaterThan(0),
    );

    fireEvent.click(screen.getByRole("button", { name: "改訂を保存" }));
    await waitFor(() => expect(updateRule).toHaveBeenCalledTimes(1));
    expect(updateRule.mock.calls[0][0]).toBe("sleep-schedule");
    const text = updateRule.mock.calls[0][1] as string;
    expect(text).toContain("平日は21時30分までに就寝する。");
    expect(await screen.findByRole("status")).toHaveTextContent("改訂を保存しました");
  });

  it("変更なしの改訂試行は同一エラー", async () => {
    const fetchRuleDetail = vi.fn().mockResolvedValue(SAMPLE_RULE_DETAIL);
    const updateRule = vi.fn();
    render(
      <RuleEditorScreen ruleId="sleep-schedule" runtime={{ fetchRuleDetail, updateRule }} />,
    );
    await screen.findByDisplayValue("就寝時間を守る");
    fireEvent.click(screen.getByRole("button", { name: "改訂を保存" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("現在の内容と同一");
    expect(updateRule).not.toHaveBeenCalled();
  });
});
