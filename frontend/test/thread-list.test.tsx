/**
 * ThreadList の表示と操作 (選択・作成・リネーム・フォーク・削除) の検証。
 */
import { describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen } from "@testing-library/react";
import { ThreadList } from "@/components/chat/ThreadList";
import { sessionFixture } from "./chat-fixtures";

function renderList(overrides: Partial<Parameters<typeof ThreadList>[0]> = {}) {
  const props = {
    sessions: [
      sessionFixture({ threadId: "thread-1", title: "買物リスト" }),
      sessionFixture({ threadId: "thread-2", title: "写真整理", pendingApprovalCount: 2 }),
      sessionFixture({ threadId: "thread-3", title: "昔の話", closedAt: "2026-11-28T00:00:00Z" }),
    ],
    selectedThreadId: "thread-1" as string | null,
    loading: false,
    onSelect: vi.fn(),
    onCreate: vi.fn(),
    onRename: vi.fn(),
    onFork: vi.fn(),
    onDelete: vi.fn(),
    ...overrides,
  };
  render(<ThreadList {...props} />);
  return props;
}

describe("ThreadList", () => {
  it("タイトルの一覧と pending バッジ・終了チップを表示する", () => {
    renderList();
    expect(screen.getByText("買物リスト")).toBeInTheDocument();
    expect(screen.getByText("写真整理")).toBeInTheDocument();
    expect(screen.getByText("2")).toBeInTheDocument();
    expect(screen.getByText("昔の話")).toBeInTheDocument();
    expect(screen.getByText("終了")).toBeInTheDocument();
  });

  it("スレッド名クリックで onSelect を呼ぶ", () => {
    const props = renderList();
    fireEvent.click(screen.getByText("写真整理"));
    expect(props.onSelect).toHaveBeenCalledWith("thread-2");
  });

  it("新しいチャットボタンで onCreate を呼ぶ", () => {
    const props = renderList();
    fireEvent.click(screen.getByRole("button", { name: "新しいチャット" }));
    expect(props.onCreate).toHaveBeenCalled();
  });

  it("リネーム: 鉛筆 → 入力 → Enter で onRename", () => {
    const props = renderList();
    fireEvent.click(screen.getAllByLabelText("リネーム")[1]);
    const input = screen.getByLabelText("タイトル");
    fireEvent.change(input, { target: { value: "アルバム整理" } });
    fireEvent.keyDown(input, { key: "Enter" });
    fireEvent.submit(input.closest("form") as HTMLFormElement);
    expect(props.onRename).toHaveBeenCalledWith("thread-2", "アルバム整理");
  });

  it("フォークボタンで onFork を呼ぶ", () => {
    const props = renderList();
    fireEvent.click(screen.getAllByLabelText("フォーク")[0]);
    expect(props.onFork).toHaveBeenCalledWith("thread-1");
  });

  it("削除は 2 段階確認で onDeleted を呼ぶ", () => {
    const props = renderList();
    fireEvent.click(screen.getAllByLabelText("削除")[0]);
    expect(props.onDelete).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "削除確定" }));
    expect(props.onDelete).toHaveBeenCalledWith("thread-1");
  });

  it("空一覧ではガイド文を表示する", () => {
    renderList({ sessions: [] });
    expect(screen.getByText(/スレッドがありません/)).toBeInTheDocument();
  });
});
