"""
Configuração do servidor FastAPI.
"""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy import text

from app.routes.webhook import router as webhook_router
from app.services import whatsapp_service
from app.database.connection import init_db, close_db, get_db

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Gerencia startup e shutdown da aplicação."""
    logger.info("🚀 English Teacher Bot iniciando...")

    await init_db()
    logger.info("🗄️  Banco de dados conectado")

    logger.info("📡 Webhook pronto em /webhook/whatsapp (WhatsApp Cloud API)")
    yield
    logger.info("🛑 Encerrando bot...")
    await whatsapp_service.close()
    await close_db()
    logger.info("✅ Bot encerrado com sucesso.")


def create_app() -> FastAPI:
    """Factory do FastAPI — facilita testes e configuração."""
    app = FastAPI(
        title="English Teacher Bot",
        description="Bot professor de inglês via WhatsApp",
        version="2.0.0",
        lifespan=lifespan,
    )

    # CORS (útil se adicionar painel admin no futuro)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    app.include_router(webhook_router)

    @app.get("/health")
    async def health():
        """Faz um SELECT 1 real no banco; responde 503 se o banco não responder."""
        try:
            async with get_db() as db:
                await db.execute(text("SELECT 1"))
        except Exception as e:
            logger.error("Health check: banco indisponível: %s", e)
            return JSONResponse({"status": "degraded", "database": "unavailable"}, status_code=503)
        return {"status": "online", "database": "connected"}

    @app.get("/")
    async def root():
        return {"name": "English Teacher Bot", "version": "2.0.0", "docs": "/docs"}

    return app
