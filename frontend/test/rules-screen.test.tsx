import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import RulesScreen from "@/components/rules/RulesScreen";
import {
  SAMPLE_RULE_SUMMARIES,
  SAMPLE_SEARCH_HITS
} from "./rules-fixtures";

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

describe("RulesScreen", () => {
  it("一覧を表示し、詳細リンクと新規作成リンクがある", async () => {
    const fetchRules = vi.fn().mockResolvedValue(SAMPLE_RULE_SUMMARIES);
    render(<RulesScreen runtime={{ fetchRules }} />);

    expect(await screen.findByText("就寝時間を守る")).toBeInTheDocument();
    expect(screen.getByText("スクリーンタイムは1日1時間")).toBeInTheDocument();
    expect(screen.getByText("承認待ち")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "新規作成" })).toHaveAttribute("href", "/rules/new");
    expect(screen.getByRole("link", { name: /就寝時間を守る/ })).toHaveAttribute(
      "href",
      "/rules/sleep-schedule"
    );
  });

  it("runtime 未指定でも再レンダーで一覧を再取得しない (回帰: 既定 object の不安定参照)", async () => {
    const fetchMock = vi.fn().mockResolvedValue({
      ok: true,
      status: 200,
      headers: new Headers({ "content-type": "application/json" }),
      json: async () => [],
    });
    vi.stubGlobal("fetch", fetchMock);
    const { rerender } = render(<RulesScreen />);
    await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(1));
    rerender(<RulesScreen />);
    await new Promise((resolve) => setTimeout(resolve, 50));
    expect(fetchMock).toHaveBeenCalledTimes(1);
    vi.unstubAllGlobals();
  });

  it("検索フォームから q を送る", async () => {
    const searchRules = vi.fn().mockResolvedValue(SAMPLE_SEARCH_HITS);
    render(<RulesScreen runtime={{ searchRules, fetchRules: vi.fn().mockResolvedValue([]) }} />);

    fireEvent.change(screen.getByLabelText("ルール検索"), {
      target: { value: "就寝" }
    });
    fireEvent.click(screen.getByRole("button", { name: "検索" }));

    await waitFor(() => {
      expect(searchRules).toHaveBeenCalledWith(expect.objectContaining({ q: "就寝" }));
    });
    expect(await screen.findByText("平日は21時就寝を基本とする")).toBeInTheDocument();
  });

  it("取得失敗時にエラーバナーを表示する", async () => {
    const fetchRules = vi.fn().mockRejectedValue(new Error("接続できませんでした"));
    render(<RulesScreen runtime={{ fetchRules }} />);

    expect(await screen.findByRole("alert")).toHaveTextContent("接続できませんでした");
  });

  it("ルールが0件の場合は空状態を表示する", async () => {
    const fetchRules = vi.fn().mockResolvedValue([]);
    render(<RulesScreen runtime={{ fetchRules }} />);

    expect(await screen.findByText("ルールはまだありません。")).toBeInTheDocument();
  });
});
