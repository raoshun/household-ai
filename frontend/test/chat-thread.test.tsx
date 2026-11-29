/**
 * ChatThread の振る舞い検証: fake runtime で subscribeMonitor / postTurn /
 * resolveApproval を検証する (fetch・SSE なし)。
 */
import { describe, expect, it, vi } from "vitest";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { ChatThread } from "@/components/chat/ChatThread";
import type { ChatRuntime } from "@/components/chat/runtime";
import type { AnyMonitorFrame, MonitorOptions, MonitorSubscription } from "@/lib/monitor";
import { makeFrame, sessionFixture } from "./chat-fixtures";

interface CapturedOptions {
  onFrames: (frames: AnyMonitorFrame[]) => void;
  onStatus?: (info: { status: string }) => void;
  onError?: (err: unknown) => void;
}

function createFakeRuntime(overrides: Partial<ChatRuntime> = {}) {
  const captured: { options?: CapturedOptions; closeCount: number } = { closeCount: 0 };
  const runtime: ChatRuntime = {
    fetchSessions: vi.fn(async () => ({ sessions: [], pendingApprovalsByThread: {} })),
    createSession: vi.fn(async () => sessionFixture()),
    forkSession: vi.fn(async () => ({
      forkedFromThreadId: "thread-1",
      thread: sessionFixture({ threadId: "thread-fork" }),
    })),
    renameSession: vi.fn<ChatRuntime["renameSession"]>(),
    deleteSession: vi.fn(async () => undefined),
    postTurn: vi.fn(async () => ({ turnId: "turn-9", started: true })),
    interruptTurn: vi.fn(async () => ({ turnId: null, cancelled: true })),
    resolveApproval: vi.fn<ChatRuntime["resolveApproval"]>(),
    subscribeMonitor: vi.fn((options: MonitorOptions) => {
      captured.options = options as unknown as CapturedOptions;
      return {
        close: () => {
          captured.closeCount += 1;
        },
      } as unknown as MonitorSubscription;
    }),
    ...overrides,
  };
  return { runtime, captured };
}

describe("ChatThread", () => {
  it("購読で受けた frames を transcript に描画する", () => {
    const { runtime, captured } = createFakeRuntime();
    render(<ChatThread threadId="thread-1" runtime={runtime} />);
    expect(runtime.subscribeMonitor).toHaveBeenCalled();
    act(() => {
      captured.options?.onFrames([
        makeFrame("agent_run_started", "turn-1", { input_preview: "おやすみ" }),
        makeFrame("assistant_text_delta", "turn-1", { delta: "おやすみなさい" }),
      ]);
    });
    expect(screen.getByText("おやすみ")).toBeInTheDocument();
    expect(screen.getByText(/おやすみなさい/)).toBeInTheDocument();
  });

  it("composer の送信で postTurn を呼び、入力欄をクリアする", async () => {
    const { runtime } = createFakeRuntime();
    render(<ChatThread threadId="thread-1" runtime={runtime} />);
    const box = screen.getByLabelText("メッセージ");
    fireEvent.change(box, { target: { value: " 牛乳を買って " } });
    fireEvent.click(screen.getByRole("button", { name: "送信" }));
    await waitFor(() => {
      expect(runtime.postTurn).toHaveBeenCalledWith("thread-1", "牛乳を買って");
    });
    expect((screen.getByLabelText("メッセージ") as HTMLTextAreaElement).value).toBe("");
  });

  it("空入力では送信できない", () => {
    const { runtime } = createFakeRuntime();
    render(<ChatThread threadId="thread-1" runtime={runtime} />);
    expect(screen.getByRole("button", { name: "送信" })).toBeDisabled();
  });

  it("実行中の turn があるとき中断ボタンで interruptTurn を呼ぶ", async () => {
    const { runtime, captured } = createFakeRuntime();
    render(<ChatThread threadId="thread-1" runtime={runtime} />);
    const button = screen.getByRole("button", { name: "中断" });
    expect(button).toBeDisabled();
    act(() => {
      captured.options?.onFrames([makeFrame("agent_run_started", "turn-1")]);
    });
    expect(button).toBeEnabled();
    fireEvent.click(button);
    await waitFor(() => {
      expect(runtime.interruptTurn).toHaveBeenCalledWith("thread-1");
    });
  });

  it("承認カードから resolveApproval を呼び、onSessionsChanged を通知する", async () => {
    const onSessionsChanged = vi.fn();
    const { runtime, captured } = createFakeRuntime();
    render(
      <ChatThread
        threadId="thread-1"
        runtime={runtime}
        onSessionsChanged={onSessionsChanged}
      />,
    );
    act(() => {
      captured.options?.onFrames([
        makeFrame("approval_requested", "turn-1", {
          approval_id: "ap-1",
          tool_name: "deletePhoto",
          status: "pending",
        }),
      ]);
    });
    fireEvent.click(screen.getByRole("button", { name: "承認" }));
    await waitFor(() => {
      expect(runtime.resolveApproval).toHaveBeenCalledWith("ap-1", true, undefined);
      expect(onSessionsChanged).toHaveBeenCalled();
    });
  });

  it("postTurn 失敗時に表示し、送信は再度Possible", async () => {
    const postTurn = vi
      .fn<ChatRuntime["postTurn"]>()
      .mockRejectedValueOnce(new Error("バックエンドが混雑しています"));
    const { runtime } = createFakeRuntime({ postTurn });
    render(<ChatThread threadId="thread-1" runtime={runtime} />);
    fireEvent.change(screen.getByLabelText("メッセージ"), { target: { value: "hello" } });
    fireEvent.click(screen.getByRole("button", { name: "送信" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("バックエンドが混雑しています");
    expect((screen.getByLabelText("メッセージ") as HTMLTextAreaElement).value).toBe("hello");
  });

  it("unmount で購読を解除する", () => {
    const { runtime, captured } = createFakeRuntime();
    const { unmount } = render(<ChatThread threadId="thread-1" runtime={runtime} />);
    unmount();
    expect(captured.closeCount).toBe(1);
  });
});
