# Phase 3 Web UI 実装契約 (2026-11-29)

対象: README §15 Phase 3 (React アプリ / チャット画面 / ストリーミング表示 /
ルール一覧・詳細・編集 / 承認画面)。追跡 Issue: #19。
規範: HTTP・frame 契約は Phase 0 UI 契約 (`2026-11-11-phase0-ui-implementation-contract.md`,
以下「UI契約」) が正。本契約は **実装ギャップの解消手順** と Phase 1 実装との
衝突解決だけを定め、UI契約の語彙・frame 形・エラー写像を変更しない。

## 0. 開始時点の事実 (origin/main 8c31dc5 で確認)

- backend: `ChatService` (services/chat.py) が thread/turn/frame/fork/interrupt/
  context_usage/HITL 承認を単一所有し、UI契約 §1-§4 の業務ロジックを満たす。
  `MonitorHub` (hub.py)・`MonitorEventType` (session_events.py) も実装・テスト済み。
- backend HTTP: `main.py` は rules 7 + approvals (rule 版) 4 + health の 11 個のみ。
  UI契約 §4 の chat / agui / HITL approvals / history 系 router は **未 mount**。
- frontend: `src/lib` (api.ts の `apiPaths`・sse.ts の fetch ストリーミング・
  agui/reducer・monitor・types) は UI契約 §4 の経路・frame 語彙に沿って実装・
  テスト済み。**Next.js App Router の画面 (src/app) が 1 ページも無い**。
  依存 (next 15 / react 19 / @ag-ui/core / @copilotkit/react-ui 1.87) は lock 済み。
- 認証: HTTP Basic (決定 1.27)。frontend は `Authorization` header を付けて
  fetch / fetch-SSE する (EventSource は使わない)。

## 1. 範囲

含む: 上記 README Phase 3 の 7 項目 + Phase 3 完了条件の検証 (ブラウザから全基本機能)。

含まない:

- スレッド・会話の DB 永続化 / 会話履歴 UI / 判断履歴 UI / セッション復元 (Phase 4)。
  Phase 3 の thread 一覧はメモリ内 (`ChatService._threads`) とし、サーバー再起動で
  失われることは UI に表示しない (リロードで消える挙動の実データ化は Phase 4)。
- 監査ログ UI・バックアップ (Phase 4-5)。
- BYOK provider 追加・MCP (§16)。
- 新依存の追加 (frontend・backend とも既存 lock で実装する)。

## 2. 決定

### 決定 3.1 app 組立 (backend wiring)

- `create_app` の lifespan で `ChatService(settings=cfg)` を `start()`/`stop()` し、
  `app.state.chat_service` に保持する。router は dependency `get_chat_service` で
  取得する (rules の `app.state.rules_db_path` と同じ様式)。
- 既定では `ChatService` が `AgentRuntime` を own する (`_owns_runtime`)。provider が
  `fake` の構成 (tests/unit/fake.py) では runtime 起動のみで動作するため、既存の
  compose 開発プロファイルでもテストでも追加設定なしで動く。
- CORS を拡張: `allow_methods` に `PATCH`・`DELETE` を追加 (UI契約 §4 が PATCH/DELETE
  を含む)。header は `Authorization`・`Content-Type` のまま。

### 決定 3.2 承認 surface の住み分け (Phase 1 と UI契約 §4 の衝突解決)

`/api/approvals` の名前空間が Phase 1 (rule 版承認) と UI契約 §4 (HITL PermissionBroker)
で衝突するため、frontend `apiPaths` の先行実装に合わせて住み分ける:

- rule 版承認: `POST /api/rules/{rule_id}/approve|reject` へ移設 (rules router に追加)。
  既存 `/api/approvals/{rule_id}/approve|reject` と `GET /api/approvals` は Phase 3 で
  **削除** (frontend 切り替え済みの 1 service 構成なので互換期間を置かない)。承認待ち
  rule は `GET /api/rules?status=pending_approval` で読む。`GET /api/rules` の
  `status` query filter と UI契約 §4 の `GET /api/rules/{rule_id}/events` (SSE) は
  いずれも main に未実装で、スライス C で追加する。
- HITL 承認: UI契約 §4 の `GET /api/approvals[?status=]`・
  `GET /api/approvals/{approval_id}`・`POST /api/approvals/{approval_id}/approve|reject`
  `{feedback?}`・`POST /api/approvals/resolve-pending {approved}` を **新規実装** し、
  `ChatService.approvals/pending_approvals/approval` と `resolve_permission` に結線する。
  approval_id は PermissionBroker のもの (rule_id と別 namespace)。

### 決定 3.3 chat HTTP router (`app/api/chat.py`)

UI契約 §4「Chat / session」を `ChatService` へそのまま結線する:

- `POST /api/chat/sessions` → `create_thread`。201。
- `GET /api/chat/sessions` → `threads()` を契約形 `{sessions:[…]}` に整形し、各
  `pending_approval_count` を `pending_approvals()` で付与 (`turn_count` は `_turns`)。
- `GET /api/chat/sessions/{thread_id}` → `snapshot()`。
- `DELETE /api/chat/sessions/{thread_id}` → `delete_thread` (close + closed_at)。
- `POST …/fork` → `fork_thread`。`PATCH …` `{title}` → `rename_thread`。
- `POST …/interrupt` `{reason?}` → `cancel_turn`。`UnknownTurnError` は
  404 `unknown_error.no_active_turn` (UI契約 §4)。
- `GET …/frames?after_seq=` → `frames()`。`GET …/context-usage` → `context_usage()` §6 形。
- `POST …/turns` `{text, turn_id?}` → 202 + `post_turn` の起動 frame。
  409 busy / 422 turn_id_conflict / 429 concurrency は UI契約 §4 の error_type 写像通り
  (`ProblemEmitter` に chat 用の rule を追加)。
- 全て `require_api_user` (Basic) 配下。

### 決定 3.4 AG-UI bridge router (`app/api/agui.py`)

- `POST /api/agui/run`: body = `RunAgentInput` (threadId、`forwardedProps.text`、
  `resume[]`)。response = AG-UI SSE (`event: <TYPE>` + `data: <json>`)。手順:
  1. `resume` があれば `resolve_permission(approval_id=interrupt_id,
     approved=payload.approved, decided_by="family", feedback=payload.feedback)` で
     broker を解決し、続行 frame を同じ SSE で流す。`status:"cancelled"` は
     `approved=false` + feedback 既定文で解決。
  2. なければ `post_turn` で pump を起動 (client 切断 ≠ turn cancel は pump が保証)。
  3. `subscribe_run(thread_id, next_seq=…)` の frame series を AG-UI event へ変換:
     `agent_run_started`→`RUN_STARTED`、`message_complete`→`TEXT_MESSAGE_START/CONTENT/END`
     (`assistant_text_delta` は同 message の `TEXT_MESSAGE_CONTENT` に積む)、
     `tool_call_started/args/complete`→`TOOL_CALL_START/ARGS/END`+`TOOL_CALL_RESULT`、
     `approval_requested`→`RUN_FINISHED outcome={type:"interrupt", interrupts:[…]}`
     (UI契約 §3 の interrupt 形。`Interrupt.id = approval_id`)、
     terminal 正常→`RUN_FINISHED outcome={type:"success", result:{…}}`、
     `error`→`RUN_ERROR {message, code}`。join key は UI契約 §1 をそのまま使う。
- `GET /api/agui/run?thread_id=&after_seq=` は同一変換 generator を GET で購読
  (interrupt 解決後の continuation 用)。
- `GET /api/agui/capabilities`: agent 載せ tool の `{name, description, parameters}`
  (tool 宣言の静的メタを source し、Provider なしで列挙できる形にする)。
- `GET /api/agui/sessions/{thread_id}/events?after_seq=`: monitor SSE (heartbeat +
  thread frames + CUSTOM `interrupt`)。thread frame 系列で足りるため
  `subscribe_frames(stop_at_terminal=false)` 相当で実装。
- `POST /api/agui/sessions/{thread_id}/events` `{turns:[{text, turn_id?}]}` → 202
  `{queued:[{turn_id, seq}]}` (busy は 409)。AG-UI 固有 subpath
  (`PATCH …/events/session`・`POST …/events/fork`・`POST …/interrupt`) は §4 chat 側と
  同一 service のラッパーとして実装する。

### 決定 3.5 history / monitor 残り surface

- `GET /api/history/judgments` → `JudgmentStore.list` (thread/thread_id 両形 key を受ける)。
- `POST /api/judgments` → `JudgmentStore.record`。201。
- `GET /api/monitor/health` → `{healthy: true, hub: {subscribers, replay_limit}}` の簡易形。
  per-session health は Phase 4。
- `GET /api/rules/conflicts` は rules router 側の既存実装確認のみ (frontend 結線)。
- `GET /api/chat/sessions` の一覧には frontend `SessionsPage` が期待する
  `pendingApprovalsByThread` を併記する (UI契約 §4 の sessions[].pending_approval_count と同源)。

## 3. frontend (App Router 画面)

`frontend/src/app` を新設。lib (api/sse/agui reducer) は変更不要 — 必要なら追加のみ。
ライブラリ依存は増やさない (CSS は globe.css + CSS module)。

- `/` チャット画面: thread 一覧 (左) + スレッド表示 (右)。新規作成・rename・fork・
  削除・中断。`POST …/turns` → `GET …/frames?after_seq` SSE 追従。
  `assistant_text_delta` のストリーミング表示と `tool_call_*` の進捗表示。
  承認割り込みはスレッド内承認カード (承認/却下 + feedback) から
  `POST /api/approvals/{id}/…` で解決し、interrupt 後 continuance を再購読する。
- `/rules` 一覧 + 検索 (`GET /api/rules` の `q`)。`/rules/new` で作成フォーム。
- `/rules/[id]` 詳細 + バージョン一覧 (`GET …/versions`) + 前後 text 並記の差分表示。
- `/rules/[id]/edit` 編集。422 `validation_error.rule_text` をフィールドエラー表示。
  pending_approval 版の「承認待ち」表示。
- `/approvals` 承認画面: (a) HITL 承認 (`GET /api/approvals?status=pending`) と
  (b) rule 版承認待ち (`GET /api/rules?status=pending_approval`) の 2 面。
  `decided_by`・permission_source 表示 (UI契約 §5)。
- 認証: browser に Basic 入力させる (lib/api は Authorization 付与済みならそのまま)。
  401 はサインイン促しエラー。
- テスト: vitest + @testing-library。reducer/表示ロジック中心 (fake frames で
  ストリーミング・承認カード・エラー写像)。E2E は G の compose 手動検証 + evidence で
  代替 (Playwright 等は追加しない)。

## 4. スライス分割 (コミット単位・個別 PR)

| # | 内容 | 検証 |
| :-- | :-- | :-- |
| A | 決定 3.1-3.3: app 組立 + chat router + CORS + chat 側 error rule | TestClient + fake provider。§4 chat 全経路 + error 写像 (404/409/422/429) |
| B | 決定 3.4: AG-UI bridge (run SSE 変換・capabilities・events SSE) | 変換 unit (frame→AG-UI 系列、§1 join key 一致)。resume→broker 解決→続流 unit |
| C | 決定 3.2: rule 承認移設 + HITL approvals API | 既存 approvals テスト移設 + HITL 経路 TestClient |
| D | frontend チャット画面 (`/`) | vitest (fake SSE frames)+ typecheck |
| E | frontend ルール一覧・詳細・編集 + 検索 | vitest + typecheck |
| F | frontend 承認画面 + 認証 UX | vitest + typecheck |
| G | compose 結線 (frontend service・BACKEND_ORIGIN) + §15 Phase 3 完了条件 browser 実測 + evidence + Issue #19 close | make gate + docs/evidence/phase3-browser-proof.md |

各スライスは独立に green (backend: `make test-unit` / frontend: `npm test`+`typecheck`)。

## 5. Phase 3 完了条件 (README §15)

ブラウザ 1 画面から: (1) 新しい会話をつくり assistant のストリーミング出力と tool 進捗を
見て、必要ならその場で HITL 承認をさばける。(2) rule を作成・検索・編集し、version 履歴と
承認待ちを確認できる。(3) 承認画面で HITL / rule 版の両承認を操作できる。
検証実測は G で evidence に記録し Issue #19 を close する。
