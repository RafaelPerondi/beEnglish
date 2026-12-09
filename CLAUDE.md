# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project overview

A WhatsApp bot that teaches English via conversational AI. Built with FastAPI, receives messages through the Evolution API (a self-hosted WhatsApp gateway) webhook, uses OpenAI (GPT for chat/correction, Whisper for transcription, TTS for audio replies) and renders feedback as a Pillow-generated image. All conversation/user state lives in PostgreSQL. Code comments and log/user-facing strings are in Portuguese (pt-BR); the bot's teaching content and messages to students are in English by design.

## Commands

There is no test suite, linter, or build step configured in this repo (no `pytest`, no lint config, no CI). Verifying changes means running the bot and exercising the webhook.

```bash
# Install deps (Python 3.10+, 3.11 in Docker)
pip install -r requirements.txt

# Run locally (reads .env from repo root)
python main.py
# Enable auto-reload for local dev:
DEV_RELOAD=true python main.py

# Full stack (bot + Postgres + Evolution API + pgAdmin)
docker compose up -d
docker compose logs -f bot

# Apply the DB schema manually against Postgres
psql -U evo_user -d evolution -f 001_schema.sql

# Expose local server for the Evolution API webhook, then register it
ngrok http 8000
python setup_webhook.py   # POSTs NGROK_URL + /webhook/messages to Evolution API
```

Health check: `GET /health`. API docs: `/docs` (FastAPI auto-generated).

## Architecture

**Request flow:** Evolution API POSTs every WhatsApp event to `POST /webhook/messages` (`app/routes/webhook.py`). That single handler is the orchestrator for the entire bot — it extracts text/poll-vote/audio from the Evolution payload, loads (or creates) the user and their active conversation from Postgres, and dispatches on `conversation.state` via a `match` statement:

```
new → waiting_name → waiting_level → waiting_topic → chatting
```

Each state has a `_handle_*` function in `webhook.py`. `chatting` is the steady state: user replies (text or audio) get corrected by OpenAI, saved to the DB, rendered into a feedback image (audio path) or inline text correction (text path), and the bot generates a conversational follow-up (`openai_service.chat_response`) that's sent back as text (and audio, for the audio path).

Level and topic selection use WhatsApp **polls** (`whatsapp_service.send_poll`), with plain-text fallback (`A`/`B`/`C` or free-typed topic) since poll UI can fail — see `POLL_LEVEL_MAP`/`POLL_TOPIC_MAP` and `_extract_poll_response` in `webhook.py`, which handles several different payload shapes Evolution API has used across versions.

**Persistence:** `app/database/` is the only source of truth for state.
- `connection.py` — async SQLAlchemy engine/session factory; `get_db()` is an async context manager that commits on success and rolls back on exception. Must call `init_db()` once at startup (done in `app/server.py` lifespan) before using it.
- `models.py` — SQLAlchemy 2.0 declarative models mirroring `001_schema.sql` exactly (`User`, `UserProgress`, `Conversation`, `Message`, `Correction`, `CorrectionError`, `CorrectionTip`, plus unused-so-far `learning_paths`/`lessons`/`user_lessons` tables for a planned structured-curriculum feature).
- `repository.py` — `UserRepository` is the only place that should touch SQLAlchemy directly; routes/services call through it (`get_or_create_user`, `get_or_create_conversation`, `add_message`, `save_correction`, `increment_progress`, etc). A conversation is considered "active" if `state != 'ended'` and `updated_at` is within `session_timeout_minutes`; otherwise a new one is created.
- `001_schema.sql` is the canonical schema definition (run manually — there's no migration tool). Keep `models.py` in sync with it by hand if either changes.

**`app/models/session.py` and `app/services/session_manager.py` are legacy** — an earlier in-memory-session design that has been fully replaced by the Postgres-backed repository above. `ConversationState`/`EnglishLevel` enums from `session.py` are still imported and used (state strings, level descriptions/CEFR mapping), but `SessionManager`/`Session` are dead code not wired into `server.py` or `webhook.py`.

**Services** (`app/services/`), each independent and stateless aside from module-level clients:
- `openai_service.py` — all OpenAI calls (`gpt-4o-mini` for chat/correction, `whisper-1` for transcription, `tts-1` for speech). Builds level-adapted system prompts (`_build_system_prompt`) so the *conversational* GPT calls never correct grammar — that's a deliberate separation from `correct_text`, which uses a different prompt and always returns strict JSON (`original`, `corrected`, `errors[]`, `tips[]`, `encouragement`). `transcribe_audio` shells out to `ffmpeg` to convert WhatsApp's `.ogg` to 16kHz mono before sending to Whisper (falls back to the original file if `ffmpeg` fails).
- `whatsapp_service.py` — thin async wrapper over Evolution API v2 REST endpoints (`sendText`, `sendWhatsAppAudio`, `sendMedia`, `sendPoll`, media download/base64). Keeps a module-level `httpx.AsyncClient` lazily created/reused; `close()` must be called on shutdown (done in `server.py` lifespan).
- `image_service.py` — renders the feedback image entirely with Pillow (no HTML/browser rendering). Notable design points if touching this file: 6× supersampling + LANCZOS downsample for the score ring, phrase-level (not word-level) highlight matching so multi-word errors like "has went" highlight as one unit, tile-based glass-card compositing (not full-image RGBA layers) for performance, and `_normalize_input`/`_truncate` defensively handle malformed/oversized OpenAI output since it's never trusted.
- `session_manager.py` — legacy, see above.

**Config:** `config.py` defines a single Pydantic `Settings` object (`settings`) loaded from `.env` at the repo root; `.env.example` documents the expected keys. `AUDIO_CACHE_DIR` and `FONTS_DIR` are created on import. `database_url` has a default pointing at the Docker Compose Postgres service — override via `.env` for other setups.

**Docker Compose stack** (`docker-compose.yml`) runs four services on an external `evolution_default` network with external volumes (`evolution_postgres_data`, `evolution_evolution_instances`) — i.e. it's designed to attach to Postgres/Evolution API infrastructure that already exists rather than provision it fresh. Don't assume `docker compose up` from a clean slate works without those external resources present.

## Working in this codebase

- New conversation states or bot messages belong in `webhook.py`'s `MESSAGES` dict and the state machine `match` — keep the state machine linear; don't reintroduce in-memory session state.
- Any new persisted field goes in both `001_schema.sql` and `app/database/models.py` (and usually a new/updated method on `UserRepository`); there's no migration framework, so schema changes are applied manually.
- Files with a `.bak` suffix (`app/services/image_service.py.bak`, `app/services/whatsapp_service.py.bak`, `main.py.bak`) are manual backups, not code — don't import from them or treat them as current behavior.
