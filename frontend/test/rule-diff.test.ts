import { describe, expect, it } from "vitest";
import { diffLines } from "@/components/rules/diff";

describe("diffLines", () => {
  it("同一 text は equal のみ", () => {
    const rows = diffLines("a\nb\nc", "a\nb\nc");
    expect(rows.every((row) => row.kind === "equal")).toBe(true);
  });

  it("1 行の置換を removed + added として返す", () => {
    const rows = diffLines("a\nb\nc", "a\nB\nc");
    expect(rows).toEqual([
      { kind: "equal", beforeLine: "a", afterLine: "a" },
      { kind: "removed", beforeLine: "b", afterLine: null },
      { kind: "added", beforeLine: null, afterLine: "B" },
      { kind: "equal", beforeLine: "c", afterLine: "c" },
    ]);
  });

  it("追加・削除のみの行を区別する", () => {
    const rows = diffLines("a\nb", "a\nb\nc");
    expect(rows.filter((row) => row.kind === "added")).toEqual([
      { kind: "added", beforeLine: null, afterLine: "c" },
    ]);
    const removed = diffLines("a\nb\nc", "a\nc");
    expect(removed.filter((row) => row.kind === "removed")).toEqual([
      { kind: "removed", beforeLine: "b", afterLine: null },
    ]);
  });
});
