"""
Proteção contra spam e bots em loop.

Regra de ouro: quem abusa é IGNORADO EM SILÊNCIO — sem resposta, sem chamada
à OpenAI e sem confirmação de leitura.

Ordem das verificações em allow_incoming() (logo após a deduplicação):
  1. número bloqueado (tabela blocked_numbers, cache em memória de 60 s)
  2. detector de bot em loop → bloqueia por BLOCK_HOURS; a partir do
     LOOP_PERMANENT_AFTER-ésimo bloqueio do mesmo número, permanente
  3. limite por número (RATE_LIMIT_PER_MINUTE / RATE_LIMIT_PER_DAY, janela deslizante)
  4. teto mensal global de envios (MAX_OUTBOUND_PER_MONTH, mês de America/Sao_Paulo)

O teto global também é aplicado em cada envio (reserve/commit/release_outbound,
chamados pelo whatsapp_service), então um turno já em andamento para no meio.

Estado em memória (contadores e cache de bloqueio) é proposital: é barato e
um restart só "perdoa" os contadores por número; bloqueios e o contador
global de envios ficam no banco.

Alertas ao admin (ADMIN_PHONE, opcional): 1 texto por bloqueio, 1 por mês quando
o teto é atingido e 1 por número novo (primeira mensagem, notify_new_user). Não contam para o teto nem são barrados por ele; se a Meta
recusar (janela de 24h do admin fechada), só fica no log.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections import deque
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone

from config import settings
from app.database.connection import get_db
from app.database.repository import UserRepository

logger = logging.getLogger(__name__)

try:
    from zoneinfo import ZoneInfo
    SP_TZ = ZoneInfo("America/Sao_Paulo")
except Exception:  # sem tzdata: São Paulo não tem horário de verão desde 2019
    SP_TZ = timezone(timedelta(hours=-3))

BLOCK_CACHE_TTL = 60          # s até reconsultar o banco (desbloqueio manual vale em ≤ 1 min)
CLEANUP_INTERVAL = 600        # s entre limpezas dos contadores em memória
DAY_SECONDS = 86400


def today_sp() -> date:
    return datetime.now(SP_TZ).date()


# ─────────────────────────────────────────────
# Alertas ao admin
# ─────────────────────────────────────────────

_alert_tasks: set[asyncio.Task] = set()


def _admin_phone() -> str:
    return "".join(ch for ch in settings.admin_phone if ch.isdigit())


async def _alert_admin(text: str) -> None:
    admin = _admin_phone()
    if not admin:
        return
    from app.services import whatsapp_service  # import tardio: whatsapp_service importa este módulo
    if await whatsapp_service.send_text(admin, text, billable=False):
        logger.info("Alerta enviado ao admin %s", admin)
    else:
        logger.warning("Alerta ao admin %s não enviado (janela de 24h fechada?): %s", admin, text)


def _spawn(coro) -> None:
    task = asyncio.create_task(coro)
    _alert_tasks.add(task)
    task.add_done_callback(_alert_tasks.discard)


def notify_new_user(phone: str) -> None:
    """Número que ainda não existia em users mandou a 1ª mensagem: avisa o admin (em background)."""
    if phone == _admin_phone():
        return
    _spawn(_alert_admin(f"📱 O número +{phone} mandou mensagem para você."))


# ─────────────────────────────────────────────
# Estado por número (em memória)
# ─────────────────────────────────────────────

@dataclass
class _Track:
    last_at: float = 0.0
    burst: int = 0                       # mensagens seguidas com intervalo curto
    last_text: str | None = None
    repeat: int = 0                      # vezes seguidas do mesmo texto
    repeat_first_at: float = 0.0
    minute: deque = field(default_factory=deque)   # horários das mensagens aceitas
    day: deque = field(default_factory=deque)
    minute_warned: bool = False
    day_warned: bool = False


_tracks: dict[str, _Track] = {}
_block_cache: dict[str, tuple[float, float | None]] = {}  # phone → (checado em, até [epoch] | None=permanente)
_last_cleanup = time.monotonic()


def _cleanup(now: float) -> None:
    global _last_cleanup
    if now - _last_cleanup < CLEANUP_INTERVAL:
        return
    _last_cleanup = now
    for phone, track in list(_tracks.items()):
        if now - track.last_at > DAY_SECONDS:
            del _tracks[phone]
    for phone, (checked_at, _) in list(_block_cache.items()):
        if now - checked_at > BLOCK_CACHE_TTL:
            del _block_cache[phone]


# ─────────────────────────────────────────────
# 1. Bloqueio
# ─────────────────────────────────────────────

async def _is_blocked(phone: str) -> bool:
    cached = _block_cache.get(phone)
    if cached and time.monotonic() - cached[0] < BLOCK_CACHE_TTL:
        until = cached[1]
        if until is None or until > time.time():
            return True

    try:
        async with get_db() as db:
            block = await UserRepository(db).get_block(phone)
    except Exception as e:  # banco fora: não dá para saber, segue (o processamento vai falhar de qualquer jeito)
        logger.error("Não consegui consultar blocked_numbers para %s: %s", phone, e)
        return False

    if UserRepository.block_is_active(block):
        until = block.blocked_until.timestamp() if block.blocked_until else None
        _block_cache[phone] = (time.monotonic(), until)
        return True
    _block_cache.pop(phone, None)
    return False


async def _block(phone: str, reason: str) -> None:
    # Marca no cache antes do await: mensagens concorrentes do mesmo número já caem no bloqueio
    _block_cache[phone] = (time.monotonic(), None)
    track = _tracks.get(phone)
    if track:
        track.burst = track.repeat = 0
        track.last_text = None
    try:
        async with get_db() as db:
            block = await UserRepository(db).block_number(
                phone, reason, settings.block_hours, settings.loop_permanent_after,
            )
        until = block.blocked_until
        _block_cache[phone] = (time.monotonic(), until.timestamp() if until else None)
        until_txt = until.astimezone(SP_TZ).strftime("%d/%m %H:%M") if until else "PERMANENTE"
        logger.warning("🚫 Número %s BLOQUEADO (%s) até %s", phone, block.reason, until_txt)
        _spawn(_alert_admin(
            f"🚫 *Anti-spam:* número {phone} bloqueado até {until_txt}.\n"
            f"Motivo: {block.reason}.\n"
            f"Desbloquear: python scripts/unblock.py {phone}"
        ))
    except Exception as e:
        logger.error("🚫 Número %s bloqueado só em memória (%s); falha ao gravar no banco: %s", phone, reason, e)
        _spawn(_alert_admin(
            f"🚫 *Anti-spam:* número {phone} bloqueado só em memória (falha no banco).\nMotivo: {reason}."
        ))


# ─────────────────────────────────────────────
# 2. Detector de bot em loop
# ─────────────────────────────────────────────

def _detect_loop(track: _Track, text: str | None, now: float) -> str | None:
    """Atualiza o histórico do número e devolve o motivo do bloqueio, se houver."""
    if track.last_at and now - track.last_at < settings.loop_burst_seconds:
        track.burst += 1
    else:
        track.burst = 1
    track.last_at = now

    if text is not None:
        norm = " ".join(text.lower().split())
        if norm == track.last_text and now - track.repeat_first_at <= settings.loop_repeat_minutes * 60:
            track.repeat += 1
        else:
            track.last_text, track.repeat, track.repeat_first_at = norm, 1, now

    if track.burst >= settings.loop_burst_count:
        return (f"{track.burst} mensagens seguidas com menos de "
                f"{settings.loop_burst_seconds:g}s entre elas")
    if text is not None and track.repeat >= settings.loop_repeat_count:
        return (f"mesmo texto {track.repeat}x seguidas em "
                f"{settings.loop_repeat_minutes} min")
    return None


# ─────────────────────────────────────────────
# 3. Limite por número (janela deslizante, só mensagens aceitas contam)
# ─────────────────────────────────────────────

def _within_limit(window: deque, limit: int, span: float, now: float) -> bool:
    while window and now - window[0] >= span:
        window.popleft()
    return len(window) < limit


def _check_rate(phone: str, track: _Track, now: float) -> bool:
    if not _within_limit(track.minute, settings.rate_limit_per_minute, 60, now):
        if not track.minute_warned:
            track.minute_warned = True
            logger.warning("⏱️ %s passou de %d mensagens/minuto — ignorando em silêncio",
                           phone, settings.rate_limit_per_minute)
        return False
    if not _within_limit(track.day, settings.rate_limit_per_day, DAY_SECONDS, now):
        if not track.day_warned:
            track.day_warned = True
            logger.warning("⏱️ %s passou de %d mensagens/dia — ignorando em silêncio",
                           phone, settings.rate_limit_per_day)
        return False

    track.minute.append(now)
    track.day.append(now)
    track.minute_warned = track.day_warned = False  # janela "nova": volta a avisar
    return True


# ─────────────────────────────────────────────
# 4. Teto mensal global de envios
# ─────────────────────────────────────────────
# O banco guarda 1 linha por dia (daily_outbound); o teto vale para a soma do mês.
# O alerta do mês é marcado na linha do dia 1 (claim_cap_alert).

_out_month: date | None = None   # dia 1 do mês corrente (America/Sao_Paulo)
_out_count = 0               # enviados com sucesso no mês + envios em andamento (reservados)
_out_cap_logged: date | None = None
_out_lock = asyncio.Lock()


def month_start_sp() -> date:
    return today_sp().replace(day=1)


async def _sync_outbound_month() -> None:
    """Na virada do mês (America/Sao_Paulo) ou no primeiro uso, carrega o total do mês do banco."""
    global _out_month, _out_count
    month = month_start_sp()
    if _out_month == month:
        return
    async with _out_lock:
        if _out_month == month:
            return
        try:
            async with get_db() as db:
                count = await UserRepository(db).get_outbound_month_count(month)
        except Exception as e:
            logger.error("Não consegui ler daily_outbound (contando do zero em memória): %s", e)
            count = 0
        _out_month, _out_count = month, count
        logger.info("Contador de envios de %s: %d/%d", month.strftime("%m/%Y"), count, settings.max_outbound_per_month)


def _log_cap_once() -> None:
    global _out_cap_logged
    if _out_cap_logged != _out_month:
        _out_cap_logged = _out_month
        logger.error(
            "🛑 TETO MENSAL ATINGIDO: %d/%d envios em %s. O bot não responde ninguém nem chama a "
            "OpenAI até o dia 1 do próximo mês (America/Sao_Paulo).",
            _out_count, settings.max_outbound_per_month, _out_month.strftime("%m/%Y"),
        )
        _spawn(_cap_alert(_out_month))


async def _cap_alert(month: date) -> None:
    """1 alerta por mês, mesmo com restart: alert_sent da linha do dia 1 é marcado de forma atômica."""
    if not _admin_phone():
        return
    try:
        async with get_db() as db:
            first = await UserRepository(db).claim_cap_alert(month)
    except Exception as e:
        logger.error("Não consegui marcar o alerta do teto no banco (enviando assim mesmo): %s", e)
        first = True
    if first:
        await _alert_admin(
            f"🛑 *Teto mensal atingido:* {settings.max_outbound_per_month} envios em "
            f"{month.strftime('%m/%Y')}. O bot fica em silêncio para todos até o dia 1 do próximo mês.\n"
            f"Para liberar antes: aumente MAX_OUTBOUND_PER_MONTH no .env e recrie o container."
        )


async def outbound_cap_reached() -> bool:
    await _sync_outbound_month()
    if _out_count >= settings.max_outbound_per_month:
        _log_cap_once()
        return True
    return False


async def reserve_outbound() -> bool:
    """Reserva uma vaga antes de enviar. False = teto atingido, não envie."""
    global _out_count
    if await outbound_cap_reached():
        return False
    _out_count += 1
    return True


def release_outbound() -> None:
    """Envio falhou: devolve a vaga reservada."""
    global _out_count
    _out_count = max(0, _out_count - 1)


async def commit_outbound() -> None:
    """Envio aceito pela Meta: grava no banco, na linha do dia (a vaga já foi contada em memória)."""
    try:
        async with get_db() as db:
            await UserRepository(db).increment_outbound(today_sp())
    except Exception as e:
        logger.error("Falha ao gravar daily_outbound (contador segue em memória): %s", e)
    if _out_count >= settings.max_outbound_per_month:
        _log_cap_once()


# ─────────────────────────────────────────────
# Ponto de entrada
# ─────────────────────────────────────────────

async def allow_incoming(phone: str, text: str | None, received_at: float) -> bool:
    """
    True = pode processar. False = ignore em silêncio (já logado quando relevante).
    received_at: time.monotonic() de quando o webhook recebeu a mensagem.
    """
    _cleanup(received_at)

    if await _is_blocked(phone):
        logger.debug("Ignorado (bloqueado): %s", phone)
        return False

    track = _tracks.setdefault(phone, _Track())
    reason = _detect_loop(track, text, received_at)
    if reason:
        await _block(phone, reason)
        return False

    if not _check_rate(phone, track, received_at):
        logger.debug("Ignorado (limite por número): %s", phone)
        return False

    if await outbound_cap_reached():
        logger.debug("Ignorado (teto mensal de envios): %s", phone)
        return False

    return True
