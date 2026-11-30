/**
 * Service 再起動後の transcript frame 再生検証 (契約 §3 テスト方針)。
 * backend の restore は delta なしの message_complete + run_finished を
 * 再払い出しするため、その列だけで turn 本文と完了状態が復元されること。
 * 本文は restore frame が text_preview を持つことで frame 正規化を通過する
 * (#29 の restore text_preview 修正に対応)。
 */
import { describe, expect, it } from "vitest";

import { applyMonitorFrames, createTranscriptState } from "../src/lib/agui/reducer";
import { makeFrame, stateWithFrames } from "./chat-fixtures";

describe("Service 再起動後の transcript frame 再生", () => {
  it("restore 列 (message_complete + run_finished) だけで本文と完了状態が復元する", () => {
    const text = "こんにちは。お住まいの件ですね。";
    // backend restore は delta なしで message_complete + run_finished のみを再払い出しする。
    // message_complete に text / text_preview の双方を含めるのは restore 専用 (#29 修正)。
    const state = stateWithFrames([
      ["message_complete", "t1", { message_id: "m-1", text, text_preview: text }],
      ["run_finished", "t1", { stop_reason: "end_turn" }],
    ]);
    const turn = state.turns.get("t1");
    expect(turn?.text).toBe(text);
    expect(turn?.status).toBe("finished");
    expect(turn?.textComplete).toBe(true);
  });

  it("text を欠く restore frame でも text_preview 経由で本文が復元する", () => {
    // frontend の frame 正規化 (monitor.ts) は message_complete から
    // text_preview のみ残すため、text が消えても本文が落ちないこと。
    const text = "猫の食事の件ですね。";
    const state = createTranscriptState("thread-restore");
    const frame = {
      ...makeFrame("message_complete", "t1", { message_id: "m-1", text_preview: text }),
    };
    applyMonitorFrames(state, [frame]);
    expect(state.turns.get("t1")?.text).toBe(text);
  });
});
