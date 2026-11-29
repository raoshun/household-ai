/**
 * Transcript / ApprovalCard のレンダリング検証 (契約 §3 テスト方針:
 * vitest + @testing-library、合成 frames で再生する)。
 */
import { describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { ApprovalCard } from "@/components/chat/ApprovalCard";
import { Transcript } from "@/components/chat/Transcript";
import { stateWithFrames } from "./chat-fixtures";

const noopResolve = async (): Promise<void> => undefined;

describe("Transcript", () => {
  it("空の状態ではプレースホルダを表示する", () => {
    const state = stateWithFrames([]);
    render(<Transcript state={state} onResolve={noopResolve} />);
    expect(screen.getByText(/メッセージを送信すると/)).toBeInTheDocument();
  });

  it("user 発話と assistant のストリーミングテキストを描画する", () => {
    const state = stateWithFrames([
      ["agent_run_started", "turn-1", { input_preview: "買物に何を買う?" }],
      ["assistant_text_delta", "turn-1", { delta: "おすすめは" }],
      ["assistant_text_delta", "turn-1", { delta: "豆腐と小松菜" }],
    ]);
    render(<Transcript state={state} onResolve={noopResolve} />);
    expect(screen.getByText("買物に何を買う?")).toBeInTheDocument();
    expect(screen.getByText(/豆腐と小松菜/)).toBeInTheDocument();
  });

  it("tool_call の進捗 status を表示する", () => {
    const state = stateWithFrames([
      ["tool_call_started", "turn-1", { tool_call_id: "tc-1", tool_name: "write_shopping_list" }],
      ["tool_call_complete", "turn-1", { tool_call_id: "tc-1", status: "complete" }],
    ]);
    render(<Transcript state={state} onResolve={noopResolve} />);
    expect(screen.getByText("write_shopping_list")).toBeInTheDocument();
    expect(screen.getByText("完了")).toBeInTheDocument();
  });

  it("承認待ちフレームから承認カードを表示し、承認で onResolve を呼ぶ", async () => {
    const onResolve = vi.fn(async () => undefined);
    const state = stateWithFrames([
      [
        "approval_requested",
        "turn-1",
        {
          approval_id: "ap-1",
          tool_name: "deletePhoto",
          arguments: { path: "/photos/a.jpg" },
          reason: "写真を削除します",
          status: "pending",
        },
      ],
    ]);
    render(<Transcript state={state} onResolve={onResolve} />);
    expect(screen.getByText("deletePhoto")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "承認" }));
    await waitFor(() => {
      expect(onResolve).toHaveBeenCalledWith("ap-1", true, undefined);
    });
  });

  it("解決済みの承認はカードを表示しない", () => {
    const state = stateWithFrames([
      ["approval_requested", "turn-1", { approval_id: "ap-1", tool_name: "rm", status: "pending" }],
      ["approval_resolved", "turn-1", { approval_id: "ap-1", status: "approved" }],
    ]);
    render(<Transcript state={state} onResolve={noopResolve} />);
    expect(screen.queryByRole("button", { name: "承認" })).not.toBeInTheDocument();
  });

  it("turn エラーを表示する", () => {
    const state = stateWithFrames([
      ["error", "turn-1", { message: "LLM が応答しません", error_type: "llm_error" }],
    ]);
    render(<Transcript state={state} onResolve={noopResolve} />);
    expect(screen.getByRole("alert")).toHaveTextContent("LLM が応答しません");
  });
});

describe("ApprovalCard", () => {
  const record = {
    approval_id: "ap-1",
    tool_name: "send_email",
    arguments: { to: "mom@example.com" },
    reason: "メールを送信します",
  };

  it("ツール名・理由・引数を表示する", () => {
    render(<ApprovalCard record={record} onSubmit={noopResolve} />);
    expect(screen.getByText("send_email")).toBeInTheDocument();
    expect(screen.getByText("メールを送信します")).toBeInTheDocument();
    expect(screen.getByText(/mom@example.com/)).toBeInTheDocument();
  });

  it("承認・却下ボタンで onSubmit を呼ぶ", async () => {
    const onSubmit = vi.fn(async () => undefined);
    render(<ApprovalCard record={record} onSubmit={onSubmit} />);
    fireEvent.click(screen.getByRole("button", { name: "承認" }));
    await waitFor(() => {
      expect(onSubmit).toHaveBeenLastCalledWith(true, undefined);
    });
    fireEvent.click(screen.getByRole("button", { name: "却下" }));
    await waitFor(() => {
      expect(onSubmit).toHaveBeenLastCalledWith(false, undefined);
    });
  });

  it("feedback を添えて reject できる", async () => {
    const onSubmit = vi.fn(async () => undefined);
    render(<ApprovalCard record={record} onSubmit={onSubmit} />);
    fireEvent.change(screen.getByLabelText("feedback"), { target: { value: "やめて" } });
    fireEvent.click(screen.getByRole("button", { name: "却下" }));
    await waitFor(() => {
      expect(onSubmit).toHaveBeenCalledWith(false, "やめて");
    });
  });

  it("onSubmit が失敗するとエラーを表示する", async () => {
    const onSubmit = vi.fn(async () => {
      throw new Error("解決に失敗");
    });
    render(<ApprovalCard record={record} onSubmit={onSubmit} />);
    fireEvent.click(screen.getByRole("button", { name: "承認" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("解決に失敗");
  });
});
