# Phase 3 証跡: ブラウザ 1 画面での実証 (Issue #19)

実施日: 2026-11-30。契約: [docs/plan/2026-11-29-phase3-web-ui-contract.md](../plan/2026-11-29-phase3-web-ui-contract.md) §5。
結論: **完了条件 (1)(2)(3) をすべて実ブラウザ (Chromium) で確認**。過程で判明した
実バグ 5 件をブランチ内で修正した (下表)。

## 検証スタック

| 項目 | 値 |
| :--- | :--- |
| バックエンド | `docker compose` の `api` サービス。`.local/ui-port-override.yml` で `127.0.0.1:18000:8000` のループバック公開 |
| フロントエンド | `next dev -p 3000` をホストで起動。`BACKEND_ORIGIN=http://127.0.0.1:18000` |
| 認証 | `API_USERS_JSON` による Basic 認証 (ユーザー `evidence`、パスワードはローカルファイル生成)。Next rewrite が 401 challenge を透過しブラウザ側で認証 |
| モデル | `AI_MODEL=gemma4:e2b` (Ollama、ローカル) |
| 操作 | Playwright (chromium) によるスクリプト操作 + スクリーンショット。`DEMO_RULE_TOOLS=on` (既定) |

注意: デモ起動のため agent のルール系ツールはメモリ上の Demo RuleStore へ書き、
Phase 2 の永続 Rules REST (`/api/rules`) とは別系統である。UI 側のルール CRUD
(条件 2・ルール版承認) は永続ストアに対する実操作であり、これは分離して検証した。

## 条件 1: 新しい会話でストリーミング + tool 進捗 + その場の HITL 承認

1. 「新しいチャット」→ 送信 → thinking / assistant のストリーミングと tool call が
   表示された。
2. `ask` モード(rule 提案)でスレッド内に「承認待ち」HITL カードが出る → カードの
   「承認」で即時解決 → 続行の返答を確認。

SSE frame 分布実測 (`POST /api/agui/run`、thread `conv-d654b4b310e5`・43.9 秒):

| event | 数 |
| :--- | ---: |
| `agent_run_started` | 1 |
| `heartbeat` | 6 |
| `thinking_delta` | 116 |
| `assistant_text_delta` | 5 |
| `message_complete` | 1 |
| `run_finished` | 1 |

tool call / 承認 frame のブリッジは HMR を経由しない直接計測に加え、
ブラウザ上のカード表示 (03, 04) で確認した。

| 画像 | 内容 |
| :--- | :--- |
| ![01](phase3/01-chat-new-thread.png) | 新しいチャット直後 |
| ![02](phase3/02-chat-streaming-tool-call.png) | ストリーミング出力と tool call |
| ![03](phase3/03-chat-hitl-card.png) | スレッド内の HITL「承認待ち」カード |
| ![04](phase3/04-chat-hitl-approved.png) | カードで承認後の続行 |

備考: grant の one-shot セマンティクス (契約 §12.4) により、同じツールへの 2 回目の
提案でモデルが失敗を説明する応答を返す挙動があった。仕様通りの挙動として記録する。

## 条件 2: ルールの作成・検索・編集と version 履歴

-rules 一覧 → 新規作成 (カテゴリ 子育て) →「ルールを作成しました (承認待ち)」
→ 詳細で v1 確認 → 編集で本文変更 →「v2 として改訂を保存しました (承認待ち)」
→ 詳細のバージョン一覧に v1/v2 → 検索「食器洗い機」で 1 件 (有効化後は 10 枚目)。

| 画像 | 内容 |
| :--- | :--- |
| ![05](phase3/05-rules-list-empty.png) | ルール一覧 |
| ![06](phase3/06-rules-create-success.png) | 作成成功 (承認待ち) |
| ![07](phase3/07-rules-detail-v1.png) | 詳細 v1 |
| ![08](phase3/08-rules-revise-success.png) | 改訂 v2 保存 |
| ![09](phase3/09-rules-detail-v2-versions.png) | バージョン一覧 (v1/v2) |
| ![10](phase3/10-rules-search-active.png) | 検索結果 (承認後・有効 v2) |

## 条件 3: 承認画面での HITL / ルール版の両操作

1. **ルール版**: `/approvals` の「ルール変更の承認」に `食器洗い機の開始 承認待ち v2`
   が表示 (11) → 「承認」→ 一覧から消え (12)、`/rules` 検索で有効 v2 として引ける (10)。
2. **HITL**: チャットで `propose_rule` の承認待ちカードを作成 (13) → `/approvals` の
   「実行承認 (AI のツール実行)」に同一の `propose_rule` 承認待ちが出 (14)、「承認」で
   両面が空になることを確認 (15)。

| 画像 | 内容 |
| :--- | :--- |
| ![11](phase3/11-approvals-rule-plane.png) | 承認画面: ルール版承認待ち |
| ![12](phase3/12-approvals-rule-approved.png) | ルール承認後 |
| ![13](phase3/13-chat-hitl-card-second.png) | チャット側の HITL カード |
| ![14](phase3/14-approvals-hitl-plane.png) | 承認画面: HITL `propose_rule` |
| ![15](phase3/15-approvals-hitl-resolved.png) | HITL 承認後 (両面クリーン) |

## 検証過程で発見・修正したバグ (本ブランチのコミット)

| コミット | 内容 |
| :--- | :--- |
| `8012297` | `make ui-up/ui-down` (ブラウザ stack 起動ターゲット) |
| `5fbf64f` | Next rewrite で same-origin `/api` → `BACKEND_ORIGIN` 転送 (404 の訂正) |
| `8928c70` | SSE プロキシの gzip バッファリング無効化 (`compress: false`)。無効化前は event が一括・遅延配送されストリーミング不可 |
| `c41ef19` | `ask` モード tool を PermissionBroker の HITL 承認へ接続 |
| `ad81548` | 承認解決の監査呼び出しを AuditTrail 契約へ修正 |
| `33fcda6` | 承認 frame をスレッド series へ bridging (チャット内カード表示に必要) |
| `054d6ee` | runtime prop 既定値 `{}` の不安定参照で 4 画面が無限再取得 (実測 361 req/5s → 1 req/5s)。編集フォームに打ち込んだ値が refetch で消える症状も併せて解消。回帰テスト追加 |

修正後のフロント検証: `tsc --noEmit` OK、vitest 59 test すべて成功。
