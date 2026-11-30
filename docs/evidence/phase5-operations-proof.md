# Phase 5 実機 drill 証跡 (契約 5.6 / 完了条件 1・2)

実施日: 2026-11-30 (UTC)。対象 stack: compose project `next-implementation-review-start`
(image `household-ai-runtime-test:0.1.0`、ポート override で `127.0.0.1:18000`)。
volume 実名 `next-implementation-review-start_household-data`。手順は `docs/operations.md` に従う。

## drill 1: プロセス kill -> container 自動復帰 (完了条件 1)

`restart: unless-stopped` (スライス D) により、api の 主プロセス (uvicorn) を kill しても
docker daemon が 自動復帰させる ことを 確認した。

```console
$ kill -9 95676   # api 主プロセス (uvicorn) の host PID へ SIGKILL
$ sleep 35        # RestartPolicy=unless-stopped で daemon が 自動再起動。
                  # healthcheck は interval 15s / start_period 10s
前: startedAt=2026-11-30T21:34:24.955905243Z restartCount=0
後: startedAt=2026-11-30T21:45:07.885865839Z restartCount=1 health=healthy
$ curl -fsS http://127.0.0.1:18000/api/health
{"status":"ok","service":"household-ai-api"}
```

結果: `restartCount 0 -> 1` で 35 秒 以内に `Up (healthy)` へ 復帰。`/api/health` は 200。

注: container 内 からの `kill -9 1` は kernel が PID namespace の init への 外部送信を
保護する ため 届かず、host PID namespace から SIGKILL した (`docker kill` と 同じ
「daemon が 異常終了を 検知」する 経路 で、契約 の 「プロセス kill」要件と 等価)。

## drill 2: バックアップ -> データ消滅 -> 復元 -> 整合性 ok -> 会話閲覧 (完了条件 2)

### 手順 1: 事前データ量の記録

```console
$ GET /api/chat/sessions (Basic auth) -> http=200
sessions: conv-4f86eae2065f (turn_count=6), conv-5a942b1d7921 (turn_count=2)
$ SELECT count(*) FROM ... (household.db を container 内 から 直接 集計)
conversations=2, messages=16, rules=3, rule_versions=5, audit_logs=6,
approvals=3, judgment_logs=1
```

### 手順 2: スタック停止 -> バックアップ作成

```console
$ docker compose -f docker-compose.yml -f .local/ui-port-override.yml --profile ui down
$ make backup BACKUP_DEST=/tmp/phase5-drill/20261130-213414
backup ok: /backup/20261130-214849 (conversations, household.db, rules)
$ (cd /tmp/phase5-drill/20261130-213414/20261130-214849 && sha256sum -c SHA256SUMS)
data.tar.gz: OK
```

### 手順 3: volume データを 退避 して 削除 (消滅ケースの 再現)

実データを 失くさない よう に まず 退避 し、その 上で volume から 削除した
(スナップショット 復元が 実際の 復元手順そのもの である ことを 検証 するため)。

```console
$ docker run --rm -v next-implementation-review-start_household-data:/d \
    -v /tmp/phase5-drill/20261130-213414:/o alpine:3.20 \
    sh -c 'tar -C /d -czf /o/evacuated-data.tar.gz household.db rules conversations
           rm -rf /d/household.db /d/rules /d/conversations && ls /d'
copilot-runtime
```

### 手順 4: スナップショットから 復元 -> 起動

```console
$ (cd /tmp/phase5-drill/20261130-213414/20261130-214849 && sha256sum -c SHA256SUMS)
data.tar.gz: OK
$ docker run --rm -v next-implementation-review-start_household-data:/d \
    -v /tmp/phase5-drill/20261130-213414/20261130-214849:/b:ro alpine:3.20 \
    sh -c 'tar -C /d -xf /b/data.tar.gz && ls -la /d'
total 124
drwxr-xr-x    4 10001    10001         4096 Nov 30 21:49 .
drwxr-xr-x    1 root     root          4096 Nov 30 21:49 ..
drwxr-xr-x    4 10001    10001         4096 Nov 29 18:13 copilot-runtime
-rw-r--r--    1 1000     1000        110592 Nov 30 21:48 household.db
drwxr-xr-x    4 root     root          4096 Nov 30 21:49 rules
$ make up
$ docker compose -f docker-compose.yml -f .local/ui-port-override.yml --profile ui up -d api
$ sleep 25 && docker compose --profile ui ps api
NAME                                     SERVICE   STATUS
next-implementation-review-start-api-1   api       Up 25 seconds (healthy)
```

### 手順 5: 整合性検証 -> 会話閲覧確認

```console
$ make verify-integrity
integrity ok: /app/data/household.db (integrity_check, foreign_key_check, user_version, rule_current_version, messages_orphans)
$ GET /api/chat/sessions (Basic auth) -> http=200   # JSON を 事前取得分と diff
sessions: 事前と 完全一致 (キー順 ソート 後 差分なし)
$ SELECT count(*) FROM ... (household.db を 直接 集計)
{'conversations': 2, 'messages': 16, 'rules': 3, 'rule_versions': 5, 'audit_logs': 6,
 'approvals': 3, 'judgment_logs': 1}
$ GET /api/rules -> http=200
$ GET /api/audit -> http=200
```

結果: `integrity ok` (5 検査 全 green)。会話 2 件 / メッセージ 16 件 が 事前と
完全一致 で 閲覧可能 (会話履歴・ルール・監査ログ の 閲覧 API が 全 200)。

## 補足

- `data.tar.gz` は ファイル のみ を 含む (設計通り)。空の `conversations/`
  ディレクトリは tar に 入らない が、会話 データ は `household.db` の
  `conversations` / `messages` テーブル に 保存される 設計 なため 復元影響は なし。
- drill で 退避した 元 volume データ は 復元内容 と 同等 と 確認済み (行数 完全一致)。
  drill スナップショット は `/tmp/phase5-drill/` に 残置 (host ローカル、git 外)。
