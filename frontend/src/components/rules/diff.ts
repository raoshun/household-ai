/**
 * 行単位の前後差分 (ルール編集画面専用、依存なし)。
 *
 * 目的は「変更前 Markdown / 編集中 draft」の並記表示なので、LCS を素直に
 * 解いて equal / added / removed の行系列へ変換する。ルール本文は小さい
 * (1MiB 上限だが通常は数十行) ため O(n·m) で十分。
 */
export type DiffRow = {
  kind: "equal" | "added" | "removed";
  beforeLine: string | null;
  afterLine: string | null;
};

export function diffLines(before: string, after: string): DiffRow[] {
  const beforeLines = before.split("\n");
  const afterLines = after.split("\n");
  const rows: DiffRow[] = [];

  let i = 0;
  let j = 0;
  // 共通接頭辞
  while (i < beforeLines.length && j < afterLines.length && beforeLines[i] === afterLines[j]) {
    rows.push({ kind: "equal", beforeLine: beforeLines[i], afterLine: afterLines[j] });
    i += 1;
    j += 1;
  }
  // 共通接尾辞 (先に数えておく)
  let suffix = 0;
  while (
    suffix < beforeLines.length - i &&
    suffix < afterLines.length - j &&
    beforeLines[beforeLines.length - 1 - suffix] ===
      afterLines[afterLines.length - 1 - suffix]
  ) {
    suffix += 1;
  }

  const midBefore = beforeLines.slice(i, beforeLines.length - suffix);
  const midAfter = afterLines.slice(j, afterLines.length - suffix);

  if (midBefore.length === 0) {
    for (const line of midAfter) rows.push({ kind: "added", beforeLine: null, afterLine: line });
  } else if (midAfter.length === 0) {
    for (const line of midBefore) rows.push({ kind: "removed", beforeLine: line, afterLine: null });
  } else {
    for (const row of lcsDiff(midBefore, midAfter)) rows.push(row);
  }

  for (let k = suffix - 1; k >= 0; k -= 1) {
    const line = beforeLines[beforeLines.length - 1 - k];
    rows.push({ kind: "equal", beforeLine: line, afterLine: line });
  }
  return rows;
}

function lcsDiff(before: string[], after: string[]): DiffRow[] {
  const n = before.length;
  const m = after.length;
  // dp[i][j] = before[i..] と after[j..] の LCS 長
  const dp: number[][] = Array.from({ length: n + 1 }, () => new Array<number>(m + 1).fill(0));
  for (let i = n - 1; i >= 0; i -= 1) {
    for (let j = m - 1; j >= 0; j -= 1) {
      dp[i][j] =
        before[i] === after[j] ? dp[i + 1][j + 1] + 1 : Math.max(dp[i + 1][j], dp[i][j + 1]);
    }
  }
  const rows: DiffRow[] = [];
  let i = 0;
  let j = 0;
  while (i < n && j < m) {
    if (before[i] === after[j]) {
      rows.push({ kind: "equal", beforeLine: before[i], afterLine: after[j] });
      i += 1;
      j += 1;
    } else if (dp[i + 1][j] >= dp[i][j + 1]) {
      rows.push({ kind: "removed", beforeLine: before[i], afterLine: null });
      i += 1;
    } else {
      rows.push({ kind: "added", beforeLine: null, afterLine: after[j] });
      j += 1;
    }
  }
  while (i < n) {
    rows.push({ kind: "removed", beforeLine: before[i], afterLine: null });
    i += 1;
  }
  while (j < m) {
    rows.push({ kind: "added", beforeLine: null, afterLine: after[j] });
    j += 1;
  }
  return rows;
}
