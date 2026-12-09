"""
Configuração do servidor FastAPI.
"""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.responses import JSONResponse
from sqlalchemy import text

from app.routes.webhook import router as webhook_router
from app.services import memory_service, whatsapp_service
from app.database.connection import init_db, close_db, get_db
from app.utils.helpers import purge_old_cache_files

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Gerencia startup e shutdown da aplicação."""
    logger.info("🚀 English Teacher Bot iniciando...")

    await init_db()
    logger.info("🗄️  Banco de dados conectado")

    removed = purge_old_cache_files(max_age_seconds=86400)
    if removed:
        logger.info("🧹 audio_cache: %d arquivo(s) com mais de 1 dia apagado(s)", removed)

    memory_service.start_sweeper()
    logger.info("🧠 Varredura de conversas expiradas ligada (memória de longo prazo)")

    logger.info("📡 Webhook pronto em /webhook/whatsapp (WhatsApp Cloud API)")
    yield
    logger.info("🛑 Encerrando bot...")
    await memory_service.stop_sweeper()
    await whatsapp_service.close()
    await close_db()
    logger.info("✅ Bot encerrado com sucesso.")


def create_app() -> FastAPI:
    """Factory do FastAPI — facilita testes e configuração."""
    app = FastAPI(
        title="English Teacher Bot",
        description="Bot professor de inglês via WhatsApp",
        version="2.1.0",
        lifespan=lifespan,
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
        return {"name": "English Teacher Bot", "version": "2.1.0", "docs": "/docs"}

    return app
