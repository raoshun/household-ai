/**
 * ChatScreen の統合検証: 一覧読込・?thread= 同期・作成/フォーク/削除の導線、
 * そして 401 エラー時のサインイン促し表示 (契約 §3 認証)。
 */
import { beforeEach, describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { ChatScreen } from "@/components/chat/ChatScreen";
import type { ChatRuntime } from "@/components/chat/runtime";
import type { ApiError } from "@/lib/api";
import { sessionFixture } from "./chat-fixtures";

function createFakeRuntime(overrides: Partial<ChatRuntime> = {}): ChatRuntime {
  return {
    fetchSessions: vi.fn(async () => ({
      sessions: [
        sessionFixture({ threadId: "thread-1", title: "既存スレッド" }),
        sessionFixture({ threadId: "thread-2", title: "別スレッド" }),
      ],
      pendingApprovalsByThread: { "thread-2": 1 },
    })),
    createSession: vi.fn(async () => sessionFixture({ threadId: "thread-new", title: "新しいチャット" })),
    forkSession: vi.fn(async () => ({
      forkedFromThreadId: "thread-1",
      thread: sessionFixture({ threadId: "thread-fork", title: "フォーク" }),
    })),
    renameSession: vi.fn<ChatRuntime["renameSession"]>(),
    deleteSession: vi.fn(async () => undefined),
    postTurn: vi.fn(async () => ({ turnId: "turn-1", started: true })),
    interruptTurn: vi.fn(async () => ({ turnId: null, cancelled: true })),
    resolveApproval: vi.fn<ChatRuntime["resolveApproval"]>(),
    subscribeMonitor: vi.fn(() => ({ close: () => undefined })) as unknown as ChatRuntime["subscribeMonitor"],
    ...overrides,
  };
}

function apiError(status: number): ApiError {
  const err = new Error("request failed") as ApiError;
  (err as { status?: number }).status = status;
  return err;
}

describe("ChatScreen", () => {
  beforeEach(() => {
    window.history.replaceState(null, "", "/");
  });

  it("一覧を読み込んで表示し、エラー時はサインイン促しを出す", async () => {
    const runtime = createFakeRuntime({
      fetchSessions: vi.fn(async () => {
        throw apiError(401);
      }),
    });
    render(<ChatScreen runtime={runtime} />);
    expect(await screen.findByRole("alert")).toHaveTextContent("認証が必要です");
  });

  it("?thread= が初期選択になる", async () => {
    window.history.replaceState(null, "", "/?thread=thread-2");
    const runtime = createFakeRuntime();
    render(<ChatScreen runtime={runtime} />);
    await waitFor(() => {
      expect(runtime.subscribeMonitor).toHaveBeenCalled();
    });
    const call = (runtime.subscribeMonitor as ReturnType<typeof vi.fn>).mock.calls[0]?.[0];
    expect(call?.threadId).toBe("thread-2");
  });

  it("スレッド選択で ?thread= が同期される", async () => {
    const runtime = createFakeRuntime();
    render(<ChatScreen runtime={runtime} />);
    fireEvent.click(await screen.findByText("別スレッド"));
    expect(new URLSearchParams(window.location.search).get("thread")).toBe("thread-2");
  });

  it("新しいチャット作成後に新スレッドが選択される", async () => {
    const runtime = createFakeRuntime();
    render(<ChatScreen runtime={runtime} />);
    fireEvent.click(await screen.findByRole("button", { name: "新しいチャット" }));
    await waitFor(() => {
      expect(runtime.createSession).toHaveBeenCalled();
      expect(runtime.subscribeMonitor).toHaveBeenCalledWith(
        expect.objectContaining({ threadId: "thread-new" }),
      );
    });
    expect(new URLSearchParams(window.location.search).get("thread")).toBe("thread-new");
  });

  it("削除で一覧から消え、選択中は次のスレッドへ切り替わる", async () => {
    window.history.replaceState(null, "", "/?thread=thread-1");
    const runtime = createFakeRuntime({
      fetchSessions: vi
        .fn<ChatRuntime["fetchSessions"]>()
        .mockResolvedValueOnce({
          sessions: [
            sessionFixture({ threadId: "thread-1", title: "既存スレッド" }),
            sessionFixture({ threadId: "thread-2", title: "別スレッド" }),
          ],
          pendingApprovalsByThread: {},
        })
        .mockResolvedValue({
          sessions: [sessionFixture({ threadId: "thread-2", title: "別スレッド" })],
          pendingApprovalsByThread: {},
        }),
    });
    render(<ChatScreen runtime={runtime} />);
    await screen.findByText("既存スレッド");
    const deleteButtons = screen.getAllByLabelText("削除");
    fireEvent.click(deleteButtons[0]!);
    fireEvent.click(screen.getByRole("button", { name: "削除確定" }));
    await waitFor(() => {
      expect(runtime.deleteSession).toHaveBeenCalledWith("thread-1");
    });
    await waitFor(() => {
      expect(screen.queryByText("既存スレッド")).not.toBeInTheDocument();
    });
    expect(new URLSearchParams(window.location.search).get("thread")).toBe("thread-2");
  });
});
