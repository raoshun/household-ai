# Phase 5 品質・運用改善 実装契約 (2026-11-30)

README §15 Phase 5 (品質・運用改善) の実装契約。対象 6 項目:
エラー処理 / 認証 / バックアップ / データ整合性検証 / Docker運用改善 / テスト拡充。
成果物: 家庭内サーバーで常時運用できるアプリケーション。完了条件は本文 §5。

## 0. 開始時点の事実 (origin/main f5d3fe5 で確認)

- エラー表現: `app/services/exceptions.py` に problem+json (RFC 9457) の
  `ProblemEmitter` があり、`ChatServiceError` 系・`RuleValidationError`・pydantic
  validation を §10.5 の `unknown_error.*` / `validation_error.rule_text` へ写す。
  未捕捉例外は fallback で 500 `unknown_error.internal_error`。rules 系 code は
  `app/api/rules.py` で登録。呼び出しの 8 割は unit test で固定済み
  (tests/unit 579 test / 43 ファイル)。
- 認証: HTTP Basic + `API_USERS_JSON` (SHA-256 digest、fail-closed で users 無なら
  起動失敗)。`require_api_user` を router レベル dependency で rules/chat/agui/
  approvals/history/monitor 全ルータに適用済み。認証必須でない endpoint は
  `GET /api/health` のみ (compose healthcheck 用)。actor id は audit_logs に記録され
  キャパ確認済み (Phase 4 証跡)。role (admin/member) は README §12.1 のとおり分離しない。
- バックアップ: 既存機構なし。データは named volume `household-data` の
  `/app/data` (SQLite 1 ファイル + ルール Markdown ディレクトリ + 設定)。
- データ整合性: 接続ごとに `PRAGMA foreign_keys = ON` (`app/db/database.py`)。
  migration は `app/db/migrations/` 0001–0003 (`PRAGMA user_version` 方式)。
  `integrity_check` / `foreign_key_check` を運用として走る場所はない。
- Docker: compose サービスは runtime (既定 up・idle 待機) / gate・proof・auth-gate・
  ui-bridge (profile: checks) / api (profile: ui、127.0.0.1:18000 相当で publish、
  healthcheck あり)。いずれにも `restart:` -policy なし。ログ rotation 設定なし。
  CI workflow は無し (検証は Makefile の pinned image 経路)。
- frontend: API 失敗時の表示は chat のストリーム error フレームとフォームの
  簡易表示のみ。障害 (Ollama 停止・DB 破損) 時の運用手順文書は無い。
- §14.4 障害試験の内、LLM 接続失敗は Phase 2 で unit 検証済み。SQLite 破損・
  SSE 切断・セッション復元失敗の実証は未。

## 1. 範囲

| README 項目 | 現状 | Phase 5 で作る |
| :--- | :--- | :--- |
| エラー処理 | problem+json 基盤あり | 監査と発見ギャップの修正 (streaming・500 fallback・frontend 表示) |
| 認証 | Basic fail-closed 全 endpoint | 追加機能なし。不要認証 endpoint が health のみであることの gatetest と手順文書化 |
| バックアップ | なし | `make backup` (SQLite + ルール Markdown のスナップショット) と復元手順 |
| データ整合性検証 | なし | `make verify-integrity` (integrity_check + foreign_key_check + 業務不変条件) |
| Docker運用改善 | restart policy なし | 常駐サービスのrestart policy・ログ rotation・運用手順書 |
| テスト拡充 | unit 579 | 上記新設コードの test と §14.4 障害試験の補充 |

対象外: §16 の将来拡張 (MCP・Rule Auditor・家族別ルール・モデル切替)、role 権限分離、
HTTPS/リバースプロキシ、バックアップの外部転送 (cron・遠地保存は手順文書に留める)。

## 2. 決定

### 5.1 エラー処理は「監査して足りない所だけ直す」

既存 `ProblemEmitter` の taxonomy を正とする。Phase 5 で新設するのは (a) 未捕捉
例外 fallback のログ (WARNING 以上、exception traceback。秘密情報を text に混ぜない)、
(b) streaming (AG-UI run) 途中で provider が落ちた時に RUN_ERROR フレームが必ず
出てターンが terminal 状態になることの test 固定、(c) frontend が API 4xx/5xx と
RUN_ERROR を画面に出し続ける表示。監査で見つかった欠陥のみ個別 fix PR にする。

### 5.2 認証は検証まで。機能追加しない

Basic + fail-closed + 全 endpoint 適用済み (決定 1.27 系)。Phase 5 では
「`/api/health` 以外の全 REST が 401 を返す ( credentials 無 )」ことを 1 test で固定し、
認証・ユーザー管理・ローテートの運用手順を §5.5 の運用手順書に書く。

### 5.3 バックアップは one-shot コマンド + 手順書

`scripts/backup.sh` (host から `docker compose` 経由) を新設し、(1) SQLite を
`VACUUM INTO` で 1 ファイルに、(2) ルール Markdown と設定を含め、(3)
`バックアップ先/YYYYmmdd-HHMMSS/` に `data.tar.gz` と `SHA256SUMS` を書く。
復元は同 dir の `RESTORE.md` 手順 (停止 → volume へのリストア → 起動 →
verify-integrity)。cron 等のスケジューリングは手順書に例を書くが実装しない。
中身の実装 (sqlite3 is Python 標準ライブラリで十分) は backend 側
`app/cli/backup.py` とし、shell は薄いラッパにする。

### 5.4 整合性検証は CLI コマンド

`app/cli/integrity.py` を新設し、`docker compose exec api python -m app.cli.integrity`
で走るようにする。検査項目: `PRAGMA integrity_check`、`PRAGMA foreign_key_check`、
`user_version` が既知 migration 完走値、`rules` と `rule_versions` の対応
(各 rule に version 行が存在)、`messages` の孤児行なし。失敗時は exit 1 と
検査結果の JSON 出力。正常時ログは 1 行サマリ。

### 5.5 Docker 運用改善と運用手順書

常駐サービス (runtime・api) に `restart: unless-stopped`、全サービスに
`logging: {driver: json-file, options: {max-size: 10m, max-file: 5}}` を追加する。
既存 compose claims gate を通すこと。手順書 `docs/operations.md` に
起動・停止・ログ見方・バックアップ/復元・整合性検証・認証ユーザー更新・
Ollama 障害時の挙動と復旧を書く。

### 5.6 テスト拡充は新規コード先行 + 障害試験の補充

backup / integrity の実装は unit test を先に持つ (§14 gate 的な位置づけ)。
加えて §14.4 のうち (1) SQLite ファイル破損時に API が 500 problem+json を返し
保存データが壊れないこと、(2) DB 接続失敗の fallback、を unit で追加する。
破損試験はコピー DB に対して byte を壊して `integrity_check` が failure になる
レベルまでとし、本番 equivalent の完全復旧実証はスナップショット list restore で
Phase 5 証跡 (実機 drill) とする。

## 4. スライス分割 (個別 PR)

| # | プレ | 内容 |
| :--- | :--- | :--- |
| A | – | 認証網羅 gatetest + エラー処理監査で発見したギャップ修正 (5.1・5.2) |
| B | A | `app/cli/integrity.py` + `make verify-integrity` + tests (5.4) |
| C | B | `app/cli/backup.py` + `scripts/backup.sh` + `make backup` + tests (5.3) |
| D | C | compose restart/logging + claims gate 通過 + docs/operations.md (5.5) |
| E | A–D | 障害試験 (DB 破損・接続失敗) + 実機 drill と運用証跡 `docs/evidence/phase5-operations-proof.md` |

B/C は対地依存が薄ければ並行可。各スライスで pinned image の lint・unit test を通す。

## 5. Phase 完了条件

1. compose スタック (profile: ui) が healthy で起動し、`restart: unless-stopped` が
   効くこと。コンテナ kill で自動復帰し、会話データが消えないこと。
2. 実データで `make backup` → 退避 → 復元 drill → `make verify-integrity` green、
   かつ復元后会話が閲覧・継続できること (証跡)。
3. `make verify-integrity` が正常 DB で green、改ざん DB (foreign key 破壊コピー) で
   failure になること (証跡 logs)。
4. 全 endpoint の 401 (credentials 無) test が green。未捕捉例外 fallback が
   WARNING ログを出し problem+json 500 を返す test が green。
5. `make lint test` (pinned image) green。`make gate-compose-claims` green。
6. docs/operations.md が手順 (起動/停止/障害/バックアップ/復元/認証更新) を満たす。
7. §1 で挙げた対象外項目を増やさない (逸脱したら契約改訂 commit を先に置く)。
