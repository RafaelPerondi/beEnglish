# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project overview

A WhatsApp bot that teaches English via conversational AI. Built with FastAPI, receives messages through the official **WhatsApp Cloud API** (Meta Graph API, called directly with httpx — no SDK, no Evolution API), uses OpenAI (GPT for chat/correction, Whisper for transcription, TTS for voice replies) and renders feedback as a Pillow-generated image. All conversation/user state lives in PostgreSQL. Code comments and log/user-facing strings are in Portuguese (pt-BR); the bot's teaching content and messages to students are in English by design. `DOCUMENTACAO.md` is the detailed (pt-BR) operations doc.

## Commands

There is no test suite, linter, or build step configured in this repo (no `pytest`, no lint config, no CI). Verifying changes means running the bot and exercising the webhook.

```bash
# Install deps (Python 3.10+, 3.11 in Docker)
pip install -r requirements.txt

# Run locally (reads .env from repo root)
python main.py
# Enable auto-reload for local dev:
DEV_RELOAD=true python main.py

# Full stack (bot + Postgres + pgAdmin + Caddy for public HTTPS)
docker compose up -d --build
docker compose logs -f bot

# Apply the DB schema manually against Postgres
psql -U evo_user -d evolution -f 001_schema.sql
```

The webhook is registered in the Meta developer panel, not by code: callback `https://$PUBLIC_DOMAIN/webhook/whatsapp` + `WHATSAPP_VERIFY_TOKEN`, subscribed to the `messages` field. Never print `WHATSAPP_TOKEN` / `WHATSAPP_APP_SECRET`; check presence with `grep -c`. `DOCUMENTACAO.md` §9 has curl tests (verify GET, signed POST via `openssl dgst -hmac`).

Health check: `GET /health` (real `SELECT 1`, 503 on DB failure). API docs: `/docs`. Both are only reachable on `localhost:8000` — Caddy exposes only `/webhook/whatsapp*` publicly; everything else is 404.

## Architecture

**Request flow:** Meta POSTs every WhatsApp event to `POST /webhook/whatsapp` (`app/routes/webhook.py`) through Caddy. The handler validates `X-Hub-Signature-256` (HMAC-SHA256 of the raw body with `WHATSAPP_APP_SECRET`, 403 if invalid), walks `entry[].changes[].value.messages[]` (ignores `statuses`), dedups by wamid (in-memory dict, 1h TTL), spawns one `asyncio.Task` per message (references kept in a set) and returns 200 immediately. `GET /webhook/whatsapp` answers Meta's `hub.challenge` verification. The background `_handle_incoming` first runs `abuse_guard.allow_incoming` (blocked number → loop detector → per-number rate limit → global monthly outbound cap; anything that fails is ignored in silence: no read receipt, no reply, no OpenAI call), then marks the message read with a typing indicator, handles `/reset` and `/esquecer`/`/forget`, ignores `reaction`, answers unsupported types with a short hint, then loads (or creates) the user — keyed by `from`/wa_id as-is — and their active conversation, and dispatches on `conversation.state` via a `match` statement:

```
new → waiting_name → waiting_level → waiting_topic → chatting
```

Each state has a `_handle_*` function in `webhook.py`. A student who already has name, level and `preferred_topic` saved never redoes registration after a timeout: `repo.get_or_create_conversation(user)` creates the new conversation directly in `chatting` with the last topic/level, and the reply greets them by name (`session_data["returning"]` = the conversation has no assistant message yet). `/reset` still restarts registration but keeps the memory. `chatting` is the steady state: the student's text or audio (downloaded via `download_media`, transcribed by Whisper) is corrected by OpenAI and saved, then the bot generates a conversational follow-up (`openai_service.chat_response`).

Outgoing message count per turn is deliberately minimal because Meta bills every delivered service message (1,000 free per number per month, since 2026-10-01): text turn = **1** message (correction + separator line + reply); audio turn = **3** (feedback image with tips in the caption, voice note, reply text). Keep it that way when adding features.

Level selection uses interactive **buttons** (`LEVEL_BUTTONS`, ids `level_A/B/C`; typed `A`/`B`/`C` still accepted) and topic selection an interactive **list** (`TOPICS`, ids `topic_*`; `topic_other` asks for a typed topic, and any free text is accepted as a topic). The prompt text goes in the body of the same interactive message.

**Long-term memory** (`memory_service.py`, table `student_memory`): when a conversation ends (timeout, `/reset`, or any new conversation being created) its messages + the current facts go to `openai_service.update_student_facts` (JSON mode) which returns the full updated list; `clean_facts` validates it (strings, ≤150 chars, dedup, `MEMORY_MAX_FACTS`, drops emails/long digit runs/"senha") and `replace_facts` swaps the whole list in one transaction under `lock_user` (FOR UPDATE), discarding the result if the facts changed meanwhile (e.g. `/esquecer`). Ending is an atomic `UPDATE … WHERE state <> 'ended' RETURNING` (`close_open_conversations` / `close_expired_conversations`), so each conversation is extracted once; the repo collects ids in `repo.ended_conversations` and `webhook._after_commit` schedules the background extraction only after commit. A sweeper task (every 5 min, started/stopped in the `server.py` lifespan) ends expired conversations so the memory is ready before the student returns. Any failure keeps the old facts and only logs; never block the reply on extraction. Logs show the outcome and the fact *count* per extraction, never fact contents (no raw GPT output, no SQL parameters). The facts (plus name and level) go into `_build_system_prompt` under "What you know about the student …". `/esquecer` clears facts and ends the open conversation *without* extraction.

**Persistence:** `app/database/` is the only source of truth for state.
- `connection.py` — async SQLAlchemy engine/session factory; `get_db()` is an async context manager that commits on success and rolls back on exception. Must call `init_db()` once at startup (done in `app/server.py` lifespan) before using it.
- `models.py` — SQLAlchemy 2.0 declarative models mirroring `001_schema.sql` exactly (`User`, `UserProgress`, `Conversation`, `Message`, `Correction`, `CorrectionError`, `CorrectionTip`, `BlockedNumber`, `DailyOutbound`, `StudentMemory`).
- `repository.py` — `UserRepository` is the only place that should touch SQLAlchemy directly; routes/services call through it (`get_or_create_user`, `get_or_create_conversation`, `add_message`, `save_correction`, `increment_progress`, etc). A conversation is considered "active" if `state != 'ended'` and `updated_at` is within `session_timeout_minutes`; otherwise the open ones are ended (and queued for memory extraction) and a new one is created.
- `001_schema.sql` is the canonical schema definition (run manually — there's no migration tool). Keep `models.py` in sync with it by hand if either changes.
- `users.phone` stores digits only, same format as the Cloud API wa_id (some older Brazilian numbers are registered without the 9th digit — use wa_id as Meta sends it, never "fix" it).

`app/models/session.py` only holds the `EnglishLevel` enum (A/B/C with descriptions). There is no in-memory session state.

**Services** (`app/services/`), each independent and stateless aside from module-level clients:
- `openai_service.py` — all OpenAI calls (`gpt-4o-mini` for chat/correction/memory extraction, `whisper-1` for transcription, `tts-1` for speech). Builds level-adapted system prompts (`_build_system_prompt`) so the *conversational* GPT calls never correct grammar — a deliberate separation from `correct_text`, which uses a different prompt and always returns strict JSON (`original`, `corrected`, `errors[]`, `tips[]`, `encouragement`). `chat_response(session_data)` takes the DB history, which already ends with the student's message — don't append it again. `transcribe_audio` converts WhatsApp's `.ogg` to 16kHz mono mp3 with `ffmpeg` via `asyncio.create_subprocess_exec` (falls back to the original file). `text_to_speech` uses `response_format="opus"` and writes `.ogg`, required for WhatsApp voice notes.
- `whatsapp_service.py` — thin async wrapper over the Graph API (`https://graph.facebook.com/{WHATSAPP_API_VERSION}/{WHATSAPP_PHONE_NUMBER_ID}/messages`, Bearer `WHATSAPP_TOKEN`): `send_text`, `send_buttons` (≤3, title ≤20), `send_list` (≤10 rows, title ≤24), `send_image` / `send_audio(voice=True)` (upload to `/{phone_id}/media`, then send by id), `mark_as_read(typing=True)`, `download_media(media_id, dest)`. Over-limit text is cut with "…". All functions return True/False, never raise, and log Meta's error body. Module-level `httpx.AsyncClient` is reused; `close()` is called on shutdown (`server.py` lifespan).
- `abuse_guard.py` — anti-spam (see `DOCUMENTACAO.md` §10.1). Per-number rate counters and a 60s block cache live in memory; blocks (`blocked_numbers`, `NULL blocked_until` = permanent; `times_blocked` counts blocks and the `LOOP_PERMANENT_AFTER`-th one is permanent) and the send counter (`daily_outbound`, one row per America/Sao_Paulo day; the global cap `MAX_OUTBOUND_PER_MONTH` (1000) applies to the month's sum and silences the bot for everyone until the 1st; `alert_sent` on the month's day-1 row = cap alert already sent) live in Postgres. Optional `ADMIN_PHONE` gets one text per block, one per month on the cap and one per new user (`notify_new_user`, called by `webhook.py` after commit when `repo.created_new_user`; skipped for the admin's own number), via `send_text(..., billable=False)` (never counted or barred by the cap; failures only logged). `whatsapp_service._post_message` calls `reserve_outbound` / `commit_outbound` / `release_outbound` for every billable send (`mark_as_read` passes `billable=False`); any new send function must go through `_post_message`. Manual unblock: `scripts/unblock.py <phone> [--forget] | --list`.
- `image_service.py` — renders the feedback image entirely with Pillow (no HTML/browser rendering). Notable design points if touching this file: 6× supersampling + LANCZOS downsample for the score ring, phrase-level (not word-level) highlight matching so multi-word errors like "has went" highlight as one unit, tile-based glass-card compositing (not full-image RGBA layers) for performance, and `_normalize_input`/`_truncate` defensively handle malformed/oversized OpenAI output since it's never trusted.

**Config:** `config.py` defines a single Pydantic `Settings` object (`settings`) loaded from `.env` at the repo root (and from env vars injected by compose); `.env.example` documents the keys. Required: `OPENAI_API_KEY`, `WHATSAPP_TOKEN`, `WHATSAPP_APP_SECRET`, `WHATSAPP_VERIFY_TOKEN`, `WHATSAPP_PHONE_NUMBER_ID`, `DATABASE_URL` (no default/password in code). Optional: `WHATSAPP_API_VERSION` (v25.0), `SESSION_TIMEOUT_MINUTES`, `MEMORY_MAX_FACTS` (30), and the anti-spam settings (`RATE_LIMIT_PER_MINUTE`, `RATE_LIMIT_PER_DAY`, `LOOP_*`, `BLOCK_HOURS`, `MAX_OUTBOUND_PER_MONTH`, `ADMIN_PHONE`). `WHATSAPP_WABA_ID` (manual API queries, e.g. costs) and `PUBLIC_DOMAIN` (Caddy only) live in `.env` but the Python code doesn't read them. `AUDIO_CACHE_DIR` is created on import; it is scratch space only: an audio turn names every file `{turn_id}*` and deletes them in a `finally` (`helpers.remove_turn_files`), and startup deletes files older than 1 day (`helpers.purge_old_cache_files`). `.env*` is excluded by both `.gitignore` and `.dockerignore`.

**Docker Compose stack** (`docker-compose.yml`) runs four services on the external `evolution_default` network: `bot` (127.0.0.1:8000), `postgres` (127.0.0.1:5432, external volume `evolution_postgres_data` — student data, never drop it), `pgadmin` (127.0.0.1:5050) and `caddy` (0.0.0.0:80/443, `Caddyfile`, volumes `caddy_data`/`caddy_config`, automatic Let's Encrypt). The Evolution API is fully gone (service, volume, images, tables); the names `evolution_*`, `evo_user` and DB `evolution` are historical and stay. Don't assume `docker compose up` from a clean slate works without the external network/volume.

## Working in this codebase

- New conversation states or bot messages belong in `webhook.py`'s `MESSAGES` dict and the state machine `match` — keep the state machine linear; don't reintroduce in-memory session state (the wamid dedup dict, the background task sets in `webhook.py`/`memory_service.py`, the memory sweeper task and `abuse_guard`'s counters/cache are the only in-memory state, by design).
- Prefer folding text into an existing outgoing message (interactive body, image caption) over sending an extra one — every delivered message is billed.
- Any new persisted field goes in both `001_schema.sql` and `app/database/models.py` (and usually a new/updated method on `UserRepository`); there's no migration framework, so schema changes are applied manually.
- `README.md` is a short overview; `DOCUMENTACAO.md` is the detailed reference.
