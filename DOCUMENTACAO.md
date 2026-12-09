# English Teacher Bot — Documentação do código

**v2.1.0 — 09/12/2026:** migração para WhatsApp Cloud API, anti-spam, alertas ao admin e limpeza.

> Retrato do projeto em **09/12/2026**, depois da migração da Evolution API para a **WhatsApp Cloud API oficial da Meta** e da limpeza dos restos da Evolution (código, Docker e banco).

---

## 1. O que é

Um bot de WhatsApp que **ensina inglês conversando**. O aluno manda mensagens de texto ou áudio em inglês e o bot:

1. **Corrige** o que o aluno escreveu ou falou (erros, versão corrigida, dicas em português).
2. **Continua a conversa** sobre um tema escolhido, adaptando o vocabulário ao nível do aluno.
3. Nas respostas por **áudio**, também gera uma **imagem de feedback** com nota e responde **com uma mensagem de voz**.

Tudo fica salvo em PostgreSQL: alunos, conversas, mensagens, correções e progresso.

**Tecnologias:** Python 3.11 · FastAPI · Uvicorn · SQLAlchemy 2.0 (async) + asyncpg · OpenAI (GPT-4o-mini, Whisper, TTS) · Pillow · **WhatsApp Cloud API (Graph API, chamada direto com httpx, sem SDK)** · Caddy (HTTPS) · Docker Compose.

**Número do bot:** +55 47 8481-9781 (`WHATSAPP_PHONE_NUMBER_ID=1428015647071607`, WABA `1191918779880425`).

---

## 2. Arquitetura

```
 Celular do aluno
       │  (WhatsApp)
       ▼
┌────────────────────────┐   POST https://englishteacherbot.duckdns.org/webhook/whatsapp
│  Meta / WhatsApp       │ ──────────────────────────────┐   (assinado com X-Hub-Signature-256)
│  Cloud API             │                               ▼
│  graph.facebook.com    │                      ┌──────────────────┐
│                        │                      │  caddy :80/:443  │  HTTPS automático (Let's Encrypt)
│                        │                      │  só /webhook/    │  qualquer outra rota → 404
│                        │                      │  whatsapp*       │
│                        │                      └────────┬─────────┘
│                        │                               │ http://english-bot:8000 (rede interna)
│                        │                               ▼
│                        │  POST /{phone_id}/messages ┌──────────────────┐
│                        │ ◀───────────────────────── │  english-bot     │
│                        │  POST /{phone_id}/media    │  FastAPI :8000   │──▶ OpenAI API
│                        │  GET  /{media_id}          │  (127.0.0.1)     │
└────────────────────────┘  (Bearer WHATSAPP_TOKEN)   └────────┬─────────┘
                                                               ▼
                                         ┌──────────────────────────────────────┐
                                         │ PostgreSQL 15 (postgres), banco      │
                                         │ evolution: só as 10 tabelas do bot    │
                                         │ (users, messages, corrections…)       │
                                         │                                       │
                                         └──────────────────────────────────────┘
                                                  ▲  pgAdmin (127.0.0.1:5050)
```

- A **Meta** entrega cada evento com um POST no webhook público. O **Caddy** termina o TLS e só deixa passar `/webhook/whatsapp*`.
- O bot **valida a assinatura**, responde **200 na hora** e processa a mensagem em **background**.
- As respostas saem por chamadas REST à Graph API (`https://graph.facebook.com/v25.0/...`) com o token Bearer.
- O banco continua se chamando `evolution` e o usuário `evo_user` (é o mesmo volume de antes); os nomes são históricos e ficam como estão. As tabelas da Evolution foram apagadas em 09/12/2026 (ver §12).

---

## 3. Infraestrutura (Docker Compose)

Arquivo: `docker-compose.yml`. São 4 serviços na rede externa `evolution_default`:

| Serviço | Container | Imagem | Porta no host | Função |
|---|---|---|---|---|
| `bot` | `english-bot` | build do `Dockerfile` | `127.0.0.1:8000` | O bot (FastAPI) |
| `postgres` | `postgres` | `postgres:15` | `127.0.0.1:5432` | Banco de dados |
| `pgadmin` | `pgadmin` | `dpage/pgadmin4` | `127.0.0.1:5050` | Interface web do banco |
| `caddy` | `caddy` | `caddy:2` | **`0.0.0.0:80` e `0.0.0.0:443`** | HTTPS público, só para o webhook |

**Caddy.** O `Caddyfile` usa `{$PUBLIC_DOMAIN}`, que vem do `.env`. O certificado é emitido e renovado sozinho, e fica no volume `caddy_data`. Só `/webhook/whatsapp*` é encaminhado para `english-bot:8000`. Qualquer outra rota, incluindo `/health` e `/docs`, responde **404** para a internet. HTTP (porta 80) redireciona para HTTPS.

**Recursos externos.** A rede `evolution_default` e o volume `evolution_postgres_data` (dados do banco) são `external: true`: já existem no servidor e não são criados pelo compose. Os volumes `caddy_data` e `caddy_config` são criados pelo compose.

**Evolution API (removida).** O serviço saiu do compose e, em 09/12/2026, saíram também o volume `evolution_evolution_instances`, as imagens Docker da Evolution, o `.env.evolution` e a pasta `/opt/evolution` (backup em `/opt/backups-english-app/2026-12-09/`).

**Dockerfile:** `python:3.11-slim` com fontes DejaVu (para a imagem de feedback), `libpq5`, `curl` e **`ffmpeg`**. Healthcheck em `GET /health` a cada 30s. O `.dockerignore` exclui `.env` e `.env.*`, então nenhum segredo fica gravado na imagem. As variáveis entram pelo `env_file` do compose.

**Volume do bot:** `./audio_cache` (áudios recebidos, voz gerada e imagens). São temporários: cada turno de áudio apaga os seus arquivos ao terminar (mesmo com erro), e ao iniciar o bot apaga o que tiver mais de 1 dia.

---

## 4. Configuração (variáveis de ambiente)

### `.env`, lido pelo bot (`config.py`) e pelo compose
| Variável | Uso |
|---|---|
| `OPENAI_API_KEY` | Chave da OpenAI (**obrigatória**) |
| `WHATSAPP_TOKEN` | Token de acesso da Graph API (Bearer). **Segredo** (**obrigatória**) |
| `WHATSAPP_APP_SECRET` | App Secret do app na Meta, usado para validar `X-Hub-Signature-256`. **Segredo** (**obrigatória**) |
| `WHATSAPP_VERIFY_TOKEN` | Token aleatório (`openssl rand -hex 32`) que também é colado no painel da Meta para verificar o webhook (**obrigatória**) |
| `WHATSAPP_PHONE_NUMBER_ID` | `1428015647071607` (**obrigatória**) |
| `WHATSAPP_WABA_ID` | `1191918779880425`. O código não lê; fica no `.env` para consultas manuais à API (ex.: custos) |
| `WHATSAPP_API_VERSION` | `v25.0` |
| `PUBLIC_DOMAIN` | `englishteacherbot.duckdns.org`, usado só pelo Caddy (o bot não lê) |
| `DATABASE_URL` | `postgresql+asyncpg://evo_user:<senha>@postgres:5432/evolution` (**obrigatória**, não tem mais senha padrão no código) |
| `POSTGRES_PASSWORD` | Senha do Postgres. Só tem efeito na **primeira** criação do volume; depois a troca é feita com `ALTER USER` |
| `PGADMIN_EMAIL` / `PGADMIN_PASSWORD` | Login do pgAdmin |
| `SERVER_HOST` / `SERVER_PORT` | `0.0.0.0` / `8000` |
| `SESSION_TIMEOUT_MINUTES` | Opcional, padrão 60. Tempo sem mensagens até a conversa expirar |
| `MEMORY_MAX_FACTS` | Opcional, padrão 30. Máximo de fatos guardados por aluno na memória de longo prazo (§5.1) |
| `RATE_LIMIT_PER_MINUTE` / `RATE_LIMIT_PER_DAY` | Opcionais, padrão 6 / 150. Mensagens processadas por número (janela deslizante de 60 s / 24 h). Ver §10.1 |
| `LOOP_BURST_COUNT` / `LOOP_BURST_SECONDS` | Opcionais, padrão 5 / 2. N mensagens seguidas com menos de X s entre elas → bloqueio |
| `LOOP_REPEAT_COUNT` / `LOOP_REPEAT_MINUTES` | Opcionais, padrão 4 / 10. Mesmo texto N vezes seguidas em X min → bloqueio |
| `BLOCK_HOURS` | Opcional, padrão 24. Duração de cada bloqueio temporário |
| `LOOP_PERMANENT_AFTER` | Opcional, padrão 3. A partir do N-ésimo bloqueio do mesmo número, o bloqueio é permanente |
| `MAX_OUTBOUND_PER_MONTH` | Opcional, padrão 1000. Teto global de envios bem-sucedidos por mês (America/Sao_Paulo). Atingido, o bot para de responder **todos** até o dia 1 do mês seguinte |
| `ADMIN_PHONE` | Opcional. wa_id do admin (só dígitos, com DDI, como a Meta envia; hoje `554796962810`). Recebe alertas de número novo, de bloqueio e de teto. Vazio = sem alertas |

Removidas: `EVOLUTION_API_URL`, `EVOLUTION_API_KEY`, `EVOLUTION_INSTANCE` e `NGROK_URL`.

> ⚠️ Depois de mudar o `.env`, recrie os containers com `docker compose up -d --force-recreate bot caddy`. Um `restart` não relê o `.env`.

Os arquivos `.env*` são ignorados pelo git (`.gitignore`) e pelo build (`.dockerignore`). `.env.example` é o modelo, sem valores reais. Para conferir se uma variável existe sem mostrar o valor: `grep -c '^WHATSAPP_TOKEN=' .env`.

---

## 5. Fluxo da conversa (máquina de estados)

Cada aluno tem uma **conversa ativa**, guardada na tabela `conversations` com o campo `state`. O processamento em background decide o que fazer conforme esse estado:

```
 new ──▶ waiting_name ──▶ waiting_level ──▶ waiting_topic ──▶ chatting
                                                                 │
                     /reset, /reiniciar, /novo ──▶ ended + nova conversa (waiting_name)
                     timeout (aluno já cadastrado) ──▶ ended + nova conversa direto em chatting
```

| Estado | O bot faz | Espera do aluno |
|---|---|---|
| `new` | Manda as boas-vindas e conta +1 sessão no progresso | qualquer mensagem |
| `waiting_name` | Salva o nome e envia os **botões de nível** (a saudação vai no corpo da mesma mensagem) | o nome |
| `waiting_level` | Salva o nível e envia a **lista de temas** | botão `level_A`/`level_B`/`level_C`, ou texto `A`/`B`/`C` |
| `waiting_topic` | Salva o tema e manda, numa mensagem só, o aviso de início e a **primeira pergunta** do GPT | linha da lista (`topic_...`) ou um tema digitado. "Outro" (`topic_other`) pede o tema por texto |
| `chatting` | Corrige e responde (ver abaixo) | texto ou áudio em inglês |

**Níveis (botões):** `level_A` = A - Iniciante (A1-A2), `level_B` = B - Intermediário (B1-B2), `level_C` = C - Avançado (C1-C2).
**Temas (lista):** `topic_travel` Viagens e Culturas, `topic_tech` Tecnologia e Inovação, `topic_movies` Filmes e Séries, `topic_sports` Esportes e Fitness, `topic_music` Música e Arte, `topic_food` Gastronomia, `topic_business` Negócios e Carreira, `topic_other` Outro.

**Tipos de mensagem aceitos:** `text`, `audio` e `interactive` (`button_reply` e `list_reply`). Uma `reaction` (emoji numa mensagem do bot) é ignorada sem resposta. Qualquer outro tipo (imagem, figurinha, vídeo, localização…) recebe uma resposta curta pedindo texto ou áudio em inglês.

**Toda mensagem recebida** é marcada como lida com o indicador "digitando…" (`mark_as_read`, que não é cobrado) enquanto o bot processa.

**Quando uma conversa expira.** A conversa é ativa se `state != 'ended'` e a última atividade foi há menos de `SESSION_TIMEOUT_MINUTES` (60 min). Uma varredura a cada 5 min (`memory_service`) marca como `ended` as que passaram do tempo e extrai a memória delas (§5.1). Na próxima mensagem do aluno nasce uma conversa nova:
- **Aluno já cadastrado** (nome, nível e tema salvos em `users`): a conversa nova já começa em `chatting`, no último tema (`users.preferred_topic`) e nível, e conta +1 sessão. A mensagem do aluno é tratada como um turno normal (correção + resposta, sem mensagem extra), e a resposta do GPT começa cumprimentando o aluno pelo nome. O sinal é a conversa ainda não ter mensagem do professor.
- **Cadastro incompleto:** recomeça do início (`new`).

`/reset` continua refazendo o cadastro (e não apaga a memória).

### 5.1 Memória de longo prazo (`app/services/memory_service.py`, tabela `student_memory`)

O bot guarda fatos curtos sobre o aluno e usa nas conversas seguintes (ex.: no dia 1 o aluno conta que gosta de Monster High; no dia 10, num assunto relacionado, o professor puxa isso naturalmente).

- **Quando extrai:** quando uma conversa termina, seja por timeout (varredura ou, se ela ainda não rodou, a criação da conversa nova), por `/reset` ou por qualquer criação de conversa nova. A troca para `ended` é um `UPDATE ... WHERE state <> 'ended' RETURNING`, então cada conversa é extraída uma vez só. A extração roda em background, depois do commit, e não atrasa a resposta. Conversa sem mensagem do aluno (só cadastro) não gera chamada à OpenAI.
- **Como:** `openai_service.update_student_facts` manda ao `gpt-4o-mini` (JSON mode, temp 0.2) as anotações atuais + a transcrição (até 200 mensagens, 500 caracteres cada) e recebe `{"facts": [...]}` com a lista **atualizada**: só fatos duradouros (gostos, hobbies, profissão, planos, família sem nomes completos, metas com o inglês, dificuldades recorrentes de gramática), em português, curtos, sem duplicados, no máximo `MEMORY_MAX_FACTS`. O prompt proíbe saúde, religião, política, orientação sexual, dados financeiros, documentos, endereços e senhas.
- **Validação (`clean_facts`):** só strings, espaços normalizados, corte em 150 caracteres, sem duplicados (ignorando maiúsculas), no máximo `MEMORY_MAX_FACTS`, e uma rede de segurança que descarta fatos com e-mail, sequência longa de dígitos (CPF, telefone, conta) ou "senha".
- **Gravação:** substitui a lista inteira numa transação, com a linha do aluno travada (`SELECT ... FOR UPDATE`). Se a memória mudou enquanto o GPT respondia (ex.: `/esquecer` no meio), o resultado é descartado.
- **Falhas:** exceção da API, JSON inválido ou lista vazia quando já havia fatos → mantém os fatos antigos e só registra no log.
- **Logs (INFO):** cada extração termina com `Memória de user_id=…: aluno tem N fato(s)`, e o desfecho aparece antes: `atualizada`, `sem fatos novos`, `descartada` (mudou no meio) ou o aviso de falha. **O conteúdo dos fatos nunca vai para o log**: nem a resposta crua do GPT quando o JSON vem inválido, nem os parâmetros SQL quando o banco dá erro (só o tipo do erro).
- **Uso:** `_build_system_prompt` inclui o nome e o nível do aluno e, se houver fatos, a seção *"What you know about the student (use naturally when relevant, never force it, never list these facts back, never say you have a memory file)"*. A primeira pergunta do tema também já recebe os fatos.
- **`/esquecer` ou `/forget`:** apaga todos os fatos e confirma em português (1 mensagem). Se o aluno estiver cadastrado, a conversa aberta é encerrada **sem** extração (senão o que ele acabou de dizer voltaria) e uma nova começa no mesmo tema; a próxima resposta cumprimenta pelo nome. No meio do cadastro, o cadastro continua de onde estava.

Para ver a memória de um aluno:
```bash
docker exec -it postgres psql -U evo_user -d evolution -c "SELECT u.phone, m.fact FROM student_memory m JOIN users u ON u.id = m.user_id ORDER BY u.phone, m.created_at;"
```

### Em `chatting`, quando o aluno manda **texto** → **1 mensagem**
1. Salva a mensagem e incrementa o progresso.
2. `correct_text` → GPT devolve um JSON com `original`, `corrected`, `errors[]`, `tips[]` e `encouragement`.
3. Salva a correção (tabelas `corrections`, `correction_errors`, `correction_tips`).
4. Monta o histórico (últimas 30 mensagens, que já terminam com a mensagem do aluno) e gera a resposta com `chat_response`.
5. Envia **uma única mensagem**: a correção formatada (✗ ~errado~ → *certo*, regra, versão melhor, dicas), uma linha separadora `━━━━━━━━━━━━` e a resposta da conversa em itálico. Sem erros, a correção vira só um ✅.

### Em `chatting`, quando o aluno manda **áudio** → **3 mensagens**
1. "Digitando…" via `mark_as_read` (no lugar da antiga mensagem "🔄 Um momento…").
2. Baixa o áudio pela Graph API (`GET /{media_id}` → url → `GET` da url com Bearer) para `audio_cache/*.ogg`.
3. Converte para mp3 16kHz mono com `ffmpeg` (assíncrono) e transcreve com o **Whisper** (`language="en"`).
4. Salva e corrige a transcrição, igual ao fluxo de texto.
5. Envia a **imagem de feedback** com as **dicas na legenda** (até 1024 caracteres).
6. Gera a resposta, converte em **voz** com TTS (`opus` → `.ogg`) e envia como **mensagem de voz** (`"voice": true`).
7. Envia o texto da resposta.
8. Num `finally`, apaga os arquivos do turno (`{id}.ogg`, `{id}.mp3`, `{id}.png`, `{id}_reply.ogg`), mesmo se algo falhou no meio.

### Mensagens enviadas por turno

| Turno | Antes (Evolution) | Agora (Cloud API) |
|---|---|---|
| Texto | 2 (correção + resposta) | **1** |
| Áudio | 5 ("um momento" + imagem + dicas + áudio + texto) | **3** (imagem com dicas + voz + texto) |
| Nome → nível | 2 (texto + enquete) | 1 (botões) |
| Nível → tema | 2 (texto + enquete) | 1 (lista) |
| Tema → início | 2 (aviso + primeira pergunta) | 1 |

### Custo das mensagens
**Desde 1º/10/2026, a Meta cobra também as mensagens de serviço** (as respostas que o bot envia dentro da janela de 24h aberta pelo aluno), **por mensagem entregue**, com **franquia de 1.000 mensagens grátis por número por mês**. Por isso o bot agrupa o conteúdo no menor número possível de mensagens. `mark_as_read` e o indicador "digitando…" não são mensagens e não são cobrados. Os valores e o consumo aparecem no painel da Meta (WhatsApp Manager → Insights/Faturamento).

### Separação entre corrigir e conversar
São dois prompts diferentes, de propósito:
- **Prompt de conversa** (`_build_system_prompt`): adaptado ao nível, com o perfil do aluno (nome, nível) e a memória de longo prazo (§5.1); responde em inglês com 2 a 4 frases e uma pergunta. **Proibido corrigir gramática** ou mudar para português.
- **Prompt de correção** (`_build_correction_prompt`): corrige só o necessário, explica de forma curta, dá dicas **em português** e responde **apenas em JSON**.

---

## 6. Mapa dos arquivos

```
English-App/
├── main.py                  # Entrypoint: logging, cria o app, sobe o uvicorn
├── config.py                # Settings (pydantic) lidas do .env; cria audio_cache/
├── requirements.txt         # Dependências Python
├── Dockerfile               # Imagem do bot (com ffmpeg)
├── docker-compose.yml       # Stack: bot, postgres, pgadmin, caddy
├── Caddyfile                # HTTPS público: só /webhook/whatsapp*, o resto é 404
├── 001_schema.sql           # Schema canônico do banco do bot (aplicado manualmente)
├── scripts/
│   └── unblock.py           # Desbloqueio manual / listagem de números bloqueados pelo anti-spam
├── README.md / CLAUDE.md    # Visão geral rápida / guia para o Claude Code
├── DOCUMENTACAO.md          # Este arquivo
├── audio_cache/             # Saída: .ogg recebidos, .mp3 convertidos, .ogg de voz, .png de feedback
└── app/
    ├── server.py            # create_app(): FastAPI, lifespan, /health (SELECT 1) e /
    ├── routes/
    │   └── webhook.py       # ★ GET/POST /webhook/whatsapp, assinatura, dedup, background, máquina de estados
    ├── database/
    │   ├── connection.py    # Engine async, pool, get_db() (commit/rollback automático)
    │   ├── models.py        # Modelos SQLAlchemy (espelham o 001_schema.sql)
    │   └── repository.py    # UserRepository: o único ponto que mexe no banco
    ├── services/
    │   ├── openai_service.py    # GPT (chat/correção/primeira msg), Whisper, TTS (opus)
    │   ├── whatsapp_service.py  # Cliente da WhatsApp Cloud API (Graph API via httpx)
    │   ├── abuse_guard.py       # Anti-spam: bloqueio, bot em loop, limite por número, teto mensal
    │   ├── memory_service.py    # Memória de longo prazo: extração, /esquecer, varredura de conversas expiradas
    │   └── image_service.py     # Gera a imagem de feedback com Pillow
    ├── models/
    │   └── session.py       # Enum EnglishLevel
    └── utils/
        └── helpers.py       # generate_id, clean_text, is_valid_level, limpeza do audio_cache, setup_logging
```

Removidos na migração: `setup_webhook.py` (registrava o webhook da Evolution via ngrok), `app/services/session_manager.py` e as classes `Session`/`ChatMessage` (sessões em memória, substituídas pelo banco há tempos).

Os backups manuais antigos (`*.bak`, `.env.broken-*`, `.env.bak-*`, `.env.pre-docker-compose`, `.env.evolution*`, `*.log`) saíram da pasta e estão em `/opt/backups-english-app/2026-12-09/arquivos-removidos/`.

### Detalhes por módulo

**`app/routes/webhook.py`**
- `GET /webhook/whatsapp`: se `hub.mode == "subscribe"` e `hub.verify_token` bate com `WHATSAPP_VERIFY_TOKEN` (comparação com `hmac.compare_digest`), devolve `hub.challenge` em texto puro. Caso contrário, **403**.
- `POST /webhook/whatsapp`:
  1. Lê o **corpo bruto** e calcula HMAC-SHA256 com `WHATSAPP_APP_SECRET`. Compara com `X-Hub-Signature-256` (`sha256=<hex>`) usando `hmac.compare_digest`. Se for inválida ou estiver ausente, **403**.
  2. Percorre `entry[].changes[].value.messages[]`. `statuses` (enviado/entregue/lido) é ignorado.
  3. **Deduplicação** por `wamid`: um dict em memória guarda os ids vistos por 1h. Se a Meta reenviar o evento, ele é descartado.
  4. Cria uma `asyncio.Task` por mensagem (a referência fica num `set` até ela terminar) e responde **200** na hora.
- `_handle_incoming`: primeiro passa pelo **anti-spam** (`abuse_guard.allow_incoming`, ver §10.1); se for barrado, retorna sem fazer nada (nem confirmação de leitura). Depois marca como lida com "digitando…", trata `/reset` e `/esquecer`, filtra tipos não suportados e chama a máquina de estados. Se der exceção, registra o traceback e manda "😅 Ops! Algo deu errado".
- Telefone: o campo `from` (`wa_id`) é usado como está, tanto para salvar quanto para responder.
- Os textos em português ficam no dicionário `MESSAGES`, e as opções em `LEVEL_BUTTONS` e `TOPICS`.

**`app/services/whatsapp_service.py`**: um `httpx.AsyncClient` reutilizado (timeout 30s). Todas as funções devolvem `True`/`False`, **nunca lançam exceção** e registram no log o corpo de erro da Meta. Todo envio cobrável (texto, botões, lista, imagem, áudio) reserva uma vaga no teto mensal antes de chamar a Meta; se o teto foi atingido, devolve `False` sem enviar. `mark_as_read` não conta.

| Função | Endpoint | Limites aplicados (corta com "…") |
|---|---|---|
| `send_text(to, text)` | `POST /{phone_id}/messages` | 4096 caracteres |
| `send_buttons(to, body, [(id, título)])` | idem, `interactive.button` | até 3 botões, título até 20 |
| `send_list(to, body, rótulo, [(id, título, descrição)])` | idem, `interactive.list` | até 10 linhas, título até 24, descrição até 72 |
| `send_image(to, path, caption=None)` | `POST /{phone_id}/media` (multipart) + envio por id | legenda até 1024 |
| `send_audio(to, path, voice=True)` | upload + envio com `"voice": true` | `.ogg` opus |
| `mark_as_read(message_id, typing=True)` | `status: read` + `typing_indicator` | — |
| `download_media(media_id, dest)` | `GET /{media_id}` → `GET url` (Bearer) | — |

**`app/services/openai_service.py`**: todas as chamadas de texto usam `gpt-4o-mini`.
| Função | Modelo | Parâmetros |
|---|---|---|
| `chat_response(session_data)` | gpt-4o-mini | temp 0.8, até 300 tokens. Usa o histórico do banco, que já termina com a mensagem do aluno |
| `generate_first_message` | gpt-4o-mini | temp 0.8, até 300 tokens |
| `correct_text` | gpt-4o-mini | temp 0.3, até 500 tokens; se o JSON vier inválido, usa um fallback |
| `update_student_facts` | gpt-4o-mini | temp 0.2, até 1200 tokens, `response_format=json_object`; devolve a lista de fatos ou `None` (§5.1) |
| `transcribe_audio` | whisper-1 | converte com `ffmpeg` (`asyncio.create_subprocess_exec`, timeout 30s) para mp3 16kHz mono; se falhar, usa o `.ogg` original |
| `text_to_speech` | tts-1 | voz `nova`, `response_format="opus"`, salva `.ogg` |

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
- Anti-spam: `get_block`, `block_is_active`, `block_number` (reincidente → permanente), `unblock_number`, `get_outbound_count`, `increment_outbound` (upsert atômico).

---

## 7. Banco de dados (tabelas do bot)

Definido em `001_schema.sql`, que é aplicado manualmente porque não há ferramenta de migração. Os ids usam `gen_random_uuid()`, nativo do Postgres desde a 13 (a extensão `pgcrypto` continua instalada no banco de produção, mas o schema não depende mais dela), e um trigger `fn_update_timestamp` atualiza o `updated_at`. Em 09/12/2026 o arquivo foi conferido contra `pg_dump --schema-only` do banco de produção e bate (fora os `COMMENT`, que só existem no arquivo). O fim do arquivo tem INSERTs de teste (aluna fictícia `5547999990001`): não rode ele inteiro no banco de produção.

| Tabela | Colunas principais | Para quê |
|---|---|---|
| `users` | phone, name, english_level, preferred_topic, is_active | Um registro por aluno (telefone único) |
| `user_progress` | total_sessions, total_messages, total_audio_messages, total_errors_found, total_errors_fixed, streak_days, last_practice_at | Estatísticas do aluno |
| `conversations` | user_id, state, topic, english_level, started_at, ended_at, updated_at | Sessões de conversa e estado do fluxo |
| `messages` | conversation_id, role (user/assistant), content, message_type (text/audio/image), audio_transcription | Histórico |
| `corrections` | message_id, original_text, corrected_text, encouragement | Uma correção por mensagem do aluno |
| `correction_errors` | correction_id, wrong_text, right_text, rule | Erros individuais |
| `correction_tips` | correction_id, tip_text | Dicas |
| `blocked_numbers` | phone (PK), reason, blocked_at, blocked_until (NULL = permanente), times_blocked | Números ignorados pelo anti-spam. A linha fica como histórico depois de vencer/desbloquear, e `times_blocked` conta os bloqueios (§10.1) |
| `daily_outbound` | day (PK, data de America/Sao_Paulo), count, alert_sent | Envios bem-sucedidos por dia; o teto mensal é a soma das linhas do mês, e sobrevive a restart. `alert_sent` na linha do dia 1 garante 1 alerta de teto por mês |
| `student_memory` | user_id (FK, `ON DELETE CASCADE`), fact (1 a 150 caracteres), created_at, updated_at | Memória de longo prazo do aluno (§5.1). A lista é substituída inteira a cada extração; a ordem segue `created_at` |

**Formato do telefone.** `users.phone` guarda só dígitos, no mesmo formato do `wa_id` da Cloud API (ex.: `554796962810`). Os 4 alunos vindos da Evolution já estavam assim (sem `@s.whatsapp.net`), então **não foi preciso UPDATE**. Atenção: alguns números brasileiros antigos ficam registrados no WhatsApp **sem o 9º dígito** (12 dígitos). O bot usa o `wa_id` como a Meta envia. Se um aluno antigo aparecer como aluno novo, compare o `from` do log com o `phone` salvo.

Usuário novo (criado em `get_or_create_user`, que marca `repo.created_new_user`) gera alerta ao admin, ver §10.1.

Ainda não são preenchidos pelo código: `total_errors_fixed`, `streak_days` e `is_active`.

---

## 8. Endpoints HTTP do bot

| Método | Rota | Público (via Caddy)? | Descrição |
|---|---|---|---|
| `GET` | `/webhook/whatsapp` | ✅ | Verificação do webhook (`hub.challenge`) |
| `POST` | `/webhook/whatsapp` | ✅ | Eventos da Meta (assinados) |
| `GET` | `/health` | ❌ só `localhost:8000` | Faz `SELECT 1` no banco: `200 {"status":"online","database":"connected"}` ou `503 {"status":"degraded","database":"unavailable"}` |
| `GET` | `/` | ❌ | Nome e versão |
| `GET` | `/docs` | ❌ | Swagger automático do FastAPI |

**URL de callback (painel da Meta):** `https://englishteacherbot.duckdns.org/webhook/whatsapp`

---

## 9. Como operar

```bash
cd /opt/English-App

# Subir / atualizar tudo (rebuild do bot se o código mudou)
docker compose up -d --build

# Status e logs
docker compose ps
docker compose logs -f bot            # mensagens recebidas, envios, erros da Meta
docker compose logs -f caddy          # certificado e acessos HTTPS

# Recarregar o .env depois de trocar tokens ou senhas
docker compose up -d --force-recreate bot caddy

# Saúde (local)
curl localhost:8000/health

# Verificação do webhook pela internet (sem imprimir o token)
VT=$(grep '^WHATSAPP_VERIFY_TOKEN=' .env | cut -d= -f2-)
curl "https://englishteacherbot.duckdns.org/webhook/whatsapp?hub.mode=subscribe&hub.verify_token=$VT&hub.challenge=123"   # → 123

# Entrar no banco
docker exec -it postgres psql -U evo_user -d evolution
```

**Configuração no painel da Meta** (developers.facebook.com → seu app → WhatsApp → Configuração):
1. Webhook → *Editar*: URL de callback `https://englishteacherbot.duckdns.org/webhook/whatsapp` e o `WHATSAPP_VERIFY_TOKEN` do `.env` → *Verificar e salvar*.
2. Campos do webhook → *Gerenciar* → assinar **`messages`**.
3. Ativar a assinatura do app na WABA (toggle "Assinar webhooks"). Para conferir: `GET /v25.0/1191918779880425/subscribed_apps` deve listar o app.

**Testar um POST assinado sem expor o secret:**
```bash
SEC=$(grep '^WHATSAPP_APP_SECRET=' .env | cut -d= -f2-)
P='{"entry":[{"changes":[{"value":{"statuses":[{"id":"wamid.X","status":"delivered"}]}}]}]}'
SIG=$(printf '%s' "$P" | openssl dgst -sha256 -hmac "$SEC" -r | cut -d' ' -f1)
curl -X POST -H "X-Hub-Signature-256: sha256=$SIG" --data-binary "$P" https://englishteacherbot.duckdns.org/webhook/whatsapp   # → 200
```

**Acessar o pgAdmin do seu computador** (a porta não está aberta na internet):
```bash
ssh -L 5050:localhost:5050 root@88.99.186.23
# depois abra http://localhost:5050
```

**Se o token expirar** (erros `401` / `code 190` no log do bot): gere um token novo (de preferência um token **permanente** de usuário de sistema no Business Manager), troque `WHATSAPP_TOKEN` no `.env` e rode `docker compose up -d --force-recreate bot`.

**Comandos do aluno no WhatsApp:** `/reset`, `/reiniciar` ou `/novo` recomeçam o cadastro (a memória fica). `/esquecer` ou `/forget` apagam a memória de longo prazo.

---

## 10. Segurança: estado atual

- ✅ **Só o webhook é público.** O Caddy expõe as portas 80 e 443 e encaminha apenas `/webhook/whatsapp*`. Todo o resto responde 404. Bot, Postgres e pgAdmin continuam presos em `127.0.0.1` (lembrete: o Docker ignora o UFW, então o que protege as portas é o bind em `127.0.0.1`).
- ✅ **HTTPS automático** com Let's Encrypt (Caddy). HTTP redireciona para HTTPS.
- ✅ **Assinatura obrigatória:** todo POST é validado com HMAC-SHA256 do corpo bruto + `WHATSAPP_APP_SECRET` (`hmac.compare_digest`). Sem assinatura válida, 403.
- ✅ **Verify token** aleatório de 256 bits, comparado em tempo constante.
- ✅ **Segredos** (`WHATSAPP_TOKEN`, `WHATSAPP_APP_SECRET`) só no `.env` (permissão 600, ignorado pelo git **e** pelo build da imagem). Nunca vão para o log.
- ✅ Senha padrão fixa removida do `config.py`. `DATABASE_URL` agora é obrigatória.
- ✅ Evolution API desligada: não existe mais sessão de WhatsApp não oficial nem manager na porta 8080.
- ✅ Ajustes anteriores (09/12/2026): senhas e chaves trocadas, chave da OpenAI revogada depois de vazar no commit `83499e2`, remote do GitHub com token removido.

- ✅ **Anti-spam** (09/12/2026): bloqueio de bots em loop, limite por número e teto global de envios (hoje mensal, 1.000/mês). Detalhes em §10.1.

**Pendências:**
- 🔲 Gerar **outra** chave da OpenAI, porque a atual foi colada em um chat.
- 🔲 O `WHATSAPP_TOKEN` e o `WHATSAPP_APP_SECRET` também foram colados em um chat. Considere gerar um token permanente novo (usuário de sistema) e redefinir o App Secret no painel, depois atualizar o `.env`.
- 🔲 Ao criar o novo repositório: deixá-lo **privado**, conectar por SSH ou `gh auth`, e considerar limpar o commit `83499e2` do histórico.
- 🔲 SSH: o root só entra com chave (ok), mas `PasswordAuthentication yes` vale para os outros usuários.
- ✅ Restos da Evolution apagados (09/12/2026): `.env.evolution`, volume, imagens e tabelas. Ver §12.

### 10.1 Anti-spam (`app/services/abuse_guard.py`)

Mensagem recebida é grátis, mas cada resposta é cobrada pela Meta (depois de 1.000/mês) e cada mensagem processada gasta OpenAI. **Regra de ouro: quem abusa é ignorado em silêncio** — sem resposta, sem chamada à OpenAI e sem confirmação de leitura.

Verificações, nesta ordem, logo depois da deduplicação por `wamid` (início de `_handle_incoming`):

| # | Verificação | Regra (padrões) | O que acontece | Log |
|---|---|---|---|---|
| 1 | **Número bloqueado** | linha vigente em `blocked_numbers` | ignora | DEBUG |
| 2 | **Bot em loop** | 5 mensagens seguidas com < 2 s entre elas, **ou** o mesmo texto 4× seguidas em 10 min | bloqueia por 24 h; do 3º bloqueio do mesmo número em diante (`LOOP_PERMANENT_AFTER`), **permanente** | WARNING com número e motivo + alerta ao admin |
| 3 | **Limite por número** | 6/minuto e 150/dia (janela deslizante; só mensagens processadas contam) | ignora | WARNING uma vez por janela, não a cada mensagem |
| 4 | **Teto mensal global** | 1.000 envios bem-sucedidos/mês | o bot não responde ninguém nem chama a OpenAI até o dia 1 do mês seguinte (America/Sao_Paulo). O teto também é checado a cada envio, então um turno em andamento para no meio | ERROR `TETO MENSAL ATINGIDO` uma única vez por mês (por processo) + alerta ao admin (1 por mês, mesmo com restart) |

Detalhes:
- Contadores por número e o cache de bloqueio ficam **em memória** (um restart zera os contadores por número, o que é aceitável). Bloqueios e o contador global ficam no banco.
- O bot reconsulta `blocked_numbers` a cada 60 s para números em cache, então um desbloqueio manual vale em até 1 minuto, sem restart.
- O contador global conta texto, botões, lista, imagem e áudio aceitos pela Meta. `mark_as_read` não conta. Um envio que falha devolve a vaga. Turno de texto = 1 envio, turno de áudio = 3 (ver §5).
- **Alertas ao admin** (`ADMIN_PHONE`): 1 texto por bloqueio (com motivo, validade e o comando para desbloquear), 1 por mês quando o teto é atingido e 1 por **número novo**: quando um telefone que ainda não existe em `users` manda a primeira mensagem (e ela passa pelo anti-spam), o admin recebe `📱 O número +<telefone> mandou mensagem para você.` — sem limite nem filtro, exceto quando o número novo é o próprio `ADMIN_PHONE`. O alerta sai depois do commit, então só avisa de usuários realmente salvos (se o processamento falhar, a próxima mensagem do número avisa de novo). Esses envios usam `send_text(..., billable=False)`: não contam para o teto e não são barrados por ele. A Meta só entrega texto livre se o admin mandou mensagem para o bot nas últimas 24 h; fora disso ela recusa (erro 131047) e o bot só registra um WARNING `Alerta ao admin ... não enviado`. Para garantir os alertas, mande qualquer mensagem ao bot uma vez por dia (ou crie um template aprovado no futuro).
- Meta e OpenAI só são chamadas depois que a mensagem passa pelas 4 verificações. Mensagens ignoradas não geram nem o log `Mensagem recebida`.

**Ver bloqueados**
```bash
docker compose exec bot python scripts/unblock.py --list
# ou direto no banco:
docker exec -it postgres psql -U evo_user -d evolution -c \
  "SELECT phone, reason, blocked_at, blocked_until FROM blocked_numbers ORDER BY blocked_at DESC;"
# bloqueios e tetos nos logs:
docker compose logs bot | grep -E "BLOQUEADO|mensagens/minuto|mensagens/dia|TETO MENSAL"
```

**Desbloquear**
```bash
docker compose exec bot python scripts/unblock.py 5547999990001           # mantém histórico: a contagem de bloqueios continua
docker compose exec bot python scripts/unblock.py 5547999990001 --forget  # apaga histórico: zera a contagem
```
O telefone é o `wa_id`, como aparece no log (só dígitos).

**Ver o contador de envios**
```bash
# por dia:
docker exec -it postgres psql -U evo_user -d evolution -c "SELECT * FROM daily_outbound ORDER BY day DESC LIMIT 7;"
# total do mês (o que vale para o teto):
docker exec -it postgres psql -U evo_user -d evolution -c "SELECT date_trunc('month', day)::date AS mes, sum(count) FROM daily_outbound GROUP BY 1 ORDER BY 1 DESC;"
```
Para liberar o bot depois de atingir o teto antes do dia 1: aumente `MAX_OUTBOUND_PER_MONTH` no `.env` e recrie o container (o contador do mês é mantido).

**Mudar os limites:** edite as variáveis de §4 no `.env` (`RATE_LIMIT_PER_MINUTE`, `RATE_LIMIT_PER_DAY`, `LOOP_*`, `BLOCK_HOURS`, `MAX_OUTBOUND_PER_MONTH`, `ADMIN_PHONE`) e rode `docker compose up -d --force-recreate bot` (`restart` não relê o `.env`). Recriar o container zera os contadores por número em memória, mas não os bloqueios nem o contador do mês.

**Como foi testado (09/12/2026):** app em processo contra um banco temporário (`english_test`, apagado depois), com POSTs assinados com o `WHATSAPP_APP_SECRET`, número fictício `0000000000xx` e Meta/OpenAI substituídas por mocks (nenhuma mensagem real enviada). Resultados: 10 mensagens em 23 s → da 7ª em diante, nenhuma chamada à Meta nem à OpenAI; 5 mensagens com 0,3 s de intervalo → bloqueio de 24 h; mesmo texto 4× → bloqueio; desbloqueio via script + nova rajada → bloqueio permanente; com `MAX_OUTBOUND_PER_DAY=2` (só por variável de ambiente do teste) o 3º envio foi barrado, o ERROR apareceu uma vez e o teto continuou valendo depois de simular um restart. Ajustes do mesmo dia: 3 bloqueios seguidos do mesmo número → 24 h, 24 h, permanente, com 1 alerta ao admin (fictício) por bloqueio; alerta de teto enviado 1 vez mesmo após restart, sem contar para o teto; alerta recusado pela Meta (131047 simulado) só gerou WARNING. Alerta de número novo: 1ª mensagem de um número novo → 1 alerta; 2ª e 3ª → nenhum; 1ª mensagem do próprio admin → nenhum; alertas fora do contador de envios.

---

## 11. Problemas conhecidos e melhorias sugeridas

| # | Onde | Problema | Status |
|---|---|---|---|
| 1 | `webhook.py` / `openai_service.chat_response` | A mensagem do aluno ia **duplicada** para o GPT (salva no banco antes do histórico e acrescentada de novo) | ✅ **Resolvido**: `chat_response(session_data)` usa só o histórico do banco |
| 2 | `repository.get_active_conversation` + `_handle_new` | Depois de 60 min sem mensagens, a próxima mensagem refazia todo o cadastro, mesmo para um aluno já conhecido | ✅ **Resolvido**: aluno cadastrado volta direto em `chatting`, no último tema, cumprimentado pelo nome (§5) |
| 3 | `Dockerfile` | O `ffmpeg` não estava instalado na imagem | ✅ **Resolvido** |
| 4 | `openai_service.transcribe_audio` | `subprocess.run` síncrono travava o event loop | ✅ **Resolvido** (`asyncio.create_subprocess_exec`) |
| 5 | `server.py` `/health` | Respondia `"connected"` fixo | ✅ **Resolvido** (`SELECT 1` real, 503 se falhar) |
| 6 | `audio_cache/` | Arquivos gerados nunca eram apagados | ✅ Resolvido: apagados no fim do turno + limpeza de >1 dia no startup |
| 7 | `webhook.py` | Processamento dentro da requisição do webhook | ✅ **Resolvido** (200 imediato + background + dedup por wamid) |
| 8 | `openai_service.correct_text` | Não usa `response_format={"type":"json_object"}`, e o fallback tem dicas em inglês | 🔲 Aberto |
| 9 | `helpers.setup_logging` / `main.py` | Logs de acesso desligados e `bot.log` perdido a cada recriação do container | ✅ **Resolvido**: o `bot.log` saiu, os logs ficam só no `docker compose logs` |
| 10 | `config.py` | Senha fixa no `database_url` padrão | ✅ **Resolvido** |
| 11 | `server.py` | CORS `allow_origins=["*"]` com `allow_credentials=True` | ✅ **Resolvido**: middleware CORS removido |
| 12 | Versões | O banner mostrava v1.0.0 e o FastAPI v2.0.0 | ✅ Resolvido: tudo em v2.1.0 |
| 13 | Código morto | `session_manager.py`, `Session`/`ChatMessage`, `setup_webhook.py`, `ConversationState`, `sanitize_phone`, imports sem uso, tabelas de lições | ✅ **Resolvido** (09/12/2026) |
| 14 | `evolution_api` | Imagem `:latest` | ✅ N/A (serviço removido) |

Limitações novas, conscientes:
- A deduplicação, as tasks em background e os contadores do anti-spam por número ficam **em memória**: se o container reiniciar no meio de um processamento, aquela mensagem se perde (a Meta já recebeu 200 e não reenvia). Isso é aceitável com 1 worker.
- O "digitando…" da Meta some depois de ~25s ou quando sai a resposta. Áudios longos podem ficar um tempo sem indicador.

**Não há testes automatizados, linter nem CI.** Para validar mudanças, suba a stack, rode os testes de `curl` da seção 9 e converse com o bot.

---

## 12. Histórico da migração para a Cloud API (09/12/2026)

- Commit `f2bbe34` na `main` com o estado anterior (ajustes da imagem, portas em `127.0.0.1`, docs). Branch `cloud-api` criada a partir dele.
- `.env`: entraram as variáveis `WHATSAPP_*` e `PUBLIC_DOMAIN`. Saíram as da Evolution e o `NGROK_URL`. Backup do `.env` anterior em `.env.bak-pre-cloudapi`.
- Testes feitos depois do deploy: verificação GET → `123`; token errado → 403; POST sem assinatura ou com assinatura errada → 403; POST assinado → 200 (com `statuses` e com `reaction`, e o reenvio do mesmo wamid foi deduplicado); rota qualquer → 404; `http://` → 308 para `https://`; `/health` local → `connected`. Pela Graph API: token válido (`GET /{phone_id}` → `platform_type: CLOUD_API`), upload de mídia ok, TTS gerado em ogg/opus.

## 13. Limpeza dos restos da Evolution (09/12/2026)

Backup antes de tudo em `/opt/backups-english-app/2026-12-09/`: `banco.sql` (pg_dump completo, com as tabelas da Evolution), `english-app.tar.gz` (pasta inteira, com os `.env`), `arquivos-removidos/` e `opt-evolution/`.

- **Git:** a `main` em disco tinha voltado para a versão Evolution. A branch `cloud-api` foi recriada a partir de `9eb8bac` (código idêntico ao que roda no container) e mesclada na `main`.
- **Pasta:** saíram `venv/`, `__pycache__/`, `assets/` (e a montagem no compose), os backups `.env.*`/`*.bak`/`*.log` e os arquivos de `audio_cache/` com mais de 7 dias.
- **Código morto:** `ConversationState`, `EnglishLevel.cefr`, `sanitize_phone`, o `FileHandler("bot.log")`, a busca de fontes em `assets/fonts`, o middleware CORS, `ASSETS_DIR`/`FONTS_DIR`/`bot_language`/`whatsapp_waba_id`/`public_domain` do `config.py` e imports sem uso. Do `requirements.txt` saíram `python-multipart`, `python-dotenv` e `pydantic` (os dois últimos continuam instalados como dependência).
- **Docker:** volume `evolution_evolution_instances` e imagens `evoapicloud/evolution-api` e `atendai/evolution-*` removidos; `/opt/evolution` foi para o backup.
- **Banco:** `DROP` nas 37 tabelas da Evolution (PascalCase + `_prisma_migrations`), nos 7 tipos enum dela e nas tabelas vazias `learning_paths`, `lessons` e `user_lessons`. Ficaram as 9 tabelas do bot; o banco caiu de 31 MB para 9 MB. (Depois entrou a 10ª, `student_memory`, ver §5.1.)
