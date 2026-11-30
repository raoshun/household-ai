"""全 endpoint の認証網羅 gate (Phase 5 契約 決定 5.2)。

`GET /api/health` を除く全 route が router レベルの dependency で
`require_api_user` を通っていることを、 dependency tree の走査で機械検証する。
新規 endpoint を認証なしで載せたら fail する位置に置く
(README §12.1 fail-closed の回帰防止)。
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path

from fastapi import FastAPI
from fastapi.dependencies.models import Dependant
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

from app.api.auth import sha256_hex
from app.api.rules import require_api_user
from app.config import DEFAULT_API_CORS_ORIGINS, Settings
from app.main import create_app

USER_ID = "coverage"
PASSWORD = "coverage-password"

# 認証不要を許容する 公開 endpoint の 例外台帳 (健康 確認 のみ)。
PUBLIC_PATHS = frozenset({"/api/health"})


def _settings(tmp_path: Path) -> Settings:
    users = json.dumps(
        [{"id": USER_ID, "password_sha256": sha256_hex(PASSWORD), "role": "member"}]
    )
    return Settings(
        data_dir=tmp_path,
        api_users_json=users,
        api_cors_origins=list(DEFAULT_API_CORS_ORIGINS),
    )


def _app(tmp_path: Path) -> FastAPI:
    return create_app(_settings(tmp_path))


def _api_routes(app: FastAPI) -> Iterator[APIRoute]:
    for route in app.routes:
        if isinstance(route, APIRoute):
            yield route


def _uses_require_api_user(dependant: Dependant) -> bool:
    if dependant.call is require_api_user:
        return True
    return any(_uses_require_api_user(sub) for sub in dependant.dependencies)


def test_every_non_public_route_requires_api_user(tmp_path: Path) -> None:
    app = _app(tmp_path)
    unprotected = [
        f"{route.path} [{','.join(sorted(route.methods))}]"
        for route in _api_routes(app)
        if route.path not in PUBLIC_PATHS
        and not _uses_require_api_user(route.dependant)
    ]
    assert unprotected == []


def test_public_exception_ledger_is_health_only(tmp_path: Path) -> None:
    """例外台帳 の どれかが 実 route で 消えたら 台帳 側 でも 気づかせる。"""
    app = _app(tmp_path)
    paths = {route.path for route in _api_routes(app)}
    assert paths >= PUBLIC_PATHS


def test_health_answers_without_credentials(tmp_path: Path) -> None:
    app = _app(tmp_path)
    with TestClient(app) as client:
        res = client.get("/api/health")
    assert res.status_code == 200
