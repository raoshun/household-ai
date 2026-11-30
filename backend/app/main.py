"""Phase 1 HTTP API の 起動 組立 (契約 §2.7・決定 1.32)。

`uvicorn app.main:app` (README §13.4 L1122) で 起動 する app を 組み立てる。
組立 内容 は 次 に 限定 する:

- mount する 業務 endpoint は 契約 §2.7.1 の rules 7 + 承認 2 (Phase 3 決定 3.2 で
  /api/rules/{rule_id}/approve|reject に 移設) に、Phase 0 UI 契約 §4 の chat/session
  10 endpoint と Phase 3 決定 3.2 の HITL approvals 5 endpoint を 加える。tools router
  と history API は 載せ ない
  (決定 1.28(2)・1.29・1.32)。業務 endpoint に 加え 無 認証 の
  `GET /api/health` (liveness) を 載せる (compose healthcheck 用)。
- CORS は config.py 既存 の `api_cors_origins` を 再利用 する (決定 1.32)。
  Basic 認証 を browser から 送る ため credential を 許可 し、header は
  `Authorization` と `Content-Type` に 絞る。
- startup で (1) 認証 users の fail-closed 検査 (決定 1.27)、(2) SQLite の
  migration 適用 を行う。検査 を startup に 置く のは `import app.main` だけ で
  環境 変数 依存 の exception を 出さ ない ため。users 未設定・空 list は
  AuthConfigError で 起動 に 失敗 する。
- address・port の bind は uvicorn の 指定 に まかせる (README §13.4 の 運用 で は
  `127.0.0.1:8000` だけ へ publish。repo コード で bind を 固定 し ない = 決定 1.32)。
"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app.api.agui import router as agui_router
from app.api.approvals import router as approvals_router
from app.api.auth import build_authenticator, install_unauthenticated_handler
from app.api.chat import router as chat_router
from app.api.history import history_router, monitor_router
from app.api.rules import register_rule_problem_rules
from app.api.rules import router as rules_router
from app.config import Settings, load_settings
from app.db.database import init_database
from app.services.audit_logs import build_persistent_audit_trail
from app.services.chat import ChatService
from app.services.conversation_store import ConversationStore
from app.services.exceptions import ProblemEmitter

logger = logging.getLogger("household-ai.main")


def create_app(settings: Settings | None = None) -> FastAPI:
    """Phase 1 endpoint を 載せ た FastAPI instance を 組み立てる。

    `settings` を 渡さ ない と 環境 変数・`.env` から 読む (uvicorn 起動 経路)。
    dependency の 値 は `app.state.rules_db_path`・`app.state.rules_root`・
    `app.state.authenticator` に 置き、rules API の per-request wiring が 読む。
    authenticator だ け startup で 埋める (fail-closed 検査 を起動 時 に 残す ため)。
    """

    cfg = load_settings() if settings is None else settings

    # lifespan は async generator 関数 を 渡す (decorator を 付け る と 二重 wrap)。
    async def lifespan(startup_app: FastAPI) -> AsyncIterator[None]:
        startup_app.state.authenticator = build_authenticator(cfg)
        init_database(cfg.database_path).close()
        cfg.rules_dir.mkdir(parents=True, exist_ok=True)
        # chat service は startup で provider runtime も 起動 する が、ollama 等 が
        # 居 ない 環境 でも liveness / rules endpoint を 死なせ ない ため 失敗 は
        # warning に 留める (chat endpoint は 後 の request で 明示 的 に 失敗 する)。
        # 監査台帳 は DB sink 付き で 組み、audit_logs の 直近 を 再読込 し 直す
        # (Phase 4 契約 決定 4.2。DB 初期化 直後 な ので migration 適用 済み)。
        audit = build_persistent_audit_trail(cfg.database_path)
        # 会話の永続化 (Phase 4 契約 決定 4.3): ChatService のメモリ台帳を
        # conversations/messages へ鏡像し、起動時に完了済み会話を復元する。
        chat = ChatService(
            settings=cfg,
            audit=audit,
            conversation_store=ConversationStore(cfg.database_path),
        )
        try:
            restored_threads = chat.rehydrate()
            if restored_threads:
                logger.info("会話 %d 件を復元しました", restored_threads)
        except Exception:  # 復元失敗でも app は生かす (履歴のみ downgrade)
            logger.warning("会話の復元に失敗しました", exc_info=True)
        try:
            await chat.start()
        except Exception:  # 起動失敗でも app は生かす (chat 機能のみ downgrade)
            logger.warning("chat service 起動 に 失敗 し まし た", exc_info=True)
        startup_app.state.chat_service = chat
        # rules endpoint など chat 以外 の 記録点 から も 同一 監査台帳 を 使 わ せる。
        startup_app.state.audit = audit
        yield None
        await chat.stop()

    app = FastAPI(title="household-ai Phase 1 API", lifespan=lifespan)
    app.state.settings = cfg
    app.state.rules_db_path = cfg.database_path
    app.state.rules_root = cfg.rules_dir
    app.add_middleware(
        CORSMiddleware,
        allow_origins=list(cfg.api_cors_origins),
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["Authorization", "Content-Type"],
    )
    emitter: ProblemEmitter = ProblemEmitter.default()
    register_rule_problem_rules(emitter)
    emitter.install(app)
    install_unauthenticated_handler(app)
    app.include_router(rules_router)
    app.include_router(approvals_router)
    app.include_router(chat_router)
    app.include_router(agui_router)
    app.include_router(history_router)
    app.include_router(monitor_router)

    # liveness だけ。compose の api healthcheck が 無 認証 で 叩ける 必要 が ある
    # (docker-compose.yml L147-L152、Phase 0 UI 契約 §「GET /api/health」)。
    # Basic 認証 の 下 に 置く と 起動 確認 自体 が credential を 要求 し 起動 不能 に
    # なる ため 無 認証。返す の は 生 きている 事 だけ (DB・users は 見 ない) で
    # Readiness 判定 に は 使わ ない。
    @app.get("/api/health", include_in_schema=False)
    def health() -> JSONResponse:
        return JSONResponse(
            status_code=200,
            content={"status": "ok", "service": "household-ai-api"},
        )

    return app


app = create_app()
