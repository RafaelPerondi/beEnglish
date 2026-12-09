"""
Cliente da WhatsApp Cloud API oficial da Meta (Graph API), via httpx.

Todas as funções de envio devolvem True/False e nunca lançam exceção.
Em caso de erro, o corpo da resposta da Meta é registrado no log.

Todo envio cobrável (texto, botões, lista, imagem, áudio) passa pelo teto mensal
global do abuse_guard: se o teto foi atingido, o envio é barrado antes da
chamada à Meta. mark_as_read e os alertas ao admin (send_text(..., billable=False))
não contam.
"""

from __future__ import annotations

import logging
import mimetypes
from pathlib import Path

import httpx

from config import settings
from app.services import abuse_guard

logger = logging.getLogger(__name__)

# Limites da Cloud API
MAX_TEXT = 4096
MAX_CAPTION = 1024
MAX_BUTTONS = 3
MAX_BUTTON_TITLE = 20
MAX_LIST_ROWS = 10
MAX_ROW_TITLE = 24
MAX_ROW_DESCRIPTION = 72
MAX_LIST_BUTTON = 20

_http_client: httpx.AsyncClient | None = None


def _get_client() -> httpx.AsyncClient:
    global _http_client
    if _http_client is None or _http_client.is_closed:
        _http_client = httpx.AsyncClient(timeout=30.0)
    return _http_client


def _graph_url(path: str) -> str:
    return f"https://graph.facebook.com/{settings.whatsapp_api_version}/{path}"


def _auth() -> dict:
    return {"Authorization": f"Bearer {settings.whatsapp_token}"}


def _cut(text: str, limit: int) -> str:
    """Corta o texto no limite, terminando com '…'."""
    text = text or ""
    return text if len(text) <= limit else text[: limit - 1] + "…"


async def _post_message(payload: dict, what: str, billable: bool = True) -> bool:
    """POST em /{phone_number_id}/messages. Devolve True se a Meta aceitou."""
    if billable and not await abuse_guard.reserve_outbound():
        logger.warning("Envio de %s para %s barrado: teto mensal atingido", what, payload.get("to", "-"))
        return False

    url = _graph_url(f"{settings.whatsapp_phone_number_id}/messages")
    body = {"messaging_product": "whatsapp", **payload}
    level = logging.ERROR if billable else logging.WARNING  # alerta ao admin / leitura: falha não é grave
    try:
        response = await _get_client().post(url, json=body, headers=_auth())
    except httpx.HTTPError as e:
        logger.log(level, "Falha de rede ao enviar %s: %s", what, e)
        ok = False
    else:
        ok = response.status_code < 400
        if not ok:
            logger.log(level, "Meta recusou %s (%s): %s", what, response.status_code, response.text)

    if billable:
        if ok:
            await abuse_guard.commit_outbound()
        else:
            abuse_guard.release_outbound()
    if ok:
        logger.info("%s enviado(a) para %s", what, payload.get("to", "-"))
    return ok


async def _cap_blocks_media(to: str, what: str) -> bool:
    """Evita subir mídia à toa quando o teto mensal já foi atingido."""
    if await abuse_guard.outbound_cap_reached():
        logger.warning("Envio de %s para %s barrado: teto mensal atingido", what, to)
        return True
    return False


async def _upload_media(path: Path, mime_type: str) -> str | None:
    """Sobe um arquivo em /{phone_number_id}/media e devolve o media id."""
    url = _graph_url(f"{settings.whatsapp_phone_number_id}/media")
    try:
        files = {"file": (path.name, path.read_bytes(), mime_type)}
        data = {"messaging_product": "whatsapp", "type": mime_type}
        response = await _get_client().post(url, data=data, files=files, headers=_auth())
    except (OSError, httpx.HTTPError) as e:
        logger.error("Falha ao subir mídia %s: %s", path, e)
        return None
    if response.status_code >= 400:
        logger.error("Meta recusou upload de %s (%s): %s", path.name, response.status_code, response.text)
        return None
    return response.json().get("id")


# ─────────────────────────────────────────────
# Envio
# ─────────────────────────────────────────────

async def send_text(to: str, text: str, billable: bool = True) -> bool:
    """billable=False só para alertas ao admin: não conta nem é barrado pelo teto mensal."""
    return await _post_message(
        {"to": to, "type": "text", "text": {"body": _cut(text, MAX_TEXT)}},
        "texto" if billable else "alerta ao admin",
        billable=billable,
    )


async def send_buttons(to: str, body: str, buttons: list[tuple[str, str]]) -> bool:
    """Mensagem com até 3 botões de resposta. buttons = [(id, título), ...]"""
    payload = {
        "to": to,
        "type": "interactive",
        "interactive": {
            "type": "button",
            "body": {"text": _cut(body, 1024)},
            "action": {
                "buttons": [
                    {"type": "reply", "reply": {"id": bid, "title": _cut(title, MAX_BUTTON_TITLE)}}
                    for bid, title in buttons[:MAX_BUTTONS]
                ]
            },
        },
    }
    return await _post_message(payload, "botões")


def _list_row(row_id: str, title: str, description: str) -> dict:
    row = {"id": row_id, "title": _cut(title, MAX_ROW_TITLE)}
    if description:  # descrição é opcional; não manda string vazia
        row["description"] = _cut(description, MAX_ROW_DESCRIPTION)
    return row


async def send_list(
    to: str, body: str, button_label: str, rows: list[tuple[str, str, str]],
) -> bool:
    """Mensagem de lista com até 10 linhas. rows = [(id, título, descrição), ...]"""
    payload = {
        "to": to,
        "type": "interactive",
        "interactive": {
            "type": "list",
            "body": {"text": _cut(body, 4096)},
            "action": {
                "button": _cut(button_label, MAX_LIST_BUTTON),
                "sections": [{
                    "title": "Opções",
                    "rows": [_list_row(rid, title, desc) for rid, title, desc in rows[:MAX_LIST_ROWS]],
                }],
            },
        },
    }
    return await _post_message(payload, "lista")


async def send_image(to: str, path: Path, caption: str | None = None) -> bool:
    if await _cap_blocks_media(to, "imagem"):
        return False
    mime = mimetypes.guess_type(path.name)[0] or "image/png"
    media_id = await _upload_media(path, mime)
    if not media_id:
        return False
    image = {"id": media_id}
    if caption:
        image["caption"] = _cut(caption, MAX_CAPTION)
    return await _post_message({"to": to, "type": "image", "image": image}, "imagem")


async def send_audio(to: str, path: Path, voice: bool = True) -> bool:
    """Envia áudio. Com voice=True (arquivo .ogg/opus) aparece como mensagem de voz."""
    if await _cap_blocks_media(to, "áudio"):
        return False
    mime = "audio/ogg" if path.suffix.lower() in (".ogg", ".opus") else "audio/mpeg"
    media_id = await _upload_media(path, mime)
    if not media_id:
        return False
    audio = {"id": media_id}
    if voice:
        audio["voice"] = True
    return await _post_message({"to": to, "type": "audio", "audio": audio}, "áudio")


async def mark_as_read(message_id: str, typing: bool = True) -> bool:
    """Marca a mensagem como lida e, se typing=True, mostra 'digitando…' para o aluno."""
    payload = {"status": "read", "message_id": message_id}
    if typing:
        payload["typing_indicator"] = {"type": "text"}
    return await _post_message(payload, "confirmação de leitura", billable=False)


# ─────────────────────────────────────────────
# Download de mídia
# ─────────────────────────────────────────────

async def download_media(media_id: str, dest_path: Path) -> bool:
    """Busca a URL da mídia em /{media_id} e baixa o arquivo (também com Bearer)."""
    client = _get_client()
    try:
        meta = await client.get(_graph_url(media_id), headers=_auth())
        if meta.status_code >= 400:
            logger.error("Meta recusou info da mídia %s (%s): %s", media_id, meta.status_code, meta.text)
            return False
        media_url = meta.json().get("url")
        if not media_url:
            logger.error("Mídia %s sem url na resposta da Meta", media_id)
            return False

        response = await client.get(media_url, headers=_auth())
        if response.status_code >= 400:
            logger.error("Falha ao baixar mídia %s (%s): %s", media_id, response.status_code, response.text[:500])
            return False
        dest_path.write_bytes(response.content)
        logger.info("Mídia baixada: %s", dest_path)
        return True
    except (OSError, httpx.HTTPError, ValueError) as e:
        logger.error("Erro ao baixar mídia %s: %s", media_id, e)
        return False


async def close() -> None:
    global _http_client
    if _http_client and not _http_client.is_closed:
        await _http_client.aclose()
        _http_client = None
