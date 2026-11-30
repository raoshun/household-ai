# 運用手順書 (Phase 5 / 契約 決定 5.5)

家庭内サーバーで常時運用するための手順集。対象は `docker-compose.yml` の
`runtime` (常駐 Copilot ランタイム) と `api` (UI ブリッジ HTTP API、profile: ui)。
コマンドはすべてリポジトリ直下 (compose project dir) で実行する。

| サービス | profile | restart | 役割 |
| :--- | :--- | :--- | :--- |
| `runtime` | (既定) | `unless-stopped` | Copilot SDK ランタイム |
| `api` | `ui` | `unless-stopped` | HTTP API (`127.0.0.1:8000` のみ公開) |
| `gate` / `proof` / `auth-gate` / `ui-bridge` | `checks` | なし (バッチ) | 検証用。通常は起動しない |

データはすべて named volume `household-data` (実際の名前は
`<compose project>_household-data`。`docker volume ls` で確認) にある。
container を消しても volume は消えない。

## 起動・停止

```sh
make up        # runtime を起動 (-d)
make ui-up     # api を起動 (http://127.0.0.1:8000、health: GET /api/health)
make ui-down   # ブラウザ stack を停止 (volume は保持される)
make down      # 常駐 container を停止
```

- `api` と `runtime` は `restart: unless-stopped` なので、container が kill
  されても docker daemon が自動復帰させる。確認:

  ```sh
  docker kill "$(docker compose --profile ui ps -q api)"
  sleep 15 && docker compose --profile ui ps api   # Up (healthy) へ戻る
  ```

  (ポート override を使う運用では `docker compose -f docker-compose.yml
  -f .local/ui-port-override.yml` で実行すること)

- 初回起動時 (image が無い場合) は先に `make build` する。
- `api` は `API_USERS_JSON` 未設定だと fail-closed で起動しない (§認証ユーザーの更新)。

## ログの見方

```sh
make logs                            # runtime の logs を follow
docker compose logs -f api           # api の logs を follow
docker compose logs --tail 200 --since 1h api   # 直近 1 時間だけ
```

全サービスに `logging: json-file / max-size 10m / max-file 5` を設定済みで、
ログは 10MB x 5 ファイルに rotation されディスクを圧迫しない。

障害調査で見る場所:

- API 側の未捕捉例外は WARNING レベルの traceback と problem+json 500 レスポンスで表面化する。
- provider (Ollama) 起因の失敗は `agent_error.*` code の problem JSON として出る。

## バックアップ

```sh
make backup                          # ./backups に作成
make backup BACKUP_DEST=/mnt/nas/backups   # 別の保存先を指定
```

実装は `app.cli.backup`。実行ごとに `YYYYmmdd-HHMMSS/` (UTC) ディレクトリを作り、
以下を書く。

- `data.tar.gz` … `household.db` (`VACUUM INTO` の整合した 1 ファイルコピー) +
  `rules/` + `conversations/` + その他の設定ファイル。`copilot-runtime/`
  (runtime cache) は含めない
- `SHA256SUMS` … `sha256sum -c SHA256SUMS` で検証できる
- `RESTORE.md` … そのスナップショット専用の復元手順

成功時は 1 行 (`backup ok: <dir> (<members>)`)、失敗時は JSON を出して exit 1。
cron 監視には exit code を使う。

cron での定期実行 (契約決定 5.3 より。実装せず手順のみ。スケジュールは host 側に持たせる):

```cron
# 毎日 03:00 に /mnt/nas/backups へスナップショット
0 3 * * * cd /path/to/household-ai && make backup BACKUP_DEST=/mnt/nas/backups >> /var/log/household-ai-backup.log 2>&1
```

## 復元

基本はスナップショットに同梱の `RESTORE.md` と同じ手順。volume 名は
`docker volume ls | grep household-data` で確認した実名 (`<project>_household-data`) を使う。

```sh
make ui-down && make down                                       # 1. スタック停止
cd /path/to/backups/YYYYmmdd-HHMMSS && sha256sum -c SHA256SUMS  # 2. 検証 (不一致なら復元しない)
docker run --rm -v <project>_household-data:/d -v "$PWD":/b:ro alpine \
  sh -c 'rm -rf /d/rules /d/conversations /d/settings.json; tar -C /d -xf /b/data.tar.gz'
cd /path/to/household-ai && make up && make ui-up               # 3. 起動
make verify-integrity                                           # 4. ok を確認
```

`SHA256SUMS` が一致しないアーカイブでは復元しないこと。

## 整合性検証

```sh
make verify-integrity
```

`api` サービスの volume を pinned image 内の `app.cli.integrity` で読む
(稼働中スタックを止める必要はない)。検査項目:

1. `PRAGMA integrity_check` (SQLite 論理破損)
2. `PRAGMA foreign_key_check` (FK 整合)
3. `user_version` が既知 migration 完走値
4. `rules` と `rule_versions` の対応 (各 rule に version 行がある)
5. `messages` の孤児行 (存在しない conversation を参照していない)

正常時は `integrity ok: <db> (<検査名>)` の 1 行、失敗時は検査結果 JSON を
出力して exit 1。

## 認証ユーザーの更新

API は HTTP Basic + fail-closed。ユーザーは host の `.env` (gitignore 済み) の
`API_USERS_JSON` で管理する:

```sh
# password_sha256 は SHA-256 の 16 進小文字。平文 password は git に置かない
printf '%s' 'new-password' | sha256sum
# .env の API_USERS_JSON を更新した後:
make ui-down && make ui-up
curl -fsS -u '<id>:<password>' http://127.0.0.1:8000/api/conversations >/dev/null && echo auth-ok
```

- 形式は JSON 配列 `[{"id": "...", "password_sha256": "...", "role": "..."}]`。
- 家族メンバーの追加は配列に entry を足す。
- 漏洩時は新しいパスワードへ変えて上記を再適用するだけ。hash のみのため
  `.env` が漏れても平文は露出しない。
- 未設定・空配列だと `api` は起動しない (fail-closed が壊れていない証拠)。

## Ollama 障害時の挙動と復旧

- Ollama の停止・モデル読み込み失敗は **会話実行時のみ** 表面化する。
  HTTP API 自体 (health / 会話一覧 / 履歴閲覧) は動き続け、保存データには影響しない。
- 実行中のターンは `agent_error.*` (502/503) の problem JSON、または AG-UI の
  `RUN_ERROR` frame で terminal になり、frontend はエラーを画面に表示する。
  turn は terminal 状態のまま残り、監査できる。
- 復旧: Ollama 側を起動 (`ollama serve` / `docker start ollama` /
  `ollama pull <model>`) し直せば、api container の再起動なしで次のターンから復帰する。
  api の healthcheck は Ollama を見ないため、Ollama 障害で api が restart ループすることはない。
- 確認: `curl -sS "${OLLAMA_BASE_URL:-http://127.0.0.1:11434/v1}/models" --noproxy '*'`
  が model 一覧を返すこと。

## データベースが壊れたとき

1. まず `make ui-down && make down` で書き込みを止める (二次被害の拡大を防ぐ)。
2. `make verify-integrity` (起動してからでもよい) でどの検査が落ちるか確認する。
3. 直近スナップショットへ復元する (上の「復元」)。
4. DB ファイル単体の破損は稀で、多くは journal / disk 障害。host disk の健康
   (`smartctl`) も確認する。
