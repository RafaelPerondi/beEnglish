"""
Funções utilitárias do bot.
"""

from __future__ import annotations

import logging
import time
import uuid

from config import AUDIO_CACHE_DIR

logger = logging.getLogger(__name__)


def generate_id() -> str:
    """Gera um ID único curto."""
    return uuid.uuid4().hex[:12]


def is_valid_level(text: str) -> bool:
    """Verifica se o texto é um nível válido (A, B ou C)."""
    return text.strip().upper() in {"A", "B", "C"}


def clean_text(text: str) -> str:
    """Limpa texto removendo espaços extras."""
    return " ".join(text.split()).strip()


def remove_turn_files(turn_id: str) -> None:
    """Apaga do audio_cache todos os arquivos do turno ({turn_id}.ogg, .mp3, .png, _reply.ogg)."""
    for path in AUDIO_CACHE_DIR.glob(f"{turn_id}*"):
        try:
            path.unlink()
        except OSError as e:
            logger.warning("Não consegui apagar %s: %s", path.name, e)


def purge_old_cache_files(max_age_seconds: float = 86400) -> int:
    """Apaga arquivos do audio_cache mais velhos que max_age_seconds (sobras de crash).
    Ignora arquivos ocultos (.gitkeep). Devolve quantos apagou."""
    cutoff = time.time() - max_age_seconds
    removed = 0
    for path in AUDIO_CACHE_DIR.iterdir():
        if path.name.startswith(".") or not path.is_file():
            continue
        try:
            if path.stat().st_mtime < cutoff:
                path.unlink()
                removed += 1
        except OSError as e:
            logger.warning("Não consegui apagar %s: %s", path.name, e)
    return removed


def setup_logging() -> None:
    """Configura o logging da aplicação (saída no stdout → docker compose logs)."""
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s │ %(levelname)-8s │ %(name)-25s │ %(message)s",
        datefmt="%H:%M:%S",
    )

    # Reduz verbosidade de libs externas
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)
    logging.getLogger("uvicorn.access").setLevel(logging.WARNING)
