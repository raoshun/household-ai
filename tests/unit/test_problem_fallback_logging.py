"""500 fallback の traceback ロギング検証 (Phase 5 契約 決定 5.1)。

未想定例外は problem+json で 500 を返しつつ、 サーバー側 ERROR ログへ
traceback が 残ること。 リクエスト 本文は ログへ 出さないこと。
"""

from __future__ import annotations

import logging

from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

from app.services.exceptions import install_problem_handlers

LOGGER_NAME = "household-ai.services.exceptions"


def _client() -> TestClient:
    app = FastAPI()
    install_problem_handlers(app)

    @app.post("/api/boom")
    async def boom(request: Request) -> None:
        payload = await request.json()
        raise RuntimeError(f"boom with {payload.get('secret', '')}")

    return TestClient(app, raise_server_exceptions=False)


def test_unhandled_exception_logs_error_with_traceback(caplog) -> None:
    with caplog.at_level(logging.ERROR, logger=LOGGER_NAME):
        response = _client().post("/api/boom", json={"secret": "sensitive-value"})

    assert response.status_code == 500
    body = response.json()
    assert body["code"] == "unknown_error.internal_error"

    records = [
        record
        for record in caplog.records
        if record.name == LOGGER_NAME and record.levelno == logging.ERROR
    ]
    assert len(records) == 1
    record = records[0]
    assert "POST /api/boom" in record.getMessage()
    # リクエスト 本文 は ログへ 流し込まない (traceback の 例外 文字列 だけ)
    assert "sensitive-value" not in record.getMessage()
    assert record.exc_info is not None
    assert record.exc_info[0] is RuntimeError
