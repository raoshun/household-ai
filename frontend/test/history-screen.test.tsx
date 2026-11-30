// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import HistoryScreen from "@/components/history/HistoryScreen";
import type { AuditLogEntryDto, JudgmentLogRowDto } from "@/lib/types";

afterEach(() => {
  vi.restoreAllMocks();
  cleanup();
});

function judgmentRow(overrides: Partial<JudgmentLogRowDto> = {}): JudgmentLogRowDto {
  return {
    id: 1,
    conversationId: "c1",
    messageId: "10",
    appliedRules: [
      { ruleId: "7", version: 2, source: "hotpath", toolName: null },
      { ruleId: "9", version: 1, source: "chat_fallback", toolName: "remember_memory" }
    ],
    provider: "openai",
    model: "gpt-test",
    createdAt: "2026-11-30T01:23:45+00:00",
    ...overrides
  };
}

function auditEntry(overrides: Partial<AuditLogEntryDto> = {}): AuditLogEntryDto {
  return {
    id: 1,
    actor: "agent",
    action: "memory.create",
    kind: "session",
    target: "c1",
    details: { summary: "忘年会の日程を登録" },
    createdAt: "2026-11-30T02:00:00+00:00",
    ...overrides
  };
}

const JUDGMENT_PAGE = { logs: [judgmentRow()], total: 1 };
const AUDIT_PAGE = { entries: [auditEntry()], total: 1 };

describe("HistoryScreen", () => {
  it("判断履歴タブで一覧を描画し、行を選ぶと詳細を開く", async () => {
    const fetchJudgmentLogs = vi.fn().mockResolvedValue(JUDGMENT_PAGE);
    render(<HistoryScreen runtime={{ fetchJudgmentLogs }} />);

    expect(await screen.findByText("openai")).toBeInTheDocument();
    expect(screen.getByText("gpt-test")).toBeInTheDocument();
    expect(screen.getByText("7 v2, 9 v1")).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "判断履歴 1 の詳細" }));
    const detail = await screen.findByRole("region", { name: "判断履歴の詳細" });
    expect(detail).toHaveTextContent("ルール: 7");
    expect(detail).toHaveTextContent("version: 2");
    expect(detail).toHaveTextContent("出どころ: hotpath");
    expect(detail).toHaveTextContent("tool: remember_memory");
  });

  it("判断履歴が空のときはガイドを表示する", async () => {
    const fetchJudgmentLogs = vi.fn().mockResolvedValue({ logs: [], total: 0 });
    render(<HistoryScreen runtime={{ fetchJudgmentLogs }} />);

    expect(await screen.findByText("判断履歴はまだありません。")).toBeInTheDocument();
  });

  it("判断履歴の取得に失敗すると role=alert でエラーを出す", async () => {
    const fetchJudgmentLogs = vi.fn().mockRejectedValue(new Error("boom"));
    render(<HistoryScreen runtime={{ fetchJudgmentLogs }} />);

    expect(await screen.findByRole("alert")).toHaveTextContent("boom");
  });

  it("監査ログタブへ切り替えると一覧を描画する", async () => {
    const fetchAuditLogs = vi.fn().mockResolvedValue(AUDIT_PAGE);
    render(<HistoryScreen runtime={{ fetchAuditLogs }} />);

    fireEvent.click(screen.getByRole("tab", { name: "監査ログ" }));

    expect(await screen.findByText("memory.create")).toBeInTheDocument();
    expect(screen.getByText("c1")).toBeInTheDocument();
  });

  it("kind 選択ですぐに絞り込み、解除で戻す", async () => {
    const fetchAuditLogs = vi
      .fn()
      .mockResolvedValueOnce(AUDIT_PAGE)
      .mockResolvedValueOnce({ entries: [auditEntry({ kind: "rule_update" })], total: 1 })
      .mockResolvedValue(AUDIT_PAGE);
    render(<HistoryScreen runtime={{ fetchAuditLogs }} />);

    fireEvent.click(screen.getByRole("tab", { name: "監査ログ" }));
    await screen.findByText("memory.create");

    fireEvent.change(screen.getByRole("combobox", { name: "kind" }), {
      target: { value: "rule_update" }
    });
    await waitFor(() =>
      expect(fetchAuditLogs).toHaveBeenLastCalledWith(
        expect.objectContaining({ kind: "rule_update", offset: 0 })
      )
    );

    fireEvent.click(screen.getByRole("button", { name: "解除" }));
    await waitFor(() =>
      expect(fetchAuditLogs).toHaveBeenLastCalledWith(
        expect.objectContaining({ kind: undefined, offset: 0 })
      )
    );
  });

  it("actor 入力して絞り込むと offset 0 で再取得する", async () => {
    const fetchAuditLogs = vi
      .fn()
      .mockResolvedValueOnce(AUDIT_PAGE)
      .mockResolvedValueOnce({ entries: [auditEntry({ actor: "mother" })], total: 1 });
    render(<HistoryScreen runtime={{ fetchAuditLogs }} />);

    fireEvent.click(screen.getByRole("tab", { name: "監査ログ" }));
    await screen.findByText("memory.create");

    fireEvent.change(screen.getByRole("searchbox", { name: "actor" }), {
      target: { value: "mother" }
    });
    fireEvent.click(screen.getByRole("button", { name: "絞り込む" }));

    await waitFor(() =>
      expect(fetchAuditLogs).toHaveBeenLastCalledWith(
        expect.objectContaining({ actor: "mother", offset: 0 })
      )
    );
  });

  it("20 件超ではページネーションで古い方へ進める", async () => {
    const rows = Array.from({ length: 20 }, (_, i) => auditEntry({ id: i + 1 }));
    const fetchAuditLogs = vi
      .fn()
      .mockResolvedValueOnce({ entries: rows, total: 25 })
      .mockResolvedValueOnce({ entries: rows.slice(0, 5), total: 25 });
    render(<HistoryScreen runtime={{ fetchAuditLogs }} />);

    fireEvent.click(screen.getByRole("tab", { name: "監査ログ" }));
    await screen.findByText("1〜20 件目 / 全 25 件");

    fireEvent.click(screen.getByRole("button", { name: "古い方へ" }));
    await waitFor(() =>
      expect(fetchAuditLogs).toHaveBeenLastCalledWith(expect.objectContaining({ offset: 20 }))
    );
    await screen.findByText("21〜25 件目 / 全 25 件");
  });
});
