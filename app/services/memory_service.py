"""
Memória de longo prazo do aluno (tabela student_memory).

Quando uma conversa termina (timeout, /reset ou criação de uma conversa nova), o
gpt-4o-mini recebe as mensagens dela + os fatos atuais e devolve a lista ATUALIZADA,
que substitui a anterior numa transação. Tudo roda em background: a resposta ao
aluno nunca espera a extração. Se algo falhar, os fatos antigos ficam e só logamos.

Conversas que expiram por timeout são encerradas por uma varredura periódica
(start_sweeper/stop_sweeper, ligadas no lifespan do server.py), para que a memória
já esteja pronta quando o aluno voltar.
"""

from __future__ import annotations

import asyncio
import logging
import re
import uuid

from sqlalchemy.exc import StatementError

from app.database.connection import get_db
from app.database.repository import UserRepository
from app.services import openai_service
from config import settings

logger = logging.getLogger(__name__)

FACT_MAX_CHARS = 150
SWEEP_INTERVAL_SECONDS = 300
MESSAGE_MAX_CHARS = 500  # corta mensagens muito longas na transcrição enviada ao GPT

# Rede de segurança além do prompt: descarta fatos com cara de dado pessoal sensível
# (e-mail, sequência longa de dígitos como CPF/telefone/conta, senha).
_SENSITIVE = re.compile(r"\S+@\S+\.\S+|\d[\d.\-/ ]{6,}\d|\bsenhas?\b|\bpassword\b", re.IGNORECASE)

_tasks: set[asyncio.Task] = set()
_sweeper: asyncio.Task | None = None


# ─────────────────────────────────────────────
# Validação da resposta do GPT (nunca é confiável)
# ─────────────────────────────────────────────

def clean_facts(raw: list, max_facts: int) -> list[str]:
    """Só strings, sem espaços extras, ≤150 caracteres, sem duplicados, sem dado sensível óbvio."""
    facts: list[str] = []
    seen: set[str] = set()
    for item in raw:
        if not isinstance(item, str):
            continue
        fact = " ".join(item.split()).lstrip("-• ").strip()
        if not fact or _SENSITIVE.search(fact):
            continue
        if len(fact) > FACT_MAX_CHARS:
            fact = fact[: FACT_MAX_CHARS - 1].rstrip() + "…"
        key = fact.casefold()
        if key in seen:
            continue
        seen.add(key)
        facts.append(fact)
        if len(facts) >= max_facts:
            break
    return facts


def _transcript(messages) -> str:
    lines = []
    for msg in messages:
        who = "Aluno" if msg.role == "user" else "Professor"
        text = " ".join(msg.content.split())
        if len(text) > MESSAGE_MAX_CHARS:
            text = text[:MESSAGE_MAX_CHARS] + "…"
        lines.append(f"{who}: {text}")
    return "\n".join(lines)


# ─────────────────────────────────────────────
# Extração
# ─────────────────────────────────────────────

async def extract_memory(user_id: uuid.UUID, conversation_ids: list[uuid.UUID]) -> None:
    """
    Atualiza os fatos do aluno com base nas conversas dadas (já encerradas).
    Nunca levanta exceção: qualquer falha mantém os fatos antigos e vai para o log.
    Depois de cada extração loga quantos fatos o aluno tem (nunca o conteúdo).
    """
    if await _extract(user_id, conversation_ids):
        await _log_fact_count(user_id)


async def _extract(user_id: uuid.UUID, conversation_ids: list[uuid.UUID]) -> bool:
    """Faz a extração. Devolve False só quando não havia o que extrair (sem chamada à OpenAI)."""
    try:
        # 1) Leitura (sem lock): fatos atuais e mensagens
        async with get_db() as db:
            repo = UserRepository(db)
            before = await repo.get_facts(user_id)
            messages = await repo.get_messages_for_memory(conversation_ids)

        if not any(m.role == "user" for m in messages):
            return False  # só cadastro ou conversa vazia: nada a aprender, sem chamada à OpenAI

        # 2) GPT (fora de transação, para não prender conexão nem lock)
        raw = await openai_service.update_student_facts(
            before, _transcript(messages), settings.memory_max_facts,
        )
        if raw is None:
            logger.warning("Memória de user_id=%s: resposta inválida, fatos mantidos", user_id)
            return True
        facts = clean_facts(raw, settings.memory_max_facts)
        if not facts and before:
            # Esvaziar tudo de uma vez quase sempre é falha do modelo, não fatos desatualizados
            logger.warning("Memória de user_id=%s: GPT devolveu lista vazia, fatos mantidos", user_id)
            return True
        if facts == before:
            logger.info("Memória de user_id=%s: sem fatos novos", user_id)
            return True

        # 3) Escrita numa transação, com a linha do aluno travada. Se a memória mudou
        #    enquanto o GPT pensava (ex.: /esquecer), descarta: não ressuscita o que foi apagado.
        async with get_db() as db:
            repo = UserRepository(db)
            await repo.lock_user(user_id)
            if await repo.get_facts(user_id) != before:
                logger.info("Memória de user_id=%s mudou durante a extração; descartada", user_id)
                return True
            await repo.replace_facts(user_id, facts)
        logger.info("🧠 Memória de user_id=%s atualizada", user_id)
    except Exception as e:
        # Erro de banco traz os parâmetros do SQL (os fatos) na mensagem: loga só o tipo
        detail = type(e).__name__ if isinstance(e, StatementError) else str(e)
        logger.error("Memória de user_id=%s: extração falhou, fatos mantidos: %s", user_id, detail)
    return True


async def _log_fact_count(user_id: uuid.UUID) -> None:
    """Conta no banco (vale para todos os desfechos, inclusive falha e descarte)."""
    try:
        async with get_db() as db:
            total = await UserRepository(db).count_facts(user_id)
        logger.info("Memória de user_id=%s: aluno tem %d fato(s)", user_id, total)
    except Exception as e:
        logger.warning("Memória de user_id=%s: não consegui contar os fatos: %s", user_id, e)


def schedule_extraction(user_id: uuid.UUID, conversation_ids: list[uuid.UUID]) -> None:
    """Dispara a extração em background (chamar só depois do commit que encerrou as conversas)."""
    if not conversation_ids:
        return
    task = asyncio.create_task(extract_memory(user_id, list(conversation_ids)))
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)


async def forget(user_id: uuid.UUID) -> int:
    """
    /esquecer: apaga os fatos. Aluno cadastrado também tem a conversa aberta encerrada
    SEM extração (senão o que ele acabou de dizer voltaria para a memória) e ganha logo
    uma conversa nova no mesmo tema, então o cadastro não é refeito. Aluno no meio do
    cadastro continua de onde estava.
    """
    async with get_db() as db:
        repo = UserRepository(db)
        await repo.lock_user(user_id)
        removed = await repo.clear_facts(user_id)
        user = await repo.get_user(user_id)
        if user and user.name and user.english_level and user.preferred_topic:
            await repo.close_open_conversations(user_id, extract_memory=False)
            await repo.create_conversation(
                user_id, state="chatting",
                topic=user.preferred_topic, english_level=user.english_level,
            )
    logger.info("Memória de user_id=%s apagada a pedido do aluno (%d fato(s))", user_id, removed)
    return removed


# ─────────────────────────────────────────────
# Varredura das conversas expiradas
# ─────────────────────────────────────────────

async def sweep_expired_once() -> int:
    """Encerra as conversas que passaram do timeout e agenda a extração. Devolve quantas."""
    async with get_db() as db:
        by_user = await UserRepository(db).close_expired_conversations()
    for user_id, conv_ids in by_user.items():
        schedule_extraction(user_id, conv_ids)
    total = sum(len(v) for v in by_user.values())
    if total:
        logger.info("🧹 %d conversa(s) expirada(s) encerrada(s); extraindo memória", total)
    return total


async def _sweep_loop() -> None:
    while True:
        try:
            await sweep_expired_once()
        except Exception as e:
            logger.error("Varredura de conversas expiradas falhou: %s", e)
        await asyncio.sleep(SWEEP_INTERVAL_SECONDS)


def start_sweeper() -> None:
    global _sweeper
    if _sweeper is None:
        _sweeper = asyncio.create_task(_sweep_loop())


async def stop_sweeper() -> None:
    """Para a varredura e espera (até 10 s) as extrações em andamento."""
    global _sweeper
    if _sweeper is not None:
        _sweeper.cancel()
        try:
            await _sweeper
        except asyncio.CancelledError:
            pass
        _sweeper = None
    if _tasks:
        await asyncio.wait(set(_tasks), timeout=10)
