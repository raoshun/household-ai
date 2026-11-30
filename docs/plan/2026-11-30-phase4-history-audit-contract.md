# Phase 4 履歴・監査 実装契約 (2026-11-30)

README §15 Phase 4 (履歴・監査) の実装契約。対象 6 項目:
会話履歴 / 判断履歴 / ルール適用履歴 / バージョン履歴 / 監査ログ / セッション復元。
完了条件は本文 §5。

## 0. 開始時点の事実 (origin/main 1e412f2 で確認)

- SQLite は `app.state.rules_db_path` (`config.database_path`) に 1 ファイル。マイグレーションは `backend/app/db/migrations/` の連番 SQL (`0001_create_rule_tables.sql`・`0002_create_rule_search_index.sql`)。
- 0001 で `rules` / `rule_versions` / `approvals` / `judgment_logs` の 4 テーブル既存。`judgment_logs` (§11.6 の 7 列) は `TurnJudgmentRecorder` がターン終了時に 1 行書込 (`app/services/chat.py`)。
- `ConversationLog` (会話・ターン・メッセージ) と `JudgmentStore` (リッチ judgment) と `AuditTrail` (kind 7 値 §9.6) は **in-memory のみ**。再起動で消える。
- `AuditTrail.record()` の呼び出し点は実質 2 箇所 (`chat.py` の interrupt 系・`agent_tools.py` のツール実行)。ルール作成/改訂/承認やセッション操作の監査記録は無い。
- REST: `GET /api/history/judgments`・`POST /api/judgments` は in-memory `JudgmentStore` の read/write (`app/api/history.py`)。`/api/audit` は存在しない。セッション surface は `/api/chat/sessions*` (in-memory)。
- frontend: 画面は `/` (チャット)・`/rules*`・`/approvals` のみ。履歴・監査を見る画面は無い。`lib/api.ts` に judgments endpoint 定義あり。
- ルールのバージョン履歴 (§11.4) は REST・UI とも Phase 1/3 で実装済み (`/rules/{id}` の versions 欄)。

## 1. 範囲

README Phase 4 の 6 項目と本契約での扱い:

| README 項目 | 現状 | Phase 4 で作る |
| :--- | :--- | :--- |
| 会話履歴 | in-memory | `conversations` / `messages` (§11.1・§11.2) の永続化と復活 |
| 判断履歴 | DB 書込済・閲覧 API/画面 無 | `judgment_logs` 閲覧 API + 画面 |
| ルール適用履歴 | `judgment_logs.applied_rules_json` に有 | 判断履歴画面で適用ルールを表示。ルール変更は監査ログへ |
| バージョン履歴 | 実装済み | 追加実装なし (完了条件で既存画面を確認) |
| 監査ログ | in-memory・記録点 2 つ | `audit_logs` (§11.7) 永続化 + 記録点拡張 + REST + 画面 |
| セッション復元 | リロード復元のみ | バックエンド再起動後に会話一覧・本文が残り、続けて会話できる |

対象外: モデル切替・MCP・バックアップ (§16/Phase 5)。実行中ターンの中断続き (running 状態の復元) は対象外で、終端状態の復元のみ。

## 2. 決定

### 決定 4.1 マイグレーション `0003_create_history_tables.sql`

README §11 に厳密準拠し、列は §11.1・§11.2・§11.7 のまま (時刻列は canonical 形式 `YYYY-MM-DDTHH:MM:SS.ffffff+00:00` と CHECK 制約。0001 の既存 CHECK 句と同じ書き方)。

- `audit_logs`: `id` (INTEGER PK・rowid 別名)、`actor`、`action`、`resource_type`、`resource_id`、`details_json`、`created_at`。`details_json` は JSON 妥当性のみ CHECK (`json_valid`)、書式は作らない。
- `conversations`: `id` (TEXT PK)、`title`、`copilot_session_id`、`provider`、`model` (4 つとも入れられるが nullable は後ろ 3 つ)、`created_at`、`updated_at`。
- `messages`: `id` (TEXT PK)、`conversation_id` (FK → conversations、`ON DELETE CASCADE`)、`role`、`content`、`created_at`、`metadata_json` (nullable・`json_valid` CHECK)。

### 決定 4.2 AuditTrail の永続化

`AuditTrail` は in-memory を primary としたまま、書込時に任意の sink (`AuditSink.record(entry) -> None`) へミラー書き込みする。sink は `AuditLogRepository` が実装し §11.7 への INSERT を担う。マッピングは `resource_type <- kind`・`resource_id <- target`・`details_json <- detail` で、`actor`/`action`/`created_at` は同名。起動時は最新 `max_entries` 件を DB から読み戻し、entry_id の連番採番は DB `id` の最大値に合わせて継続する (`aud-%06d`)。sink 書込失敗 (制約違反等) は監査本体の記録を止めない (握って続行)。`max_entries` の window 切り捨ては DB では行わない (DB が全件の正)。

### 決定 4.3 ConversationLog の永続化

ホットパス (queue・pump・frame replay) は in-memory のまま、永続化が必要な事実だけ DB へミラー書き込みする:

- `start_conversation` -> conversations INSERT。
- ターン確定時 (`complete_turn`) に user / assistant メッセージを messages INSERT (delta は書かない)。
- `rename_conversation` -> UPDATE (title・updated_at)。`delete_conversation` -> conversations 削除で cascade。
- 起動時に conversations / messages を読み戻し、`/api/chat/sessions` が再起動後も同一 id・本文で応答する。queued/started の実行中ターン状態は復元しない (終端状態のみ)。

### 決定 4.4 監査の記録点拡張

`AuditTrail.record()` を以下へ追加する (kind は既存 7 値范围内使用し、新規 kind は追加しない):

| イベント | kind | actor | 例 target |
| :--- | :--- | :--- | :--- |
| ルール作成・改訂・アーカイブ・削除 | `rule_mutation` | 認証ユーザー名 | rule_id |
| ルール承認・却下 (Phase 1 面) | `approval` | 審査者 | rule_id |
| HITL 承認・却下 (Phase 3 面) | `approval` | family | permission id |
| セッション作成・削除・リネーム | `session` | family | thread id |
| ツール実行 (既存) | `tool_execution` | agent | 既存 |

detail に秘密情報 (Basic 認証 文字列・token) を入れないことは既存不変。

### 決定 4.5 閲覧 REST

Basic 認証は rules / chat と同じ (`require_api_user`)。

- `GET /api/audit` — audit_logs 一覧。query: `kind`・`actor`・`resource_id`・`limit` (既定 50・max 500)・`offset`。新しい順 (`id DESC`)。行は §11.7 列を snake key の dict とし、`details_json` は parse して `details`。
- `GET /api/audit/timeline?session_id=` — 既存 `AuditTrail.timeline()` の session_id join (§12.4) の永続版。
- `GET /api/history/judgment-logs` — judgment_logs 一覧。query: `conversation_id`・`limit`・`offset`。新しい順 (`id DESC`)。既存 `GET /api/history/judgments` (rich JudgmentStore) は変更しない。

### 決定 4.6 frontend `/history` 画面

ヘッダー導線を 1 本追加し、`/history` にタブ 2 つの単一画面を作る:

- **判断履歴タブ**: `GET /api/history/judgment-logs` の一覧 (作成時刻・provider・model・適用ルール) と行クリックの詳細 (`applied_rules_json` を整形表示)。
- **監査ログタブ**: `GET /api/audit` の一覧 (時刻・actor・kind・action・target) と kind / actor フィルター、limit/offset ページング。
- 時刻表示は既存 `DateTime.tsx` の +09:00 表示規約に従う。テストは既存 vitest + testing-library パターン。

### 決定 4.7 セッション復元の完成条件

`make ui` スタックで会話を作り、**backend コンテナだけ再起動** (`docker compose restart api`) した後、ブラウザリロードでスレッド一覧と会話本文が残り、続けて発言できること。これを e2e evidence に含める。

## 3. 検証

- 各スライスは unit test (SQLite は既存 0001 系テストの一時ファイルパターン踏襲) + `make lint` + `make test`。
- frontend は `npm run lint`・`npm test` (vitest) + `tsc --noEmit`。
- 最終スライスは compose スタックでブラウザ実証 (Phase 3 の `docs/evidence/phase3-browser-proof.md` と同形式で `phase4-browser-proof.md`)。

## 4. スライス分割 (コミット単位・個別 PR)

1. **A**: マイグレーション 0003 + `AuditLogRepository` + AuditTrail sink 永続化・読み戻し + unit test
2. **B**: 監査記録点拡張 (ルール操作・承認操作・セッション操作) + unit test
3. **C**: `GET /api/audit`・`/api/audit/timeline`・`/api/history/judgment-logs` + tests
4. **D**: conversations/messages 永続化 + 起動時復元 (セッション復元) + tests
5. **E**: frontend `/history` 画面 (判断履歴・監査ログ) + ナビ + tests
6. **F**: compose 通しブラウザ実証 + `docs/evidence/phase4-browser-proof.md` (backend 再起動含)

A が B・C の基盤、D は A と独立だが C の REST より前、E は C/D の API を受ける。各スライス単独で lint/test が通ること。

## 5. Phase 4 完了条件 (README §15)

ブラウザから履歴・監査が確認できること:

1. `/history` 判断履歴タブに実際の会話ターン由来の `judgment_logs` 行 (provider/model・適用ルール付き) がブラウザ表示される。
2. `/history` 監査ログタブにルール作成->改訂->承認と HITL 承認の一連が actor 付きで残り、kind フィルターが効く。
3. ルール詳細のバージョン履歴画面 (既存) で v1->v2 が確認できる (据え置き確認)。
4. backend 再起動後にスレッド一覧・会話本文が残り、続けて会話できる (決定 4.7)。
5. 上記の evidence 文書 + スクリーンショットが `docs/evidence/` に置かれ、`make lint` / `make test` / frontend テストが green。
