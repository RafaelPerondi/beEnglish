"""
Webhook da WhatsApp Cloud API (Meta) e máquina de estados do bot professor.

GET  /webhook/whatsapp  → verificação do webhook pelo painel da Meta
POST /webhook/whatsapp  → eventos (mensagens). Valida a assinatura, responde 200
                          na hora e processa a mensagem em background.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import time

from fastapi import APIRouter, Request
from fastapi.responses import PlainTextResponse, Response

from config import settings, AUDIO_CACHE_DIR
from app.models.session import EnglishLevel
from app.database.connection import get_db
from app.database.repository import UserRepository
from app.services import abuse_guard, image_service, memory_service, openai_service, whatsapp_service
from app.utils.helpers import generate_id, is_valid_level, clean_text, remove_turn_files

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/webhook", tags=["webhook"])


# ─────────────────────────────────────────────
# Opções de nível (botões) e tema (lista)
# ─────────────────────────────────────────────

LEVEL_BUTTONS = [
    ("level_A", "A - Iniciante"),
    ("level_B", "B - Intermediário"),
    ("level_C", "C - Avançado"),
]

# (id, título na lista, tema enviado ao GPT)
TOPICS = [
    ("topic_travel", "Viagens e Culturas", "travel and cultures"),
    ("topic_tech", "Tecnologia e Inovação", "technology and innovation"),
    ("topic_movies", "Filmes e Séries", "movies and TV shows"),
    ("topic_sports", "Esportes e Fitness", "sports and fitness"),
    ("topic_music", "Música e Arte", "music and art"),
    ("topic_food", "Gastronomia", "food and cooking"),
    ("topic_business", "Negócios e Carreira", "business and career"),
    ("topic_other", "Outro", ""),
]
TOPIC_BY_ID = {tid: topic for tid, _, topic in TOPICS}
TOPIC_ROWS = [
    (tid, title, "Digite o tema que quiser" if tid == "topic_other" else "")
    for tid, title, _ in TOPICS
]

RESET_COMMANDS = ("/reset", "/reiniciar", "/novo")
FORGET_COMMANDS = ("/esquecer", "/forget")
SUPPORTED_TYPES = ("text", "audio", "interactive")
DEDUP_TTL_SECONDS = 3600
SEPARATOR = "\n\n━━━━━━━━━━━━\n\n"


# ─────────────────────────────────────────────
# Mensagens do bot (português)
# ─────────────────────────────────────────────

MESSAGES = {
    "welcome": (
        "👋 Olá! Seja muito bem-vindo(a)!\n\n"
        "Sou seu instrutor de inglês e estou aqui para te ajudar a praticar e evoluir. 🎓\n\n"
        "Vamos começar? Me diga, por gentileza, qual é o seu *nome*?"
    ),
    "ask_name": (
        "Por favor, me diga o seu *nome* para que eu possa te chamar corretamente. 😊"
    ),
    "ask_level": (
        "É um grande prazer conhecê-lo, {name}! 😊\n\n"
        "📚 Para personalizar nossas aulas, qual é o seu nível de inglês?"
    ),
    "invalid_level": (
        "Ops! Toque em um dos botões abaixo (ou digite A, B ou C). 😊\n\n"
        "📚 Qual é o seu nível de inglês?"
    ),
    "ask_topic": (
        "Excelente! Seu nível foi registrado como *{level}* ({description}). ✅\n\n"
        "🎯 Agora escolha um tema para conversarmos em inglês:"
    ),
    "invalid_topic": "Por favor, escolha um tema na lista ou digite o tema que preferir! 😊",
    "topic_list_button": "Ver temas",
    "ask_custom_topic": "Legal! Digite o tema que você quer conversar em inglês: 😊",
    "starting": (
        "Excelente! Prepararei uma conversa cuidadosamente elaborada sobre *{topic}* para você. 🎯\n\n"
        "Você poderá responder em inglês, seja por *áudio* 🎤 ou por *texto* ✍️."
    ),
    "chatting_hint": "Pode responder com *áudio* 🎤 ou *texto* ✍️!",
    "unsupported": "Por enquanto eu só entendo *texto* ✍️ ou *áudio* 🎤 em inglês. Tenta de novo? 😊",
    "audio_download_failed": "😅 Não consegui processar seu áudio. Tente novamente!",
    "audio_not_understood": "😅 Não consegui entender o áudio. Tente novamente!",
    "error": "😅 Ops! Algo deu errado. Tente novamente em alguns segundos.",
    "reset": "🔄 Sessão resetada! Vamos começar de novo.\n\nQual é o seu *nome*?",
    "forgotten": (
        "🧹 Pronto! Apaguei tudo o que eu tinha guardado sobre você nas nossas conversas.\n\n"
        "Seu nome, nível e tema continuam salvos. Pode continuar quando quiser! 😊"
    ),
}


# ─────────────────────────────────────────────
# Verificação do webhook (GET)
# ─────────────────────────────────────────────

@router.get("/whatsapp")
async def verify_webhook(request: Request):
    params = request.query_params
    mode = params.get("hub.mode")
    token = params.get("hub.verify_token", "")
    challenge = params.get("hub.challenge", "")

    if mode == "subscribe" and hmac.compare_digest(token, settings.whatsapp_verify_token):
        logger.info("Webhook verificado pela Meta")
        return PlainTextResponse(challenge)

    logger.warning("Verificação do webhook recusada (mode=%s)", mode)
    return Response(status_code=403)


# ─────────────────────────────────────────────
# Recebimento de eventos (POST)
# ─────────────────────────────────────────────

# Referências das tasks em andamento (sem isso o garbage collector pode cancelá-las)
_background_tasks: set[asyncio.Task] = set()

# wamid → horário em que foi visto (a Meta pode reenviar o mesmo evento)
_seen_message_ids: dict[str, float] = {}


def _valid_signature(raw_body: bytes, header: str) -> bool:
    expected = hmac.new(
        settings.whatsapp_app_secret.encode(), raw_body, hashlib.sha256,
    ).hexdigest()
    return hmac.compare_digest(f"sha256={expected}", header or "")


def _already_seen(message_id: str) -> bool:
    now = time.monotonic()
    for mid, seen_at in list(_seen_message_ids.items()):
        if now - seen_at > DEDUP_TTL_SECONDS:
            del _seen_message_ids[mid]
    if message_id in _seen_message_ids:
        return True
    _seen_message_ids[message_id] = now
    return False


@router.post("/whatsapp")
async def receive_webhook(request: Request):
    raw_body = await request.body()
    if not _valid_signature(raw_body, request.headers.get("X-Hub-Signature-256", "")):
        logger.warning("POST no webhook com assinatura inválida ou ausente")
        return Response(status_code=403)

    try:
        body = json.loads(raw_body)
    except ValueError:
        logger.error("Corpo do webhook não é JSON válido")
        return Response(status_code=400)

    # Só interessa value.messages[]; "statuses" (enviado/entregue/lido) é ignorado.
    for entry in body.get("entry", []):
        for change in entry.get("changes", []):
            for message in change.get("value", {}).get("messages", []):
                message_id = message.get("id", "")
                if not message_id or _already_seen(message_id):
                    continue
                task = asyncio.create_task(_handle_incoming(message, time.monotonic()))
                _background_tasks.add(task)
                task.add_done_callback(_background_tasks.discard)

    return {"status": "ok"}


# ─────────────────────────────────────────────
# Processamento de uma mensagem (em background)
# ─────────────────────────────────────────────

async def _handle_incoming(message: dict, received_at: float) -> None:
    phone = message.get("from", "")
    message_id = message.get("id", "")
    msg_type = message.get("type", "")

    # Reação a uma mensagem do bot: não responde (evita mensagem cobrada sem motivo)
    if msg_type == "reaction" or not phone:
        return

    # Anti-spam: bloqueado, bot em loop, limite por número ou teto diário → silêncio total
    loop_text = message.get("text", {}).get("body") if msg_type == "text" else None
    if not await abuse_guard.allow_incoming(phone, loop_text, received_at):
        return

    logger.info("Mensagem recebida de %s | Tipo: %s", phone, msg_type)

    # Marca como lida e mostra "digitando…" enquanto processamos (não é cobrado)
    await whatsapp_service.mark_as_read(message_id, typing=True)

    if msg_type not in SUPPORTED_TYPES:
        await whatsapp_service.send_text(phone, MESSAGES["unsupported"])
        return

    text = message.get("text", {}).get("body") if msg_type == "text" else None
    reply_id = _extract_reply_id(message)
    audio_id = message.get("audio", {}).get("id") if msg_type == "audio" else None

    try:
        command = text.strip().lower() if text else ""
        if command in RESET_COMMANDS:
            await _reset(phone)
        elif command in FORGET_COMMANDS:
            await _forget(phone)
        else:
            await _process_message(phone, text, reply_id, audio_id)
    except Exception as e:
        logger.exception("Erro ao processar mensagem de %s: %s", phone, e)
        await whatsapp_service.send_text(phone, MESSAGES["error"])


def _extract_reply_id(message: dict) -> str | None:
    """id do botão (button_reply) ou da linha da lista (list_reply) tocado pelo aluno."""
    if message.get("type") != "interactive":
        return None
    interactive = message.get("interactive", {})
    reply = interactive.get("button_reply") or interactive.get("list_reply") or {}
    return reply.get("id")


async def _reset(phone: str) -> None:
    """Refaz o cadastro. A conversa encerrada vai para a extração; a memória não é apagada."""
    async with get_db() as db:
        repo = UserRepository(db)
        user = await repo.get_or_create_user(phone)
        await repo.close_open_conversations(user.id)
        await repo.create_conversation(user.id, state="waiting_name")
    _after_commit(phone, user.id, repo)
    await whatsapp_service.send_text(phone, MESSAGES["reset"])


async def _forget(phone: str) -> None:
    """/esquecer: apaga a memória de longo prazo do aluno e confirma."""
    async with get_db() as db:
        repo = UserRepository(db)
        user = await repo.get_or_create_user(phone)
    _after_commit(phone, user.id, repo)
    await memory_service.forget(user.id)
    await whatsapp_service.send_text(phone, MESSAGES["forgotten"])


def _after_commit(phone: str, user_id, repo: UserRepository) -> None:
    """Efeitos que só valem depois do commit: alerta de número novo e extração de memória."""
    if repo.created_new_user:  # se deu erro antes, o usuário não foi salvo
        abuse_guard.notify_new_user(phone)
    memory_service.schedule_extraction(user_id, repo.ended_conversations)


async def _process_message(
    phone: str, text: str | None, reply_id: str | None, audio_id: str | None,
) -> None:
    async with get_db() as db:
        repo = UserRepository(db)
        user = await repo.get_or_create_user(phone)
        conv = await repo.get_or_create_conversation(user)
        if repo.created_new_conversation and conv.state == "chatting":
            # Aluno conhecido voltando depois do timeout: sessão nova sem refazer o cadastro
            await repo.increment_progress(user.id, new_session=True)

        match conv.state:
            case "new":
                await _handle_new(phone, user, conv, repo)
            case "waiting_name":
                await _handle_waiting_name(phone, text, user, conv, repo)
            case "waiting_level":
                await _handle_waiting_level(phone, text, reply_id, user, conv, repo)
            case "waiting_topic":
                await _handle_waiting_topic(phone, text, reply_id, user, conv, repo)
            case "chatting":
                await _handle_chatting(phone, text, audio_id, user, conv, repo)

    _after_commit(phone, user.id, repo)


# ─────────────────────────────────────────────
# Handlers de cada estado
# ─────────────────────────────────────────────

async def _handle_new(phone, user, conv, repo: UserRepository):
    await repo.update_conversation(conv.id, state="waiting_name")
    await repo.increment_progress(user.id, new_session=True)
    await whatsapp_service.send_text(phone, MESSAGES["welcome"])


async def _handle_waiting_name(phone, text, user, conv, repo: UserRepository):
    if not text:
        await whatsapp_service.send_text(phone, MESSAGES["ask_name"])
        return

    name = clean_text(text)
    await repo.update_user(user.id, name=name)
    await repo.update_conversation(conv.id, state="waiting_level")
    await whatsapp_service.send_buttons(
        phone, MESSAGES["ask_level"].format(name=name), LEVEL_BUTTONS,
    )


async def _handle_waiting_level(phone, text, reply_id, user, conv, repo: UserRepository):
    level_key = None
    if reply_id and reply_id.startswith("level_"):
        level_key = reply_id.removeprefix("level_")
    elif text and is_valid_level(text):
        level_key = text.strip().upper()

    if level_key not in ("A", "B", "C"):
        await whatsapp_service.send_buttons(phone, MESSAGES["invalid_level"], LEVEL_BUTTONS)
        return

    level_enum = EnglishLevel(level_key)
    await repo.update_user(user.id, english_level=level_key)
    await repo.update_conversation(conv.id, state="waiting_topic", english_level=level_key)

    await whatsapp_service.send_list(
        phone,
        MESSAGES["ask_topic"].format(level=level_enum.value, description=level_enum.description),
        MESSAGES["topic_list_button"],
        TOPIC_ROWS,
    )


async def _handle_waiting_topic(phone, text, reply_id, user, conv, repo: UserRepository):
    topic = None
    if reply_id == "topic_other":
        await whatsapp_service.send_text(phone, MESSAGES["ask_custom_topic"])
        return
    if reply_id in TOPIC_BY_ID:
        topic = TOPIC_BY_ID[reply_id]
    elif text:
        topic = clean_text(text)

    if not topic:
        await whatsapp_service.send_list(
            phone, MESSAGES["invalid_topic"], MESSAGES["topic_list_button"], TOPIC_ROWS,
        )
        return

    await repo.update_user(user.id, preferred_topic=topic)
    await repo.update_conversation(conv.id, state="chatting", topic=topic)

    facts = await repo.get_facts(user.id)
    session_data = _build_session_data(user.name, conv.english_level, topic, [], facts)
    first_message = await openai_service.generate_first_message(session_data)
    await repo.add_message(conv.id, "assistant", first_message)

    # Aviso de início + primeira pergunta numa mensagem só
    await whatsapp_service.send_text(
        phone, MESSAGES["starting"].format(topic=topic) + f"\n\n🎓 _{first_message}_",
    )


async def _handle_chatting(phone, text, audio_id, user, conv, repo: UserRepository):
    if audio_id:
        await _handle_audio_response(phone, audio_id, user, conv, repo)
    elif text:
        await _handle_text_response(phone, text, user, conv, repo)
    else:
        await whatsapp_service.send_text(phone, MESSAGES["chatting_hint"])


async def _handle_audio_response(phone, audio_id, user, conv, repo: UserRepository):
    """Áudio: imagem de feedback (dicas na legenda) + áudio de voz + texto da resposta.
    Todos os arquivos do turno usam o mesmo id e são apagados no fim, mesmo com erro."""
    turn_id = generate_id()
    try:
        await _audio_turn(phone, audio_id, turn_id, user, conv, repo)
    finally:
        remove_turn_files(turn_id)


async def _audio_turn(phone, audio_id, turn_id, user, conv, repo: UserRepository):
    audio_path = AUDIO_CACHE_DIR / f"{turn_id}.ogg"
    if not await whatsapp_service.download_media(audio_id, audio_path):
        await whatsapp_service.send_text(phone, MESSAGES["audio_download_failed"])
        return

    transcription = await openai_service.transcribe_audio(audio_path)
    if not transcription:
        await whatsapp_service.send_text(phone, MESSAGES["audio_not_understood"])
        return

    user_msg = await repo.add_message(
        conv.id, "user", transcription,
        message_type="audio", audio_transcription=transcription,
    )
    await repo.increment_progress(user.id, messages=1, audio_messages=1)

    correction = await openai_service.correct_text(transcription)
    await repo.save_correction(user_msg.id, correction)
    await repo.increment_progress(user.id, errors_found=len(correction.get("errors", [])))

    image_path = image_service.generate_feedback_image(correction, turn_id)
    tips = correction.get("tips", [])
    caption = ("📚 *Dicas:*\n\n" + "\n".join(f"💡 {tip}" for tip in tips)) if tips else None
    await whatsapp_service.send_image(phone, image_path, caption=caption)

    reply = await _conversation_reply(user, conv, repo)
    reply_audio = await openai_service.text_to_speech(reply, f"{turn_id}_reply")
    await whatsapp_service.send_audio(phone, reply_audio, voice=True)
    await whatsapp_service.send_text(phone, f"📝 _{reply}_")


async def _handle_text_response(phone, text, user, conv, repo: UserRepository):
    """Texto: correção + resposta da conversa numa mensagem só."""
    user_msg = await repo.add_message(conv.id, "user", text)
    await repo.increment_progress(user.id, messages=1)

    correction = await openai_service.correct_text(text)
    await repo.save_correction(user_msg.id, correction)
    await repo.increment_progress(user.id, errors_found=len(correction.get("errors", [])))

    reply = await _conversation_reply(user, conv, repo)
    await whatsapp_service.send_text(
        phone, _format_text_correction(correction, text) + SEPARATOR + f"🎓 _{reply}_",
    )


# ─────────────────────────────────────────────
# Funções auxiliares
# ─────────────────────────────────────────────

async def _conversation_reply(user, conv, repo: UserRepository) -> str:
    """Gera e salva a resposta do professor. O histórico já inclui a última mensagem do aluno."""
    messages = await repo.get_conversation_messages(conv.id, limit=30)
    history = repo.messages_to_openai_format(messages)
    facts = await repo.get_facts(user.id)
    session_data = _build_session_data(user.name, conv.english_level, conv.topic, history, facts)
    # Conversa retomada (sem pergunta inicial do professor): a resposta cumprimenta pelo nome
    session_data["returning"] = not any(m["role"] == "assistant" for m in history)
    reply = await openai_service.chat_response(session_data)
    await repo.add_message(conv.id, "assistant", reply)
    return reply


def _format_text_correction(correction: dict, original: str) -> str:
    errors = correction.get("errors", [])
    if not errors:
        return f"✅ {correction.get('encouragement') or 'Perfect! No errors!'}"

    lines = ["📝 *Correction:*\n"]
    for error in errors:
        lines.append(f"  ✗ ~{error.get('wrong', '')}~  →  *{error.get('right', '')}*")
        if error.get("rule"):
            lines.append(f"     _{error['rule']}_")
    lines.append(f"\n✅ *Better version:*\n_{correction.get('corrected', original)}_")
    tips = correction.get("tips", [])
    if tips:
        lines.append("")
        lines.extend(f"💡 {tip}" for tip in tips)
    if correction.get("encouragement"):
        lines.append(f"\n💪 {correction['encouragement']}")
    return "\n".join(lines)


def _build_session_data(name, english_level, topic, chat_history, facts=None):
    try:
        level = EnglishLevel(english_level) if english_level else EnglishLevel.A
    except ValueError:
        level = EnglishLevel.A
    return {
        "name": name or "Student",
        "level": level,
        "topic": topic or "general conversation",
        "chat_history": chat_history,
        "facts": facts or [],
    }
