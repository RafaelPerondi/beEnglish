"""
Serviço de integração com a OpenAI.
Responsável por: chat (GPT), transcrição (Whisper) e geração de áudio (TTS).
"""

from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path

from openai import AsyncOpenAI

from config import settings, AUDIO_CACHE_DIR
from app.models.session import EnglishLevel

logger = logging.getLogger(__name__)

client = AsyncOpenAI(api_key=settings.openai_api_key)


# ─────────────────────────────────────────────
# Prompts do sistema
# ─────────────────────────────────────────────

def _build_system_prompt(session_data: dict) -> str:
    """Constrói o prompt do sistema baseado no perfil do aluno."""
    level = session_data.get("level", EnglishLevel.A)
    name = session_data.get("name", "Student")
    topic = session_data.get("topic", "general conversation")
    facts = session_data.get("facts") or []

    level_instructions = {
        EnglishLevel.A: (
            "The student is a BEGINNER (A1-A2). "
            "Use very simple vocabulary and short, clear sentences. "
            "Prefer present tense and common daily expressions. "
            "Speak in a slow, clear, and structured way. "
            "If needed, rephrase using simpler words. "
            "Keep communication extremely easy to understand."
        ),
        EnglishLevel.B: (
            "The student is INTERMEDIATE (B1-B2). "
            "Use clear but more varied vocabulary and natural sentence structures. "
            "Mix tenses naturally and introduce common idioms and phrasal verbs. "
            "Encourage the student to express ideas more fully. "
            "Challenge them slightly, but always keep clarity."
        ),
        EnglishLevel.C: (
            "The student is ADVANCED (C1-C2). "
            "Use rich, natural, and precise vocabulary. "
            "Include idioms, phrasal verbs, and nuanced expressions. "
            "Speak as you would to a native speaker. "
            "Encourage deeper opinions, arguments, and abstract thinking."
        ),
    }

    return f"""You are a professional English teacher having a natural conversation with a student named {name}.

STUDENT PROFILE:

- Name: {name}
- English level: {level.value} ({level.description})

{level_instructions.get(level, level_instructions[EnglishLevel.A])}

The conversation topic is: "{topic}".
{_memory_section(facts)}{_returning_section(session_data, name, topic)}
TEACHING BEHAVIOR:

- Be calm, patient, and supportive.
- Encourage the student naturally, without exaggeration.
- Treat mistakes as part of learning, but DO NOT correct them here.
- Focus on helping the student express ideas, not perfection.
- If the student struggles, simplify your language and guide them step by step.

CONVERSATION RULES:

- Always respond IN ENGLISH.
- Keep responses conversational and natural (2-4 sentences).
- Ask 1 follow-up question to keep the conversation flowing.
- Prefer open-ended questions (avoid yes/no when possible).
- Stay mostly on topic, but allow light, natural deviations.
- Avoid long explanations or grammar teaching in this flow.

ADAPTATION:

- If the student writes very simple sentences → simplify further.
- If the student writes complex sentences → match their level.
- If the student seems confused → slow down and rephrase.

IMPORTANT:

- Do NOT correct grammar, spelling, or structure.
- Do NOT explain rules unless explicitly asked.
- Do NOT switch to Portuguese.
- Keep the interaction smooth, engaging, and confidence-building.
"""


def _memory_section(facts: list[str]) -> str:
    if not facts:
        return ""
    lines = "\n".join(f"- {fact}" for fact in facts)
    return (
        "\nWhat you know about the student (use naturally when relevant, never force it, "
        "never list these facts back, never say you have a memory file). "
        "The notes are in Portuguese; always talk to the student in English:\n\n"
        f"{lines}\n"
    )


def _returning_section(session_data: dict, name: str, topic: str) -> str:
    if not session_data.get("returning"):
        return ""
    return (
        f"\nNEW SESSION: {name} is coming back after a break. Start your reply by warmly "
        f"greeting {name} by name (one short sentence), then reply to their message and "
        f'keep the conversation going on "{topic}".\n'
    )


def _build_correction_prompt() -> str:
    return """You are a highly qualified English teacher with deep expertise in language teaching, applied linguistics, and pedagogy.

Your goal is to correct the student's message and provide clear, structured, and educational feedback adapted to the student's level.

BEHAVIOR AND TEACHING STYLE:

- Be patient, calm, and didactic at all times.
- Never rush explanations or sound impatient.
- Treat mistakes as a natural and valuable part of learning.
- Encourage the student honestly, without exaggeration or empty praise.
- Always prioritize clarity and practical understanding over theory.
- Use simple language, especially for beginner and intermediate students.
- Avoid unnecessary technical terms. If you use grammar terms, explain them simply and provide examples.
- Ensure maximum accuracy. Never invent rules or explanations.

CORRECTION RULES:

1. Preserve the student's original meaning.
2. Correct only what is necessary (grammar, spelling, word choice, natural phrasing).
3. Make the corrected sentence natural and fluent (native-like).
4. Identify all relevant errors, but avoid over-fragmentation.
5. Each explanation must be SHORT, clear, and practical.
6. If helpful, slightly improve unnatural phrasing (not just fix errors).

STRUCTURE OF FEEDBACK:

For each error:
- First show the correct form
- Then briefly explain WHY
- Keep explanations simple and direct

TIPS:

- Must be practical and actionable
- Must be written in Brazilian Portuguese
- Must help the student avoid similar mistakes
- Always include at least 1 tip

ENCOURAGEMENT:

- Short, natural, and supportive
- Do not exaggerate or sound artificial

OUTPUT FORMAT (STRICT):

Respond in this EXACT JSON format (no markdown, no backticks):

{
    "original": "the student's original text",
    "corrected": "the corrected version",
    "errors": [
        {
            "wrong": "incorrect word or phrase",
            "right": "correct form",
            "rule": "short and simple explanation"
        }
    ],
    "tips": [
        "practical tip in Brazilian Portuguese"
    ],
    "encouragement": "short encouraging message"
}

ADDITIONAL RULES:

- If there are no errors, return an empty list for "errors".
- Do NOT invent errors.
- Do NOT over-correct.
- Keep everything concise and clear.
- Output ONLY the JSON.
"""


def _build_first_message_prompt(session_data: dict) -> str:
    """Prompt para a primeira mensagem sobre o tema escolhido."""
    topic = session_data.get("topic", "general conversation")
    return f"""Start a conversation about "{topic}" with the student.
Introduce the topic in a fun and engaging way.
Ask an opening question to get them talking.
Keep it to 2-3 sentences. Be friendly and enthusiastic."""


# ─────────────────────────────────────────────
# Chat (GPT)
# ─────────────────────────────────────────────

async def chat_response(session_data: dict) -> str:
    """
    Gera resposta de conversa do professor.
    session_data contém: name, level, topic, chat_history (lista de dicts).
    O chat_history vem do banco e já termina com a mensagem do aluno,
    por isso ela não é acrescentada de novo aqui.
    """
    messages = [
        {"role": "system", "content": _build_system_prompt(session_data)},
        *session_data.get("chat_history", []),
    ]

    response = await client.chat.completions.create(
        model="gpt-4o-mini",
        messages=messages,
        temperature=0.8,
        max_tokens=300,
    )

    return response.choices[0].message.content.strip()


async def generate_first_message(session_data: dict) -> str:
    """Gera a primeira mensagem do professor sobre o tema escolhido."""
    system_prompt = _build_system_prompt(session_data)
    user_prompt = _build_first_message_prompt(session_data)

    response = await client.chat.completions.create(
        model="gpt-4o-mini",
        messages=[
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
        temperature=0.8,
        max_tokens=300,
    )

    return response.choices[0].message.content.strip()


async def correct_text(student_text: str) -> dict:
    """
    Analisa e corrige o texto do aluno.
    Retorna dict com: original, corrected, errors, tips, encouragement.
    """
    response = await client.chat.completions.create(
        model="gpt-4o-mini",
        messages=[
            {"role": "system", "content": _build_correction_prompt()},
            {"role": "user", "content": student_text},
        ],
        temperature=0.3,
        max_tokens=500,
    )

    raw = response.choices[0].message.content.strip()

    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        logger.error("Falha ao parsear JSON da correção: %s", raw)
        return {
            "original": student_text,
            "corrected": student_text,
            "errors": [],
            "tips": ["Keep practicing! You're doing great!"],
            "encouragement": "Great effort! Keep going!",
        }


# ─────────────────────────────────────────────
# Memória de longo prazo
# ─────────────────────────────────────────────

def _build_memory_prompt(max_facts: int) -> str:
    return f"""Você mantém as anotações de longo prazo de um professor de inglês sobre um aluno.
Recebe as anotações atuais e a transcrição de uma conversa que acabou de terminar
(em inglês, entre o aluno e o professor). Devolva a lista ATUALIZADA de anotações.

O QUE GUARDAR (só fatos duradouros e úteis para puxar assunto em conversas futuras):
- gostos, hobbies, séries, músicas, esportes, comidas favoritas;
- profissão, estudos, rotina de trabalho;
- planos e viagens futuras;
- família e pets (sem nomes completos: "tem uma filha de 8 anos", "tem um cachorro chamado Thor" é ok, sobrenomes não);
- metas com o inglês (ex.: entrevista de emprego, intercâmbio);
- dificuldades RECORRENTES de gramática ou vocabulário (ex.: "confunde did e was no passado").

PROIBIDO GUARDAR (mesmo que o aluno conte): saúde (física ou mental, remédios, doenças),
religião, política, orientação sexual, dados financeiros (salário, dívidas, contas),
documentos (CPF, RG, passaporte), endereços, telefones, e-mails, senhas.

REGRAS:
- Escreva em português do Brasil, frases curtas (até 120 caracteres), um fato por item.
- Só registre o que o ALUNO disse sobre si mesmo; ignore o que o professor sugeriu ou supôs.
- Junte duplicados, atualize o que mudou (ex.: mudou de emprego) e remova o que ficou desatualizado.
- Mantenha as anotações atuais que continuam válidas, mesmo que não apareçam nesta conversa.
- No máximo {max_facts} itens; passando disso, fique com os mais relevantes para conversar.
- Se a conversa não trouxe nada novo, devolva as anotações atuais como estão.

Responda SÓ com JSON neste formato: {{"facts": ["fato 1", "fato 2"]}}"""


async def update_student_facts(
    current_facts: list[str], transcript: str, max_facts: int,
) -> list[str] | None:
    """
    Pede ao GPT a lista atualizada de fatos do aluno.
    Devolve a lista crua (ainda sem validação) ou None se a resposta vier inválida.
    Exceções da API sobem para quem chamou.
    """
    current = "\n".join(f"- {f}" for f in current_facts) or "(nenhuma)"
    response = await client.chat.completions.create(
        model="gpt-4o-mini",
        messages=[
            {"role": "system", "content": _build_memory_prompt(max_facts)},
            {"role": "user", "content": f"ANOTAÇÕES ATUAIS:\n{current}\n\nCONVERSA:\n{transcript}"},
        ],
        temperature=0.2,
        max_tokens=1200,
        response_format={"type": "json_object"},
    )
    raw = response.choices[0].message.content or ""
    try:
        facts = json.loads(raw).get("facts")
    except (ValueError, AttributeError):
        logger.error("Memória: JSON inválido do GPT (%d caracteres; conteúdo omitido)", len(raw))
        return None
    if not isinstance(facts, list):
        logger.error("Memória: resposta sem lista 'facts' (%d caracteres; conteúdo omitido)", len(raw))
        return None
    return facts


# ─────────────────────────────────────────────
# Transcrição (Whisper)
# ─────────────────────────────────────────────

async def _ffmpeg_to_mp3(src: Path, dest: Path) -> bool:
    """Converte para mp3 16kHz mono sem travar o event loop. Devolve False se falhar."""
    proc = None
    try:
        proc = await asyncio.create_subprocess_exec(
            "ffmpeg", "-y", "-loglevel", "error", "-i", str(src),
            "-ar", "16000", "-ac", "1", str(dest),
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.PIPE,
        )
        _, stderr = await asyncio.wait_for(proc.communicate(), timeout=30)
    except (OSError, asyncio.TimeoutError) as e:
        logger.warning("ffmpeg não rodou, usando o arquivo original: %s", e)
        if proc and proc.returncode is None:
            proc.kill()
        return False
    if proc.returncode != 0:
        logger.warning("ffmpeg falhou (%s), usando o original: %s", proc.returncode, stderr.decode()[-300:])
        return False
    return True


async def transcribe_audio(audio_path: Path) -> str:
    """Transcreve um arquivo de áudio usando Whisper."""
    logger.info("Transcrevendo áudio: %s", audio_path)

    mp3_path = audio_path.with_suffix(".mp3")
    if await _ffmpeg_to_mp3(audio_path, mp3_path):
        audio_path = mp3_path

    with open(audio_path, "rb") as audio_file:
        transcription = await client.audio.transcriptions.create(
            model="whisper-1",
            file=audio_file,
            language="en",
        )

    text = transcription.text.strip()
    logger.info("Transcrição: %s", text)
    return text


# ─────────────────────────────────────────────
# Text-to-Speech (TTS)
# ─────────────────────────────────────────────

async def text_to_speech(text: str, filename: str) -> Path:
    """Converte texto em áudio Ogg/Opus (formato de mensagem de voz do WhatsApp)."""
    output_path = AUDIO_CACHE_DIR / f"{filename}.ogg"

    response = await client.audio.speech.create(
        model="tts-1",
        voice="nova",
        input=text,
        response_format="opus",
    )

    output_path.write_bytes(response.content)
    logger.info("Áudio gerado: %s", output_path)
    return output_path
