import { render, screen, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import RuleDetailScreen from "@/components/rules/RuleDetailScreen";
import {
  SAMPLE_RULE_DETAIL,
  SAMPLE_RULE_VERSIONS,
} from "./rules-fixtures";

describe("RuleDetailScreen", () => {
  it("front matter・本文4節・バージョン一覧を表示する", async () => {
    const fetchRuleDetail = vi.fn().mockResolvedValue(SAMPLE_RULE_DETAIL);
    const fetchRuleVersions = vi.fn().mockResolvedValue(SAMPLE_RULE_VERSIONS);
    render(
      <RuleDetailScreen ruleId="sleep-schedule" runtime={{ fetchRuleDetail, fetchRuleVersions }} />,
    );

    expect(await screen.findByRole("heading", { name: "就寝時間を守る" })).toBeInTheDocument();
    expect(screen.getByText("子育て")).toBeInTheDocument();
    expect(screen.getByText("原則")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "編集" })).toHaveAttribute(
      "href",
      "/rules/sleep-schedule/edit",
    );

    expect(screen.getByText("平日は21時までに就寝する。")).toBeInTheDocument();
    expect(screen.getByText("体調不良・行事の前日。")).toBeInTheDocument();

    const versionTable = screen.getByRole("table");
    expect(versionTable).toBeInTheDocument();
    expect(within(versionTable).getByText("例外条件を追加")).toBeInTheDocument();
    expect(await screen.findByText("v3")).toBeInTheDocument();
  });

  it("404相当エラーでエラー表示", async () => {
    const notFound = Object.assign(new Error("rule_not_found"), { status: 404 });
    const fetchRuleDetail = vi.fn().mockRejectedValue(notFound);
    const fetchRuleVersions = vi.fn().mockResolvedValue([]);
    render(
      <RuleDetailScreen ruleId="missing" runtime={{ fetchRuleDetail, fetchRuleVersions }} />,
    );
    expect(await screen.findByRole("alert")).toHaveTextContent("rule_not_found");
  });

  it("versions 取得失敗でも詳細は表示する", async () => {
    const fetchRuleDetail = vi.fn().mockResolvedValue(SAMPLE_RULE_DETAIL);
    const fetchRuleVersions = vi.fn().mockRejectedValue(new Error("boom"));
    render(
      <RuleDetailScreen ruleId="sleep-schedule" runtime={{ fetchRuleDetail, fetchRuleVersions }} />,
    );
    expect(await screen.findByRole("heading", { name: "就寝時間を守る" })).toBeInTheDocument();
    await waitFor(() =>
      expect(screen.getByText("バージョン情報が取得できませんでした。")).toBeInTheDocument(),
    );
  });
});

function within(el: HTMLElement) {
  return {
    getByText: (text: string) => {
      const matches = Array.from(el.querySelectorAll("*")).filter(
        (node) => node.textContent === text,
      );
      if (matches.length === 0) throw new Error(`not found: ${text}`);
      return matches[0];
    },
  };
}
