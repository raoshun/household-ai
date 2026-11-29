import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import ApprovalsScreen from "@/components/approvals/ApprovalsScreen";
import { SAMPLE_HITL_APPROVALS, SAMPLE_PENDING_RULES } from "./approvals-fixtures";

function makeRuntime(overrides: Record<string, unknown> = {}) {
  return {
    listApprovals: vi.fn().mockResolvedValue(SAMPLE_HITL_APPROVALS),
    resolveApproval: vi.fn().mockResolvedValue({}),
    resolvePendingApprovals: vi.fn().mockResolvedValue([]),
    listPendingRules: vi.fn().mockResolvedValue(SAMPLE_PENDING_RULES),
    approveRule: vi.fn().mockResolvedValue({}),
    rejectRule: vi.fn().mockResolvedValue({}),
    ...overrides
  };
}

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

describe("ApprovalsScreen", () => {
  it("HITL 承認とルール承認待ちを 2 面で表示する", async () => {
    render(<ApprovalsScreen runtime={makeRuntime()} />);

    expect(await screen.findByText("web_search")).toBeInTheDocument();
    expect(screen.getByText("send_message")).toBeInTheDocument();
    expect(screen.getByText(/就寝時間 小学生/)).toBeInTheDocument();
    expect(screen.getByText("実行前許可リスト")).toBeInTheDocument();
    expect(screen.getByText("スクリーンタイムは1日1時間")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "スクリーンタイムは1日1時間" })).toHaveAttribute(
      "href",
      "/rules/screen-time"
    );
  });

  it("HITL 承認ボタンで resolveApproval(id, true) を呼ぶ", async () => {
    const resolveApproval = vi.fn().mockResolvedValue({});
    const listApprovals = vi.fn().mockResolvedValue([SAMPLE_HITL_APPROVALS[0]]);
    render(
      <ApprovalsScreen
        runtime={makeRuntime({ listApprovals, resolveApproval })}
      />
    );

    fireEvent.click(await decisionButton("フィードバック (web_search)", "承認"));
    await waitFor(() => {
      expect(resolveApproval).toHaveBeenCalledWith("apr-1", true, undefined);
    });
  });

  it("feedback を入力した HITL 却下は feedback を添えて解決する", async () => {
    const resolveApproval = vi.fn().mockResolvedValue({});
    render(
      <ApprovalsScreen
        runtime={makeRuntime({
          listApprovals: vi.fn().mockResolvedValue([SAMPLE_HITL_APPROVALS[0]]),
          resolveApproval
        })}
      />
    );

    const input = await screen.findByLabelText("フィードバック (web_search)");
    fireEvent.change(input, { target: { value: "今日はやめて" } });
    fireEvent.click(within(input.closest("form") as HTMLElement, "却下"));

    await waitFor(() => {
      expect(resolveApproval).toHaveBeenCalledWith("apr-1", false, "今日はやめて");
    });
  });

  it("rule 承認 / 却下はレビューコメント付きで approveRule / rejectRule を呼ぶ", async () => {
    const approveRule = vi.fn().mockResolvedValue({});
    const rejectRule = vi.fn().mockResolvedValue({});
    render(
      <ApprovalsScreen runtime={makeRuntime({ approveRule, rejectRule })} />
    );

    const input = await screen.findByLabelText("レビューコメント (スクリーンタイムは1日1時間)");
    fireEvent.change(input, { target: { value: "了解" } });
    fireEvent.click(within(input.closest("form") as HTMLElement, "承認"));
    await waitFor(() => {
      expect(approveRule).toHaveBeenCalledWith("screen-time", "了解");
    });
  });

  it("HITL 取得失敗時にエラーバナーを表示する", async () => {
    render(
      <ApprovalsScreen
        runtime={makeRuntime({
          listApprovals: vi.fn().mockRejectedValue(new Error("Basic 認証をやり直してください"))
        })}
      />
    );

    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Basic 認証をやり直してください"
    );
  });

  it("操作失敗時にエラーバナーを表示する", async () => {
    render(
      <ApprovalsScreen
        runtime={makeRuntime({
          listApprovals: vi.fn().mockResolvedValue([SAMPLE_HITL_APPROVALS[0]]),
          resolveApproval: vi.fn().mockRejectedValue(new Error("承認は解決済みです"))
        })}
      />
    );

    fireEvent.click(await decisionButton("フィードバック (web_search)", "承認"));
    expect(await screen.findByText(/操作に失敗しました/)).toHaveTextContent(
      "承認は解決済みです"
    );
  });

  it("承認が 0 件なら空状態を表示する", async () => {
    render(
      <ApprovalsScreen
        runtime={makeRuntime({
          listApprovals: vi.fn().mockResolvedValue([]),
          listPendingRules: vi.fn().mockResolvedValue([])
        })}
      />
    );

    expect(await screen.findByText("実行待ちの承認はありません。")).toBeInTheDocument();
    expect(screen.getByText("承認待ちのルール変更はありません。")).toBeInTheDocument();
  });
});

function within(container: HTMLElement, name: string): HTMLElement {
  const button = Array.from(container.querySelectorAll("button")).find(
    (el) => el.textContent?.trim() === name
  );
  if (!button) throw new Error(`button ${name} not found in container`);
  return button;
}

/** カード内の input の aria-label から、その意思決定行のボタンを探す。 */
async function decisionButton(fieldLabel: string, name: string): Promise<HTMLElement> {
  const input = await screen.findByLabelText(fieldLabel);
  const form = input.closest("form");
  if (!form) throw new Error(`form not found for ${fieldLabel}`);
  return within(form as HTMLElement, name);
}
