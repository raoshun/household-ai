"""DB・規則・設定のスナップショットを 1 コマンドで作成する CLI (Phase 5 決定 5.3)。

使い方 (通常は ``make backup`` / ``scripts/backup.sh`` 経由)::

    python -m app.cli.backup --dest バックアップ先 [--data-dir /app/data]

仕様:

1. SQLite を ``VACUUM INTO`` で 1 ファイルに書き出す。
2. 規則 Markdown (``rules/``) と設定 (データ直下の残りのファイル・
   ``conversations/``) を含める。ランタイムキャッシュ (``copilot-runtime/``)
   は対象外。
3. ``バックアップ先/YYYYmmdd-HHMMSS/`` に ``data.tar.gz`` と ``SHA256SUMS``、
   復元手順 ``RESTORE.md`` を書く。

正常時は 1 行サマリを出力して終了コード 0、失敗時は JSON を出力して 1。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import sqlite3
import sys
import tarfile
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

# 規則・設定として tar に含めるデータ直下の entries (決定 5.3)。
INCLUDED_ENTRIES = ("rules", "conversations")

RESTORE_MD = """# バックアップ復元手順

このディレクトリは `{stamp}` のスナップショットです。

1. スタックを停止する: `docker compose down`
2. volume へリストアする (volume 名は `docker volume ls` で確認)。
   tar を volume ルートへ展開し、`household.db` を差し替える:
   `docker run --rm -v <volume>:/d -v "$PWD":/b:ro alpine \\`
   `sh -c "tar -C /d -xf /b/data.tar.gz"`
   (SQLite は tar 内の `household.db` が `/d/household.db` へ展開される)
3. スタックを起動する: `docker compose up -d`
4. 整合性を検証する: `make verify-integrity` が `ok: true` であることを確認する

SHA256 が一致しないアーカイブは使わないこと: `sha256sum -c SHA256SUMS`
"""


def _timestamp() -> str:
    """実行ディレクトリ名 (UTC)。秒単位で同一なら FileExistsError となる。"""
    return datetime.now(UTC).strftime("%Y%m%d-%H%M%S")


def _add_to_temp_db(database: Path, staging: Path) -> None:
    """VACUUM INTO で整合性の取れた 1 ファイルコピーを作る。"""
    temp_db = staging / "household.db"
    conn = sqlite3.connect(f"{database.as_uri()}?mode=ro", uri=True)
    try:
        conn.execute(f"VACUUM INTO '{temp_db}'")
    finally:
        conn.close()


def _stage_contents(data_dir: Path, staging: Path) -> list[str]:
    """tar に含めるファイルをステージへ集める。含めた top-level 名を返す。"""
    included: list[str] = []
    for name in INCLUDED_ENTRIES:
        source = data_dir / name
        if source.is_dir():
            shutil.copytree(source, staging / name)
            included.append(name)
        elif source.is_file():
            shutil.copy2(source, staging / name)
            included.append(name)
    # 決定 5.3 の「設定」: 上記以外のデータ直下ファイル (将来の設定ファイル含む)。
    for entry in sorted(data_dir.iterdir()):
        if entry.name in INCLUDED_ENTRIES or entry.name in {
            "copilot-runtime",
            "household.db",
        }:
            continue
        if entry.is_file():
            shutil.copy2(entry, staging / entry.name)
            included.append(entry.name)
    return included


def run_backup(dest: Path, data_dir: Path) -> dict[str, Any]:
    """スナップショットを作成し、成果物パスを含む報告を返す。"""
    database = data_dir / "household.db"
    if not database.is_file():
        raise FileNotFoundError(f"database not found: {database}")

    stamp = _timestamp()
    run_dir = dest / stamp
    run_dir.mkdir(parents=True, exist_ok=False)

    with tempfile.TemporaryDirectory(prefix="household-backup-") as tmpdir:
        staging = Path(tmpdir)
        included = _stage_contents(data_dir, staging)
        _add_to_temp_db(database, staging)
        archive = run_dir / "data.tar.gz"
        with tarfile.open(archive, "w:gz") as tar:
            for member in sorted(staging.rglob("*")):
                if member.is_file():
                    tar.add(member, arcname=str(member.relative_to(staging)))

    digest = hashlib.sha256(archive.read_bytes()).hexdigest()
    (run_dir / "SHA256SUMS").write_text(f"{digest}  data.tar.gz\n", encoding="utf-8")
    (run_dir / "RESTORE.md").write_text(
        RESTORE_MD.format(stamp=stamp), encoding="utf-8"
    )
    return {
        "ok": True,
        "run_dir": str(run_dir),
        "members": sorted(set(included) | {"household.db"}),
        "sha256": digest,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="データのスナップショットを作成する")
    parser.add_argument("--dest", required=True, help="バックアップ先ディレクトリ")
    parser.add_argument(
        "--data-dir",
        default=None,
        help="データディレクトリ (既定: アプリ設定の DATA_DIR)",
    )
    args = parser.parse_args(argv)

    data_dir = Path(args.data_dir) if args.data_dir else None
    if data_dir is None:
        from app.config import load_settings

        data_dir = load_settings().data_dir

    try:
        report = run_backup(Path(args.dest), data_dir)
    except Exception as exc:  # CLI 境界は全例外を JSON で報告する
        json.dump({"ok": False, "error": f"{type(exc).__name__}: {exc}"}, sys.stdout)
        print()
        return 1
    print(f"backup ok: {report['run_dir']} ({', '.join(report['members'])})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
