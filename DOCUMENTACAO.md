# English Teacher Bot — Documentação do código

> Retrato do projeto em **09/12/2026**: o que existe, como funciona, como operar e o que ainda precisa de atenção.

---

## 1. O que é

Um bot de WhatsApp que **ensina inglês conversando**. O aluno manda mensagens de texto ou áudio em inglês e o bot:

1. **Corrige** o que o aluno escreveu ou falou (erros, versão corrigida, dicas em português).
2. **Continua a conversa** sobre um tema escolhido, adaptando o vocabulário ao nível do aluno.
3. Nas respostas por **áudio**, também gera uma **imagem de feedback** com nota e responde **em áudio**.

Tudo fica salvo em PostgreSQL: alunos, conversas, mensagens, correções e progresso.

**Tecnologias:** Python 3.11 · FastAPI · Uvicorn · SQLAlchemy 2.0 (async) + asyncpg · OpenAI (GPT-4o-mini, Whisper, TTS) · Pillow · Evolution API v2 (gateway de WhatsApp) · Docker Compose.

---

## 2. Arquitetura

```
 Celular do aluno
       │  (WhatsApp)
       ▼
┌──────────────────┐   webhook (POST)                ┌────────────────────┐
│  Evolution API   │ ─────────────────────────────▶  │  english-bot       │
│  (evolution_api) │  http://english-bot:8000/       │  FastAPI :8000     │
│  :8080           │       webhook/messages          │                    │
│                  │ ◀─────────────────────────────  │  envia texto,      │
└────────┬─────────┘  REST: sendText, sendPoll,      │  áudio, imagem,    │
         │            sendMedia, sendWhatsAppAudio   │  enquete           │
         │                                           └───┬──────────┬─────┘
         │                                               │          │
         ▼                                               ▼          ▼
┌──────────────────────────────────────────┐      ┌──────────┐  ┌──────────┐
│ PostgreSQL 15 (postgres) — banco evolution│◀────│ SQLAlch. │  │ OpenAI   │
│  • tabelas da Evolution (Prisma)          │      └──────────┘  │ API      │
│  • tabelas do bot (users, messages…)      │                    └──────────┘
└──────────────────────────────────────────┘
         ▲
         │  pgAdmin (:5050) para inspecionar o banco
```

- A **Evolution API** mantém a sessão do WhatsApp. Cada mensagem recebida vira um POST no webhook do bot.
- O **bot** processa a mensagem e responde chamando a REST API da Evolution.
- A Evolution e o bot usam o **mesmo banco** `evolution`, com tabelas separadas: as da Evolution têm nomes em PascalCase (`Message`, `Instance`…) e as do bot em minúsculas (`messages`, `users`…).

---

## 3. Infraestrutura (Docker Compose)

Arquivo: `docker-compose.yml`. São 4 serviços na rede externa `evolution_default`:

| Serviço | Container | Imagem | Porta no host | Função |
|---|---|---|---|---|
| `bot` | `english-bot` | build do `Dockerfile` | `127.0.0.1:8000` | O bot (FastAPI) |
| `postgres` | `postgres` | `postgres:15` | `127.0.0.1:5432` | Banco de dados |
| `evolution_api` | `evolution_api` | `evoapicloud/evolution-api:latest` | `127.0.0.1:8080` | Gateway WhatsApp |
| `pgadmin` | `pgadmin` | `dpage/pgadmin4` | `127.0.0.1:5050` | Interface web do banco |

**Recursos externos.** A rede `evolution_default` e os volumes `evolution_postgres_data` (dados do banco) e `evolution_evolution_instances` (sessão do WhatsApp) são `external: true`. Eles já existem no servidor e não são criados pelo compose. Num servidor novo, seria preciso criá-los antes com `docker network create` e `docker volume create`.

**Todas as portas ficam presas em `127.0.0.1`**, ou seja, não são acessíveis pela internet. Para acessar o manager ou o pgAdmin do seu computador, use um túnel SSH (ver seção 9).

**Dockerfile:** `python:3.11-slim` com fontes DejaVu (usadas pela imagem de feedback), `libpq5` e `curl`. Instala `requirements.txt`, copia o código e roda `python main.py`. Tem um healthcheck em `GET /health` a cada 30s.

**Volumes do bot:** `./audio_cache` (imagens e áudios gerados) e `./assets` (somente leitura).

---

## 4. Configuração (variáveis de ambiente)

### `.env`, lido pelo bot (`config.py`) e pelo compose
| Variável | Uso |
|---|---|
| `OPENAI_API_KEY` | Chave da OpenAI (**obrigatória**) |
| `EVOLUTION_API_URL` | `http://evolution_api:8080` (nome interno do container) |
| `EVOLUTION_API_KEY` | Chave global da Evolution (tem que ser igual a `AUTHENTICATION_API_KEY` do `.env.evolution`) |
| `EVOLUTION_INSTANCE` | `english-teacher` |
| `DATABASE_URL` | `postgresql+asyncpg://evo_user:<senha>@postgres:5432/evolution` |
| `POSTGRES_PASSWORD` | Senha do Postgres. Só tem efeito na **primeira** criação do volume; depois disso a troca é feita com `ALTER USER` |
| `PGADMIN_EMAIL` / `PGADMIN_PASSWORD` | Login do pgAdmin |
| `SERVER_HOST` / `SERVER_PORT` | `0.0.0.0` / `8000` |
| `SESSION_TIMEOUT_MINUTES` | Opcional, padrão 60. Tempo sem mensagens até a conversa expirar |
| `NGROK_URL` | Legado, só usado pelo `setup_webhook.py` |

### `.env.evolution`, lido pela Evolution API
Configura o banco (`DATABASE_CONNECTION_URI`, que precisa ter a **mesma senha** do Postgres), a chave `AUTHENTICATION_API_KEY`, o cache local (sem Redis), o que é salvo no banco, o fuso `America/Sao_Paulo` e o `SERVER_URL`.

> ⚠️ **Ao trocar uma senha ou chave, troque nos dois arquivos** e recrie os containers com `docker compose up -d --force-recreate`. Um `restart` não relê o `.env`.

Os arquivos `.env*` são ignorados pelo git (`.gitignore`). `.env.example` é o modelo.

---

## 5. Fluxo da conversa (máquina de estados)

Cada aluno tem uma **conversa ativa**, guardada na tabela `conversations` com o campo `state`. O webhook decide o que fazer conforme esse estado:

```
 new ──▶ waiting_name ──▶ waiting_level ──▶ waiting_topic ──▶ chatting
                                                                 │
                     /reset, /reiniciar, /novo ──▶ ended + nova conversa (waiting_name)
```

| Estado | O bot faz | Espera do aluno |
|---|---|---|
| `new` | Manda as boas-vindas e conta +1 sessão no progresso | qualquer mensagem |
| `waiting_name` | Salva o nome e envia a **enquete de nível** | o nome |
| `waiting_level` | Salva o nível e envia a **enquete de tema** | voto na enquete, ou texto `A`/`B`/`C` |
| `waiting_topic` | Salva o tema e gera a **primeira mensagem** com o GPT | voto na enquete ou um tema digitado ("Outro") |
| `chatting` | Corrige e responde (ver abaixo) | texto ou áudio em inglês |

**Níveis:** A = Iniciante (A1-A2), B = Intermediário (B1-B2), C = Avançado (C1-C2).
**Temas da enquete:** Viagens e Culturas, Tecnologia e Inovação, Filmes e Séries, Esportes e Fitness, Música e Arte, Gastronomia, Negócios e Carreira, Outro.

**Quando uma conversa expira.** A conversa é considerada ativa se `state != 'ended'` e se a última atividade foi há menos de `SESSION_TIMEOUT_MINUTES` (60 min). Passado esse tempo, a próxima mensagem cria uma conversa nova e o fluxo **recomeça do início**, inclusive perguntando o nome de novo.

### Em `chatting`, quando o aluno manda **texto**
1. Salva a mensagem e incrementa o progresso.
2. `correct_text` → GPT devolve um JSON com `original`, `corrected`, `errors[]`, `tips[]` e `encouragement`.
3. Salva a correção (tabelas `corrections`, `correction_errors`, `correction_tips`).
4. Envia a correção formatada no WhatsApp (✗ ~errado~ → *certo*, regra, versão melhor, dicas). Se não houver erros, envia só um ✅.
5. Monta o histórico (últimas 30 mensagens) e gera a resposta da conversa com `chat_response`.
6. Envia a resposta em texto, em itálico.

### Em `chatting`, quando o aluno manda **áudio**
1. Envia "🔄 Um momento…".
2. Baixa o áudio (base64 pela Evolution, com fallback para a URL da mídia) e salva em `audio_cache/*.ogg`.
3. Transcreve com o **Whisper** (`language="en"`).
4. Salva e corrige a transcrição, igual ao fluxo de texto.
5. Gera a **imagem de feedback** (PNG) e envia.
6. Envia as dicas em texto.
7. Gera a resposta, converte em **áudio com TTS** (voz `nova`) e envia o áudio e o texto.

### Separação entre corrigir e conversar
São dois prompts diferentes, de propósito:
- **Prompt de conversa** (`_build_system_prompt`): adaptado ao nível, responde em inglês com 2 a 4 frases e uma pergunta. **Proibido corrigir gramática** ou mudar para português.
- **Prompt de correção** (`_build_correction_prompt`): corrige só o necessário, explica de forma curta, dá dicas **em português** e responde **apenas em JSON**.

---

## 6. Mapa dos arquivos

```
English-App/
├── main.py                  # Entrypoint: logging, cria o app, sobe o uvicorn
├── config.py                # Settings (pydantic) lidas do .env; cria audio_cache/ e assets/fonts/
├── requirements.txt         # Dependências Python
├── Dockerfile               # Imagem do bot
├── docker-compose.yml       # Stack completa (bot, postgres, evolution, pgadmin)
├── 001_schema.sql           # Schema canônico do banco do bot (aplicado manualmente)
├── setup_webhook.py         # Legado: registra o webhook usando NGROK_URL (NÃO usar mais)
├── README.md / CLAUDE.md    # Docs anteriores / guia para o Claude Code
├── DOCUMENTACAO.md          # Este arquivo
├── assets/fonts/            # Vazio, as fontes vêm do sistema (DejaVu)
├── audio_cache/             # Saída: .ogg recebidos, .mp3 gerados, .png de feedback
└── app/
    ├── server.py            # create_app(): FastAPI, CORS, lifespan (init/close do DB e do HTTP), /health e /
    ├── routes/
    │   └── webhook.py       # ★ O coração do bot: recebe o webhook e executa a máquina de estados
    ├── database/
    │   ├── connection.py    # Engine async, pool, get_db() (commit/rollback automático)
    │   ├── models.py        # Modelos SQLAlchemy (espelham o 001_schema.sql)
    │   └── repository.py    # UserRepository: o único ponto que mexe no banco
    ├── services/
    │   ├── openai_service.py    # GPT (chat/correção/primeira msg), Whisper, TTS
    │   ├── whatsapp_service.py  # Cliente HTTP da Evolution API
    │   ├── image_service.py     # Gera a imagem de feedback com Pillow
    │   └── session_manager.py   # LEGADO, não é usado
    ├── models/
    │   └── session.py       # Enums ConversationState e EnglishLevel (usados); Session/ChatMessage (legado)
    └── utils/
        └── helpers.py       # generate_id, clean_text, is_valid_level, setup_logging
```

Arquivos `*.bak` e `.env.broken-*`, `.env.pre-docker-compose`, `.env.bak-*` são **backups manuais**, não código.

### Detalhes por módulo

**`app/routes/webhook.py`**
- `POST /webhook/messages`: aceita só o evento `messages.upsert`. Ignora mensagens do próprio bot (`fromMe`) e a criação de enquetes.
- Descobre o telefone pelo `remoteJid` ou, em contatos com `@lid`, pelo `senderPn`.
- `_extract_text`: lê `conversation` e `extendedTextMessage`.
- `_extract_poll_response`: reconhece os vários formatos de voto que a Evolution já usou (`pollUpdateMessage`, `pollResponseMessage` e `body`).
- Os textos que o bot manda em português ficam no dicionário `MESSAGES`.
- Se der qualquer exceção, registra o traceback e manda "😅 Ops! Algo deu errado" para o aluno.

**`app/services/openai_service.py`**: todas as chamadas usam `gpt-4o-mini`.
| Função | Modelo | Parâmetros |
|---|---|---|
| `chat_response` | gpt-4o-mini | temp 0.8, até 300 tokens |
| `generate_first_message` | gpt-4o-mini | temp 0.8, até 300 tokens |
| `correct_text` | gpt-4o-mini | temp 0.3, até 500 tokens; se o JSON vier inválido, usa um fallback |
| `transcribe_audio` | whisper-1 | tenta converter com `ffmpeg` para 16kHz mono e, se falhar, usa o `.ogg` original |
| `text_to_speech` | tts-1 | voz `nova`, mp3 |

**`app/services/whatsapp_service.py`**: um `httpx.AsyncClient` reutilizado, com timeout de 30s. Funções: `send_text`, `send_audio` (base64), `send_image` (base64 via `sendMedia`), `send_poll` (enquete com 1 escolha), `get_media_base64` e `download_media`. As funções de envio devolvem `True`/`False` e não lançam exceção.

**`app/services/image_service.py`**: gera uma imagem vertical de 1080×1920 ou mais, no estilo iOS, com fundo pêssego e cartões "glass":
- Anel de **score**, calculado como a % de palavras sem erro, desenhado com supersampling de 6× para ficar nítido.
- Cartão "O que você disse", com os erros destacados **por frase** (por exemplo, "has went" fica destacado como um bloco só).
- Cartão "Versão corrigida", com as correções destacadas.
- Cartão "Detalhes" (até 5 erros: errado → certo), que só aparece quando há erros.
- Mensagem de encorajamento.
- Desconfia da saída da OpenAI: limita textos a 1000 caracteres e corta palavras longas com "…".

**`app/database/repository.py` (`UserRepository`)**
- Usuários: `get_or_create_user`, `update_user`.
- Conversas: `get_active_conversation`, `create_conversation`, `get_or_create_conversation`, `update_conversation`, `end_conversation`.
- Mensagens: `add_message` (também atualiza o `updated_at` da conversa), `get_conversation_messages`, `messages_to_openai_format`.
- Correções: `save_correction`, que grava a correção, os erros e as dicas.
- Progresso: `increment_progress`, que soma sessões, mensagens, áudios e erros.

---

## 7. Banco de dados (tabelas do bot)

Definido em `001_schema.sql`, que é aplicado manualmente porque não há ferramenta de migração. Usa as extensões `uuid-ossp` e `pgcrypto`, e um trigger `fn_update_timestamp` atualiza o `updated_at`.

| Tabela | Colunas principais | Para quê |
|---|---|---|
| `users` | phone, name, english_level, preferred_topic, is_active | Um registro por aluno (telefone único) |
| `user_progress` | total_sessions, total_messages, total_audio_messages, total_errors_found, total_errors_fixed, streak_days, last_practice_at | Estatísticas do aluno |
| `conversations` | user_id, state, topic, english_level, started_at, ended_at, updated_at | Sessões de conversa e estado do fluxo |
| `messages` | conversation_id, role (user/assistant), content, message_type (text/audio/image), audio_transcription | Histórico |
| `corrections` | message_id, original_text, corrected_text, encouragement | Uma correção por mensagem do aluno |
| `correction_errors` | correction_id, wrong_text, right_text, rule | Erros individuais |
| `correction_tips` | correction_id, tip_text | Dicas |
| `learning_paths`, `lessons`, `user_lessons` | — | **Ainda não usadas**, preparadas para um currículo estruturado |

**Volume atual:** 4 usuários, 42 conversas, 145 mensagens e 62 correções.

Ainda não são preenchidos pelo código: `total_errors_fixed`, `streak_days` e `is_active`.

---

## 8. Endpoints HTTP do bot

| Método | Rota | Descrição |
|---|---|---|
| `POST` | `/webhook/messages` | Recebe os eventos da Evolution API |
| `GET` | `/health` | `{"status":"online","database":"connected"}` |
| `GET` | `/` | Nome e versão |
| `GET` | `/docs` | Swagger automático do FastAPI |

---

## 9. Como operar

```bash
cd /opt/English-App

# Subir / atualizar tudo (rebuild do bot se o código mudou)
docker compose up -d --build

# Status e logs
docker compose ps
docker compose logs -f bot
docker compose logs -f evolution_api

# Recarregar o .env depois de trocar senhas ou chaves
docker compose up -d --force-recreate

# Saúde
curl localhost:8000/health
curl localhost:8080/

# Estado do WhatsApp
curl -H "apikey: $EVOLUTION_API_KEY" localhost:8080/instance/connectionState/english-teacher

# Entrar no banco
docker exec -it postgres psql -U evo_user -d evolution
```

**Acessar o manager da Evolution ou o pgAdmin do seu computador** (as portas não estão abertas na internet):
```bash
ssh -L 8080:localhost:8080 -L 5050:localhost:5050 root@88.99.186.23
# depois abra http://localhost:8080/manager  e  http://localhost:5050
```

**Se o WhatsApp desconectar** (`state: "close"`): abra o manager pelo túnel, entre na instância `english-teacher`, clique em *Get QR Code* e escaneie **na hora** (cada QR dura cerca de 40s, e depois de uns 8 a Evolution faz logout).

**Webhook:** deve estar em `http://english-bot:8000/webhook/messages`. **Não rode o `setup_webhook.py`**, porque ele troca o webhook para a URL do ngrok.

**Comandos do aluno no WhatsApp:** `/reset`, `/reiniciar` ou `/novo` recomeçam o cadastro.

---

## 10. Segurança: estado atual

Ajustes feitos em 09/12/2026, depois de encontrar varredura vinda da internet e credenciais vazadas:

- ✅ Todas as portas (8000, 8080, 5432, 5050) publicadas só em `127.0.0.1`. Atenção: o Docker ignora o UFW, então o que protege as portas é o bind em `127.0.0.1`, não o firewall.
- ✅ Webhook trocado para a rede interna (`english-bot:8000`).
- ✅ Senha do Postgres, chave da Evolution e senha do pgAdmin trocadas por valores aleatórios.
- ✅ Chave da OpenAI substituída. A anterior foi revogada porque vazou no GitHub, no arquivo `.env.save` do commit `83499e2`.
- ✅ Remote do GitHub (que tinha um token embutido na URL) removido.

**Pendências:**
- 🔲 Gerar **outra** chave da OpenAI, porque a atual foi colada em um chat.
- 🔲 Ao criar o novo repositório: deixá-lo **privado**, conectar por SSH ou `gh auth`, e considerar limpar o commit `83499e2` do histórico.
- 🔲 O webhook não exige autenticação. Hoje isso não é problema porque a porta 8000 não está exposta, mas é algo a lembrar se ela for aberta algum dia.
- 🔲 SSH: o root só entra com chave (ok), mas `PasswordAuthentication yes` vale para os outros usuários.

---

## 11. Problemas conhecidos e melhorias sugeridas

Encontrados na leitura do código. Nenhum deles impede o bot de funcionar hoje.

| # | Onde | Problema | Impacto |
|---|---|---|---|
| 1 | `webhook.py` (texto e áudio) | A mensagem do aluno é salva no banco **antes** de montar o histórico, e o `chat_response` a acrescenta de novo, então o GPT recebe a última mensagem **duplicada** | Gasta mais tokens e pode deixar respostas estranhas |
| 2 | `repository.get_active_conversation` + `_handle_new` | Depois de 60 min sem mensagens, a próxima mensagem **refaz todo o cadastro** (nome, nível, tema), mesmo para um aluno já conhecido | Experiência repetitiva |
| 3 | `Dockerfile` | O **`ffmpeg` não está instalado** na imagem, então a conversão sempre falha e o `.ogg` original vai para o Whisper | Funciona (o Whisper aceita ogg), mas gera um aviso a cada áudio |
| 4 | `openai_service.transcribe_audio` | `subprocess.run` é síncrono e **trava o event loop** por até 30s | Outras mensagens esperam |
| 5 | `server.py` `/health` | Responde `"database":"connected"` **fixo**, sem testar o banco | O healthcheck não detecta queda do banco |
| 6 | `audio_cache/` | Arquivos gerados **nunca são apagados** (hoje são 127 arquivos, 13 MB) | O disco cresce sem limite |
| 7 | `webhook.py` | Todo o processamento (GPT, Whisper, TTS, imagem) acontece **dentro da requisição** do webhook | Áudios longos podem estourar o timeout da Evolution, que pode reenviar o evento |
| 8 | `openai_service.correct_text` | Não usa `response_format={"type":"json_object"}`, e o fallback tem dicas em inglês, embora o prompt peça português | O JSON pode falhar com mais frequência |
| 9 | `helpers.setup_logging` / `main.py` | Os logs de acesso estão desligados (`uvicorn.access` em WARNING) e o `bot.log` fica dentro do container, sendo perdido a cada recriação | Fica difícil investigar incidentes |
| 10 | `config.py` | O `database_url` padrão tem uma senha fixa no código (`SenhaForte123`) | Só é usado se faltar no `.env`, mas é melhor remover |
| 11 | `server.py` | CORS `allow_origins=["*"]` com `allow_credentials=True` | Desnecessário, já que não há painel web |
| 12 | Versões | O banner mostra v1.0.0 e o FastAPI mostra v2.0.0 | Cosmético |
| 13 | Código morto | `session_manager.py`, `Session`/`ChatMessage` em `session.py`, `setup_webhook.py`, tabelas de lições | Confusão para quem lê o código |
| 14 | `evolution_api` | A imagem usa a tag `:latest`, então uma atualização pode quebrar algo sem aviso | Fixar uma versão (hoje roda a 2.3.7) |

**Não há testes automatizados, linter nem CI.** A forma de validar mudanças é subir a stack e conversar com o bot.

---

## 12. Mudanças locais ainda não commitadas

- `app/services/image_service.py`: ajustes na imagem de feedback (cerca de 150 linhas alteradas, feitas antes desta sessão).
- `docker-compose.yml`: portas presas em `127.0.0.1`.
- `DOCUMENTACAO.md` e `CLAUDE.md`: arquivos novos.
