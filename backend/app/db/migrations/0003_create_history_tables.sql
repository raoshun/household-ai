-- Phase 4 履歴・監査マイグレーション 0003: audit_logs / conversations / messages
-- 根拠: docs/plan/2026-11-30-phase4-history-audit-contract.md 決定 4.1
--   README §11.7 audit_logs (L1093-1099)・§11.1 conversations (L1018-1025)・
--   §11.2 messages (L1027-1034) の列名をそのまま採用する。
--   README §11 の列には型表記が一切無いので timestamp 列以外の型は実装判断
--   (0001 と同じ方針。timestamp 列の TEXT + CHECK は 契約 §1 決定 1.20)。
--   timestamp CHECK は 0001 冒頭コメントの 3 節 pattern (GLOB 形状 / date() 範囲 /
--   julianday(substr(col,1,19)) 暦検証) を踏襲する。DB は clock を読まない。
--   JSON 列は json_valid だけで書式 CHECK を付けない (決定 4.1)。
--   messages.conversation_id のみ FK を張る (README §11.2 の関係が明確。削除は
--   会話が正なので ON DELETE CASCADE。0001 と違い接続側 PRAGMA foreign_keys=ON が
--   app/db/database.py connect() で有効化済みであることに依存する)。
--   audit_logs.id は README が列名のみ規定なので judgment_logs と同じ連番 rowid 別名。
--   conversations.copilot_session_id / provider / model は実行時未設定で書かれるため
--   NULL 可能。title は作成時に必ず持つので NOT NULL (実装判断)。

CREATE TABLE audit_logs (
    id INTEGER PRIMARY KEY,  -- README §11.7 L1094 の id のみで型表記無し。judgment_logs と同じ連番 rowid 別名 (実装判断)
    actor TEXT NOT NULL,  -- README §11.7 L1095。値域 (family/policy/system/agent) は service 層 AuditTrail が保証し SQL 制約は付けない
    action TEXT NOT NULL,  -- README §11.7 L1096
    resource_type TEXT NOT NULL,  -- README §11.7 L1097。監査 kind (§9.6 の 7 値) を入れる (決定 4.2)
    resource_id TEXT NOT NULL,  -- README §11.7 L1098。AuditTrail の target を入れる (決定 4.2)。session 系は thread id
    details_json TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(details_json)),  -- README §11.7 L1099。書式規定なし (決定 4.1)
    created_at TEXT NOT NULL CHECK (
        created_at GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9].[0-9][0-9][0-9][0-9][0-9][0-9]+00:00'
        AND date(created_at) IS NOT NULL
        AND date(created_at) = date(julianday(substr(created_at, 1, 19)))
    )
);

CREATE TABLE conversations (
    id TEXT PRIMARY KEY,  -- thread id。呼び出し側 (ConversationLog) 採番の uuid 文字列
    title TEXT NOT NULL,  -- README §11.1 L1020。リネームは UPDATE で反映 (決定 4.3)
    copilot_session_id TEXT,  -- README §11.1 L1021。実行時に未設定の運用があるため NULL 可能 (実装判断)
    provider TEXT,  -- README §11.1 L1022。同上
    model TEXT,  -- README §11.1 L1023。同上
    created_at TEXT NOT NULL CHECK (
        created_at GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9].[0-9][0-9][0-9][0-9][0-9][0-9]+00:00'
        AND date(created_at) IS NOT NULL
        AND date(created_at) = date(julianday(substr(created_at, 1, 19)))
    ),
    updated_at TEXT NOT NULL CHECK (
        updated_at GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9].[0-9][0-9][0-9][0-9][0-9][0-9]+00:00'
        AND date(updated_at) IS NOT NULL
        AND date(updated_at) = date(julianday(substr(updated_at, 1, 19)))
    )
);

CREATE TABLE messages (
    id TEXT PRIMARY KEY,  -- message id。呼び出し側採番の文字列。1 turn で user/assistant 各 1 行 (決定 4.3)
    conversation_id TEXT NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,  -- README §11.2 L1029
    role TEXT NOT NULL,  -- README §11.2 L1030。user / assistant。値域 CHECK は service 層保証のため付けない (実装判断)
    content TEXT NOT NULL,  -- README §11.2 L1031。delta ではなく確定テキストのみ (決定 4.3)
    created_at TEXT NOT NULL CHECK (
        created_at GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9].[0-9][0-9][0-9][0-9][0-9][0-9]+00:00'
        AND date(created_at) IS NOT NULL
        AND date(created_at) = date(julianday(substr(created_at, 1, 19)))
    ),
    metadata_json TEXT CHECK (
        metadata_json IS NULL OR json_valid(metadata_json)
    )  -- README §11.2 L1033。turn id 等の補助情報。規定書式なし (決定 4.1)
);

-- messages の会話順取得 (履歴描画) 用の index。README・契約に index 規定はないが
-- conversation_id 等値検索が唯一の読み筋のため実装判断で追加する。
CREATE INDEX messages_conversation_id ON messages (conversation_id, id);
