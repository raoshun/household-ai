# Phase 4 証跡: ブラウザ 1 画面での実証 (Issue #29)

Phase 4 実装契約 (`docs/plan/2026-11-30-phase4-history-audit-contract.md`) §5 の検証条件 1〜5 を、
compose 起動の本番構成 (Basic 認証付きブラウザ) で実際に動かし、スクリーンショットに収めた記録。
撮影は Playwright (chromium、ヘッドレス) で行い、画像は `docs/evidence/phase4/` に保存した。

## 検証スタック

| 項目 | 値 |
| :--- | :--- |
| backend | uvicorn (compose 内 `api` サービス、`scripts/run_api.sh`) を `127.0.0.1:18000` ループバックのみへ公開 (`.local/ui-port-override.yml` でポートマージ。リポジトリ外・gitignore 対象) |
| frontend | `next dev -H 127.0.0.1 -p 3000` (ホスト)。`BACKEND_ORIGIN=http://127.0.0.1:18000` の origin ミラー設定 |
| 認証 | ブリッジ・監査閲覧 API は HTTP Basic。Basic ユーザー `evidence` (パスワードはリポジトリ外の`.local` 管理。Playwright の `httpCredentials` で付与し、URL 埋め込みはしない) |
| LLM | Ollama `gemma4:e2b` |
| DB | compose 内 SQLite ワンノード (`data/` ボリューム)。会話・転写・判断ログ・監査が同一 DB に永続化 |

## 条件 1: 判定ログ 1 行以上が 1 画面に確認できる

ルール作成承認 (approvals) を通した会話で `judgment_logs` に 1 行が残り、
`/history` の判断履歴セクションと判定ログ REST が同じ行を示す。

| # | 内容 | 画像 |
| :--- | :--- | :--- |
| 1 | 判定の対象会話 conv-4f86eae2065f を開いた状態 (lifestyle-001 承認フローを含むターン群) | phase4/01b-chat-thread-selected.png |
| 2 | /history 判断履歴セクションに 1 行（lifestyle-001 / version 2 / 根拠=ツール検索） | phase4/04-history-judgments.png |
| 3 | 判定ログ行の明細展開 | phase4/04b-history-judgment-detail.png |

REST 証跡 (`GET /api/judgment-logs?include_detail=true`、Basic 認証):

```json
{"logs":[{"id":1,"conversation_id":"conv-4f86eae2065f","message_id":"conv-4f86eae2065f:m8",
  "applied_rules":[{"rule_id":"lifestyle-001","source":"search_hit","tool_name":"search_rules","version":2}],
  "provider":"ollama","model":"gemma4:e2b"}],"total":1}
```

## 条件 2: audit にルール作成→承認→改訂の連鎖が残り 1 画面で確認できる

`/history` 監査ログセクションと `GET /api/audit` に同一の連鎖が載る (撮影時点で 6 件、 新しい順)。

| resource_type / action | actor |
| :--- | :--- |
| rule / rule_created | evidence |
| rule / rule_revised | evidence |
| approval / approval_resolved | evidence |
| session / session_created (2 件) | family |
| rule / read_rules | agent |

| # | 内容 | 画像 |
| :--- | :--- | :--- |
| 1 | 監査ログ一覧 (作成・承認・改訂・読取・セッション作成) | phase4/05-history-audit.png |
| 2 | 監査ログの kinds フィルタ UI | phase4/05b-history-audit-approval-filter.png |

## 条件 3: ルール v1 → v2 のバージョン履歴が 1 画面で表示できる

| # | 内容 | 画像 |
| :--- | :--- | :--- |
| 1 | ルール一覧 (lifestyle-001 が version 2 で表示) | phase4/02-rules-list.png |
| 2 | ルール詳細 (改訂後の contents と version 2) | phase4/02b-rules-detail.png |
| 3 | ルール詳細のバージョン履歴 UI | phase4/03-rules-versions.png |

## 条件 4: ブラウザリロード / backend 再起動で会話が再表示され、会話を継続できる (決定 4.7)

| # | 内容 | 画像 |
| :--- | :--- | :--- |
| 1 | backend 再起動後のスレッド一覧 (既存 6 ターン会話が先頭、最後の要約付き) | phase4/01-chat-threads-after-restart.png |
| 2 | 再起動後に会話を開く (全ターン + 実行監視ペイン) | phase4/06-chat-restart-replay.png |
| 3 | 同上の別カット (スレッド選択状態) | phase4/01b-chat-thread-selected.png |
| 4 | 新規セッション開始時 (プレースホルダのみ、会話なし) | phase4/08-chat-new-session-placeholder.png |
| 5 | 新規スレッド conv-5a942b1d7921 のターン 1 完了 | phase4/09-chat-turn1-done.png |
| 6 | ターン 1 完了後にブラウザリロード → replay から本文が再表示 (USER + ASSISTANT) | phase4/10-chat-turn1-reloaded-replay.png |
| 7 | 2 回目の backend 再起動後に conv-5a942b1d7921 を開く (2 ターン分の本文が復活) | phase4/11-chat-two-restarts-replay.png |
| 8 | 再起動後のスレッドでターン 2 を入力 (実行中・中断ボタン有効) | phase4/07-chat-followup-after-restart.png |
| 9 | ターン 2 完了 (会話継続成功) | phase4/07b-chat-followup-done.png |

REST / 状態証跡:

- `GET /api/chat/sessions/conv-4f86eae2065f/frames` (backend 再起動後): 18 フレーム、
  `replay_truncated: false`。`message_complete` の payload に `text_preview` を含む (PR #36 以降)。
- `GET /api/chat/sessions/conv-5a942b1d7921/frames` (2 度再起動後・2 ターン): 6 フレーム
  (ターンごとに `agent_run_started` / `message_complete` / `run_finished`)、`replay_truncated: false`。
- `GET /api/chat/sessions` の turn_count が会話継続で 1 → 2 へ増加 (セッション一覧のスナップショット保存済み)。

backend 再起動で失われるのはメモリ上の実行監視フレームバッファのみで、sqlite の転写から
frame を再払い出して再構築できる (本証跡では 2 回の再起動を通過)。

## 再証過程で発見し修正した不具合 (本証跡の前提)

- PR #35 (`fix(backend): 復元会話に transcript frame を再払い出し`): プロセス復元後の会話で
  AG-UI replay が空になり、ユーザーメッセージまで消えていた。転写からフレームを再構築して修正。
- PR #36 (`fix(backend): 復元 frame に text_preview を追加`): 再起動後の `message_complete`
  フレームに `text_preview` がなく、replay 時にアシスタント本文が空だった (PR #22 以来の欠落)。
  バックエンド修正 + テストで解消。

## 条件 5: Playwright 証跡保存とテスト緑

- 本ドキュメントと `docs/evidence/phase4/` のスクリーンショットが証跡。
- テスト: backend `make test` 711 通過、frontend vitest 69 通過、`tsc --noEmit` 正常
  (PR #36 時点、main a3e7e2e)。

## 既知の観察

- 一部スクリーンショット左下に Next.js dev overlay の問題バッジ (1 issue) が見える。
  favicon 404 のみで、機能への影響はない。
- 実行監視ペイン下部の注記 (「実行監視のフレームはメモリ保持で、再起動で失われる」) は
  実装時点の注意書き。決定 4.7 により転写からの再払い出しで再表示されるため実害は解消済みで、
  注記文面の更新は後続の軽微な宿題。
- モデル (gemma4:e2b) の応答に `**` の閉じ忘れなど見た目の粗さが出ることがあるが、
  Phase 4 の検証対象 (永続化・再表示・監査) とは無関係。
