/**
 * `/` チャット画面テスト共通のフレーム/DTO フィクスチャ。
 * backend の SSE frame wire 形式 (snake_case) を模した合成データを作る。
 */
import { applyMonitorFrames, createTranscriptState, type TranscriptState } from "@/lib/agui/reducer";
import type { AnyMonitorFrame } from "@/lib/monitor";
import type { ChatSessionDto } from "@/lib/types";

let seq = 0;

export function resetFrameSeq(): void {
  seq = 0;
}

export function makeFrame(
  eventType: string,
  turnId: string | null = "turn-1",
  payload: Record<string, unknown> = {},
  overrides: Record<string, unknown> = {},
): AnyMonitorFrame {
  seq += 1;
  return {
    event_id: `ev-${seq}`,
    seq,
    event_type: eventType,
    created_at: "2026-11-29T01:00:00Z",
    turn_id: turnId,
    thread_id: "thread-1",
    session_id: "session-1",
    payload,
    ...overrides,
  } as unknown as AnyMonitorFrame;
}

/** 指定イベント列から reducer を通して TranscriptState を組み立てる。 */
export function stateWithFrames(
  events: Array<[eventType: string, turnId: string | null, payload?: Record<string, unknown>]>,
  threadId = "thread-1",
): TranscriptState {
  const state = createTranscriptState(threadId);
  applyMonitorFrames(state, events.map(([type, turnId, payload]) => makeFrame(type, turnId, payload)));
  return state;
}

export function sessionFixture(overrides: Partial<ChatSessionDto> = {}): ChatSessionDto {
  return {
    threadId: "thread-1",
    sessionId: "session-1",
    title: "テストスレッド",
    createdAt: "2026-11-29T01:00:00Z",
    closedAt: null,
    model: "test-model",
    turnCount: 1,
    pendingApprovalCount: 0,
    ...overrides,
  };
}
