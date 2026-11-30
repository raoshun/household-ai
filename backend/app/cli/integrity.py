"""DB データ整合性検査 CLI (Phase 5 契約 決定 5.4)。

運用中の SQLite が 「壊れていない」こと を バックアップ 復旧 後や
常時 運用 中に 確認 するための 検査。 検査 項目:

1. ``integrity_check``: SQLite 標準 の ページ/構造 検査。
2. ``foreign_key_check``: ``PRAGMA foreign_keys = ON`` で 守られない
   経路 (foreign_keys off の 直接 書き込み など) で 生じる 孤立 行。
3. ``user_version``: 適用 済み migration が コード 側 の 最新 migration
   番号 と 一致 していること (過不足 = 異常)。
4. ``rule_current_version``: 全 rules.current_version が 指す 版が
   rule_versions に 実在 する こと (rules ↔ rule_versions の 対応)。
5. ``messages_orphans``: 全 messages.conversation_id が conversations.id を
   指す こと (契約 決定 5.4 が 個別 に 要求 する 孤立 行 検査)。

``mode=ro`` で 開く ため 検査 自体 は DB を 変更 しない。
正常 では 1 行 サマリ を 出力 し、 1 つ でも 失敗 が あれば 検査 結果 JSON を
stdout へ 出して exit 1。
"""

from __future__ import annotations

import argparse
import json
import re
import sqlite3
import sys
from pathlib import Path
from typing import Any

from app.config import load_settings
from app.db.database import MIGRATIONS_DIR

# 詳細 レポート に 載せる  violation の 上限 (大規模 破損 で 出力が 膨らまないよう)。
MAX_VIOLATION_SAMPLES = 20


def expected_migration_version() -> int:
    """コード 側 migrations/ の 最新 4 桁 連番。 1 件 も 無い 想定 は 異常 と する。"""
    numbers = [
        int(match.group(1))
        for path in MIGRATIONS_DIR.glob("*.sql")
        if (match := re.match(r"^(\d{4})_[a-z0-9_]+\.sql$", path.name))
    ]
    if not numbers:
        raise RuntimeError(
            f"migration ファイル が 1 件 も ありません: {MIGRATIONS_DIR}"
        )
    return max(numbers)


def _connect_read_only(db_path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def _check_integrity(conn: sqlite3.Connection) -> tuple[bool, Any]:
    rows = [row[0] for row in conn.execute("PRAGMA integrity_check")]
    ok = rows == ["ok"]
    return ok, None if ok else {"integrity_check": rows[:MAX_VIOLATION_SAMPLES]}


def _check_foreign_keys(conn: sqlite3.Connection) -> tuple[bool, Any]:
    violations = [dict(row) for row in conn.execute("PRAGMA foreign_key_check")]
    ok = not violations
    return ok, None if ok else {
        "count": len(violations),
        "samples": violations[:MAX_VIOLATION_SAMPLES],
    }


def _check_user_version(conn: sqlite3.Connection) -> tuple[bool, Any]:
    actual = int(conn.execute("PRAGMA user_version").fetchone()[0])
    expected = expected_migration_version()
    ok = actual == expected
    return ok, None if ok else {"actual": actual, "expected": expected}


def _check_rule_current_version(conn: sqlite3.Connection) -> tuple[bool, Any]:
    missing = [
        dict(row)
        for row in conn.execute(
            """
            SELECT r.id AS rule_id, r.current_version AS version
            FROM rules AS r
            WHERE NOT EXISTS (
                SELECT 1 FROM rule_versions AS v
                WHERE v.rule_id = r.id AND v.version = r.current_version
            )
            ORDER BY r.id
            """
        )
    ]
    ok = not missing
    return ok, None if ok else {
        "count": len(missing),
        "samples": missing[:MAX_VIOLATION_SAMPLES],
    }


def _check_messages_orphans(conn: sqlite3.Connection) -> tuple[bool, Any]:
    orphans = [
        dict(row)
        for row in conn.execute(
            """
            SELECT m.id AS message_id, m.conversation_id
            FROM messages AS m
            WHERE NOT EXISTS (
                SELECT 1 FROM conversations AS c WHERE c.id = m.conversation_id
            )
            ORDER BY m.id
            """
        )
    ]
    ok = not orphans
    return ok, None if ok else {
        "count": len(orphans),
        "samples": orphans[:MAX_VIOLATION_SAMPLES],
    }


def run_integrity_checks(db_path: Path) -> dict[str, Any]:
    """全 検査 を 実行 し JSON 化 できる レポート を 返す。

    DB が 存在 しない / 開けない 場合 も exception を 投げず
    検査 失敗 と し て レポート に 入れる (運用 スクリプト から 扱いやすく)。
    """
    checks: list[dict[str, Any]] = []
    conn: sqlite3.Connection | None = None
    try:
        conn = _connect_read_only(db_path)
    except sqlite3.Error as exc:
        checks.append(
            {
                "name": "database_open",
                "ok": False,
                "error": f"{type(exc).__name__}: {exc}",
            }
        )

    if conn is not None:
        for name, check in (
            ("integrity_check", _check_integrity),
            ("foreign_key_check", _check_foreign_keys),
            ("user_version", _check_user_version),
            ("rule_current_version", _check_rule_current_version),
            ("messages_orphans", _check_messages_orphans),
        ):
            try:
                ok, details = check(conn)
            except sqlite3.Error as exc:
                checks.append(
                    {"name": name, "ok": False, "error": f"{type(exc).__name__}: {exc}"}
                )
            else:
                checks.append({"name": name, "ok": ok, "details": details})
        conn.close()

    return {"ok": all(item["ok"] for item in checks), "checks": checks}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m app.cli.integrity",
        description=" household-ai の SQLite 整合性 を 検査 する (読み取り 専用)",
    )
    parser.add_argument(
        "--db",
        type=Path,
        default=None,
        help="検査対象 DB パス (既定: load_settings() の database_path)",
    )
    args = parser.parse_args(argv)
    db_path = args.db if args.db is not None else load_settings().database_path
    report = run_integrity_checks(db_path)
    if report["ok"]:
        names = ", ".join(item["name"] for item in report["checks"])
        print(f"integrity ok: {db_path} ({names})")
        return 0
    json.dump(report, sys.stdout, ensure_ascii=False, indent=2)
    print()
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
