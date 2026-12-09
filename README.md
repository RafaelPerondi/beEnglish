# English Teacher Bot — WhatsApp

Bot professor de inglês no WhatsApp. O aluno conversa por texto ou áudio, o bot corrige, dá dicas em português e continua a conversa no nível dele.

**Stack:** Python 3.11 · FastAPI · PostgreSQL 15 (SQLAlchemy async) · OpenAI (GPT, Whisper, TTS) · Pillow · **WhatsApp Cloud API oficial da Meta** (Graph API via httpx) · Caddy (HTTPS) · Docker Compose.

A documentação completa (infra, variáveis, fluxo, banco, anti-spam, testes) está em **[`DOCUMENTACAO.md`](DOCUMENTACAO.md)**.

## Estrutura

```
English-App/
├── main.py              # Entrypoint (uvicorn)
├── config.py            # Settings lidas do .env
├── docker-compose.yml   # bot, postgres, pgadmin, caddy
├── Dockerfile
├── Caddyfile            # HTTPS público só para /webhook/whatsapp*
├── 001_schema.sql       # Schema do banco (aplicado à mão)
├── scripts/unblock.py   # Desbloqueio de números barrados pelo anti-spam
├── audio_cache/         # Áudios e imagens gerados
└── app/
    ├── server.py                # App FastAPI, /health
    ├── routes/webhook.py        # Webhook da Meta + máquina de estados do bot
    ├── services/                # whatsapp, openai, image, abuse_guard, memory
    ├── database/                # conexão, modelos, repositório
    ├── models/session.py        # Níveis de inglês
    └── utils/helpers.py
```

## Subir

```bash
cp .env.example .env        # preencha as credenciais (ver DOCUMENTACAO.md §4)
docker compose up -d --build
docker compose logs -f bot
curl -s localhost:8000/health
```

O compose usa a rede `evolution_default` e o volume `evolution_postgres_data` como `external: true` (já existem no servidor). O banco se chama `evolution` e o usuário `evo_user` por razões históricas.

O webhook é configurado no painel da Meta: callback `https://$PUBLIC_DOMAIN/webhook/whatsapp`, verify token `WHATSAPP_VERIFY_TOKEN`, campo `messages`.

## Fluxo do bot

```
new → waiting_name → waiting_level (botões A/B/C) → waiting_topic (lista) → chatting
```

Em `chatting`, um turno de texto gera 1 mensagem (correção + resposta) e um turno de áudio gera 3 (imagem de feedback, mensagem de voz e texto).

Aluno já cadastrado que volta depois do timeout não refaz o cadastro: continua no último tema e é cumprimentado pelo nome. O bot também guarda uma **memória de longo prazo** (fatos curtos sobre o aluno, extraídos pelo GPT quando a conversa termina) e usa nas conversas seguintes. Comandos do aluno: `/reset` refaz o cadastro, `/esquecer` apaga a memória.
