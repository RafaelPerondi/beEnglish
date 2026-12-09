"""
Repositório de dados — substitui o SessionManager em memória.

Todas as operações de banco ficam aqui. O resto do código
chama este módulo em vez de acessar SQLAlchemy diretamente.

Uso:
    from app.database.repository import UserRepository

    async with get_db() as db:
        repo = UserRepository(db)
        user = await repo.get_or_create_user("5547999990001")
        conv = await repo.get_or_create_conversation(user)
        await repo.add_message(conv.id, "user", "Hello!")
"""

from __future__ import annotations

import logging
import uuid
from datetime import date, datetime, timedelta, timezone

from sqlalchemy import delete, func, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.database.models import (
    BlockedNumber,
    DailyOutbound,
    Conversation,
    Correction,
    CorrectionError,
    CorrectionTip,
    Message,
    StudentMemory,
    User,
    UserProgress,
)
from config import settings

logger = logging.getLogger(__name__)


class UserRepository:
    """Operações de banco para o fluxo principal do bot."""

    def __init__(self, db: AsyncSession):
        self.db = db
        self.created_new_user = False  # True se get_or_create_user criou o usuário nesta sessão
        self.created_new_conversation = False  # True se get_or_create_conversation criou uma conversa
        # Conversas encerradas nesta sessão que ainda precisam da extração de memória.
        # O webhook agenda a extração depois do commit (memory_service.schedule_extraction).
        self.ended_conversations: list[uuid.UUID] = []

    # ──────────────────────────────────────
    # USERS
    # ──────────────────────────────────────

    async def get_or_create_user(self, phone: str) -> User:
        """
        Busca usuário pelo telefone.
        Se não existir, cria um novo (e marca self.created_new_user).
        """
        result = await self.db.execute(
            select(User).where(User.phone == phone)
        )
        user = result.scalar_one_or_none()

        if user is None:
            user = User(phone=phone)
            self.db.add(user)
            await self.db.flush()  # gera o ID sem commitar
            self.created_new_user = True
            logger.info("Novo usuário criado: %s", phone)

        return user

    async def get_user(self, user_id: uuid.UUID) -> User | None:
        return await self.db.get(User, user_id)

    async def update_user(
        self,
        user_id: uuid.UUID,
        **kwargs,
    ) -> None:
        """
        Atualiza campos do usuário.
        Exemplo: await repo.update_user(user.id, name="Maria", english_level="A")
        """
        await self.db.execute(
            update(User)
            .where(User.id == user_id)
            .values(**kwargs, updated_at=datetime.now(timezone.utc))
        )

    # ──────────────────────────────────────
    # CONVERSATIONS
    # ──────────────────────────────────────

    async def get_active_conversation(self, user_id: uuid.UUID) -> Conversation | None:
        """
        Busca a conversa ativa (não encerrada e não expirada) do usuário.
        Retorna None se não houver conversa ativa.
        """
        timeout = timedelta(minutes=settings.session_timeout_minutes)
        cutoff = datetime.now(timezone.utc) - timeout

        result = await self.db.execute(
            select(Conversation)
            .where(
                Conversation.user_id == user_id,
                Conversation.state != "ended",
                Conversation.updated_at > cutoff,
            )
            .order_by(Conversation.updated_at.desc())
            .limit(1)
        )
        return result.scalar_one_or_none()

    async def create_conversation(
        self,
        user_id: uuid.UUID,
        state: str = "new",
        topic: str | None = None,
        english_level: str | None = None,
    ) -> Conversation:
        """Cria uma nova conversa para o usuário."""
        conv = Conversation(user_id=user_id, state=state, topic=topic, english_level=english_level)
        self.db.add(conv)
        await self.db.flush()
        logger.info("Nova conversa criada para user_id=%s (state=%s)", user_id, state)
        return conv

    async def get_or_create_conversation(self, user: User) -> Conversation:
        """
        Busca conversa ativa ou cria uma nova.
        Ponto de entrada usado pelo webhook a cada mensagem.

        Antes de criar, encerra as conversas abertas que expiraram (e as marca para a
        extração de memória). Aluno já cadastrado (nome, nível e tema salvos) não refaz
        o cadastro: a conversa nova já nasce em "chatting", no último tema.
        """
        conv = await self.get_active_conversation(user.id)
        if conv is not None:
            return conv

        await self.close_open_conversations(user.id)
        self.created_new_conversation = True
        if user.name and user.english_level and user.preferred_topic:
            return await self.create_conversation(
                user.id, state="chatting",
                topic=user.preferred_topic, english_level=user.english_level,
            )
        return await self.create_conversation(user.id)

    async def update_conversation(
        self,
        conv_id: uuid.UUID,
        **kwargs,
    ) -> None:
        """
        Atualiza campos da conversa.
        Exemplo: await repo.update_conversation(conv.id, state="chatting", topic="viagens")
        """
        await self.db.execute(
            update(Conversation)
            .where(Conversation.id == conv_id)
            .values(**kwargs, updated_at=datetime.now(timezone.utc))
        )

    async def close_open_conversations(
        self, user_id: uuid.UUID, extract_memory: bool = True,
    ) -> list[uuid.UUID]:
        """
        Encerra (state='ended') todas as conversas ainda abertas do aluno, ativas ou
        expiradas. A troca de estado é atômica: só quem encerra de fato recebe o id,
        então cada conversa é extraída uma única vez. Com extract_memory=True os ids
        vão para self.ended_conversations.
        """
        result = await self.db.execute(
            update(Conversation)
            .where(Conversation.user_id == user_id, Conversation.state != "ended")
            .values(state="ended", ended_at=datetime.now(timezone.utc))
            .returning(Conversation.id)
            .execution_options(synchronize_session=False)
        )
        ids = list(result.scalars().all())
        if extract_memory:
            self.ended_conversations.extend(ids)
        return ids

    async def close_expired_conversations(self) -> dict[uuid.UUID, list[uuid.UUID]]:
        """
        Encerra todas as conversas abertas que passaram do timeout (varredura periódica).
        Devolve {user_id: [conv_id, ...]} para a extração de memória.
        """
        cutoff = datetime.now(timezone.utc) - timedelta(minutes=settings.session_timeout_minutes)
        result = await self.db.execute(
            update(Conversation)
            .where(Conversation.state != "ended", Conversation.updated_at <= cutoff)
            .values(state="ended", ended_at=datetime.now(timezone.utc))
            .returning(Conversation.id, Conversation.user_id)
            .execution_options(synchronize_session=False)
        )
        by_user: dict[uuid.UUID, list[uuid.UUID]] = {}
        for conv_id, user_id in result.all():
            by_user.setdefault(user_id, []).append(conv_id)
        return by_user

    # ──────────────────────────────────────
    # MESSAGES
    # ──────────────────────────────────────

    async def add_message(
        self,
        conversation_id: uuid.UUID,
        role: str,
        content: str,
        message_type: str = "text",
        audio_transcription: str | None = None,
    ) -> Message:
        """Adiciona uma mensagem à conversa."""
        msg = Message(
            conversation_id=conversation_id,
            role=role,
            content=content,
            message_type=message_type,
            audio_transcription=audio_transcription,
        )
        self.db.add(msg)
        await self.db.flush()

        # Atualiza o updated_at da conversa
        await self.update_conversation(conversation_id)

        return msg

    async def get_conversation_messages(
        self,
        conversation_id: uuid.UUID,
        limit: int = 50,
    ) -> list[Message]:
        """
        Retorna as últimas N mensagens da conversa em ordem cronológica.
        Usado para montar o histórico da OpenAI.
        """
        result = await self.db.execute(
            select(Message)
            .where(Message.conversation_id == conversation_id)
            .order_by(Message.created_at.desc())
            .limit(limit)
        )
        messages = list(result.scalars().all())
        messages.reverse()  # volta para ordem cronológica
        return messages

    def messages_to_openai_format(self, messages: list[Message]) -> list[dict]:
        """Converte mensagens do banco para o formato da OpenAI."""
        return [
            {"role": msg.role, "content": msg.content}
            for msg in messages
        ]

    # ──────────────────────────────────────
    # CORRECTIONS
    # ──────────────────────────────────────

    async def save_correction(
        self,
        message_id: uuid.UUID,
        correction_data: dict,
    ) -> Correction:
        """
        Salva a correção completa (com erros e dicas) a partir do JSON da OpenAI.

        correction_data esperado:
        {
            "original": "...",
            "corrected": "...",
            "errors": [{"wrong": "...", "right": "...", "rule": "..."}],
            "tips": ["..."],
            "encouragement": "..."
        }
        """
        correction = Correction(
            message_id=message_id,
            original_text=correction_data.get("original", ""),
            corrected_text=correction_data.get("corrected", ""),
            encouragement=correction_data.get("encouragement"),
        )
        self.db.add(correction)
        await self.db.flush()

        # Salva erros individuais
        for error in correction_data.get("errors", []):
            self.db.add(CorrectionError(
                correction_id=correction.id,
                wrong_text=error.get("wrong", ""),
                right_text=error.get("right", ""),
                rule=error.get("rule"),
            ))

        # Salva dicas
        for tip in correction_data.get("tips", []):
            self.db.add(CorrectionTip(
                correction_id=correction.id,
                tip_text=tip,
            ))

        await self.db.flush()
        return correction

    # ──────────────────────────────────────
    # MEMÓRIA DE LONGO PRAZO
    # ──────────────────────────────────────

    async def lock_user(self, user_id: uuid.UUID) -> None:
        """SELECT ... FOR UPDATE na linha do aluno: serializa escrita da memória até o commit."""
        await self.db.execute(select(User.id).where(User.id == user_id).with_for_update())

    async def get_facts(self, user_id: uuid.UUID) -> list[str]:
        """Fatos do aluno, do mais antigo para o mais novo."""
        result = await self.db.execute(
            select(StudentMemory.fact)
            .where(StudentMemory.user_id == user_id)
            .order_by(StudentMemory.created_at, StudentMemory.id)
        )
        return list(result.scalars().all())

    async def count_facts(self, user_id: uuid.UUID) -> int:
        result = await self.db.execute(
            select(func.count()).select_from(StudentMemory).where(StudentMemory.user_id == user_id)
        )
        return result.scalar_one()

    async def replace_facts(self, user_id: uuid.UUID, facts: list[str]) -> None:
        """Troca a lista inteira de fatos do aluno (na transação da sessão)."""
        await self.db.execute(delete(StudentMemory).where(StudentMemory.user_id == user_id))
        now = datetime.now(timezone.utc)
        # created_at crescente preserva a ordem da lista na leitura
        for i, fact in enumerate(facts):
            self.db.add(StudentMemory(
                user_id=user_id, fact=fact,
                created_at=now + timedelta(microseconds=i), updated_at=now,
            ))
        await self.db.flush()

    async def clear_facts(self, user_id: uuid.UUID) -> int:
        """Apaga todos os fatos do aluno. Devolve quantos apagou."""
        result = await self.db.execute(delete(StudentMemory).where(StudentMemory.user_id == user_id))
        return result.rowcount

    async def get_messages_for_memory(
        self, conversation_ids: list[uuid.UUID], limit: int = 200,
    ) -> list[Message]:
        """Últimas `limit` mensagens das conversas dadas, em ordem cronológica."""
        result = await self.db.execute(
            select(Message)
            .where(Message.conversation_id.in_(conversation_ids))
            .order_by(Message.created_at.desc())
            .limit(limit)
        )
        messages = list(result.scalars().all())
        messages.reverse()
        return messages

    # ──────────────────────────────────────
    # PROGRESS
    # ──────────────────────────────────────

    async def increment_progress(
        self,
        user_id: uuid.UUID,
        messages: int = 0,
        audio_messages: int = 0,
        errors_found: int = 0,
        new_session: bool = False,
    ) -> None:
        """
        Incrementa contadores de progresso do usuário.
        Cria o registro se não existir.
        """
        result = await self.db.execute(
            select(UserProgress).where(UserProgress.user_id == user_id)
        )
        progress = result.scalar_one_or_none()

        if progress is None:
            progress = UserProgress(user_id=user_id)
            self.db.add(progress)
            await self.db.flush()

        # Incrementa
        if new_session:
            progress.total_sessions += 1
        progress.total_messages += messages
        progress.total_audio_messages += audio_messages
        progress.total_errors_found += errors_found
        progress.last_practice_at = datetime.now(timezone.utc)

        await self.db.flush()

    # ──────────────────────────────────────
    # PROTEÇÃO CONTRA ABUSO
    # ──────────────────────────────────────

    async def get_block(self, phone: str) -> BlockedNumber | None:
        """Linha de blocked_numbers do número (vigente ou vencida), ou None."""
        return await self.db.get(BlockedNumber, phone)

    @staticmethod
    def block_is_active(block: BlockedNumber | None) -> bool:
        if block is None:
            return False
        return block.blocked_until is None or block.blocked_until > datetime.now(timezone.utc)

    async def block_number(
        self, phone: str, reason: str, hours: int, permanent_after: int,
    ) -> BlockedNumber:
        """
        Bloqueia o número por `hours` horas e soma 1 em times_blocked (o histórico
        fica na tabela mesmo depois de vencer ou ser desbloqueado). A partir do
        `permanent_after`-ésimo bloqueio, o bloqueio é permanente.
        """
        now = datetime.now(timezone.utc)
        block = await self.db.get(BlockedNumber, phone)
        if block is None:
            block = BlockedNumber(phone=phone, times_blocked=1)
            self.db.add(block)
        else:
            block.times_blocked += 1
        block.reason = reason if block.times_blocked == 1 else f"{reason} (bloqueio nº {block.times_blocked})"
        block.blocked_at = now
        block.blocked_until = (
            None if block.times_blocked >= permanent_after else now + timedelta(hours=hours)
        )
        await self.db.flush()
        return block

    async def unblock_number(self, phone: str, forget: bool = False) -> bool:
        """
        Desbloqueia. Por padrão mantém a linha como histórico (blocked_until = agora),
        então a contagem de bloqueios continua. forget=True apaga o histórico.
        """
        if forget:
            result = await self.db.execute(delete(BlockedNumber).where(BlockedNumber.phone == phone))
        else:
            result = await self.db.execute(
                update(BlockedNumber)
                .where(BlockedNumber.phone == phone)
                .values(blocked_until=datetime.now(timezone.utc))
            )
        return result.rowcount > 0

    async def get_outbound_month_count(self, month_start: date) -> int:
        """Soma dos envios do mês que começa em month_start (dia 1)."""
        next_month = (month_start.replace(day=28) + timedelta(days=4)).replace(day=1)
        stmt = select(func.coalesce(func.sum(DailyOutbound.count), 0)).where(
            DailyOutbound.day >= month_start, DailyOutbound.day < next_month
        )
        return int((await self.db.execute(stmt)).scalar_one())

    async def increment_outbound(self, day: date) -> int:
        """Soma 1 ao contador de envios do dia (upsert atômico) e devolve o novo total."""
        stmt = (
            pg_insert(DailyOutbound)
            .values(day=day, count=1)
            .on_conflict_do_update(
                index_elements=[DailyOutbound.day],
                set_={"count": DailyOutbound.count + 1},
            )
            .returning(DailyOutbound.count)
        )
        return (await self.db.execute(stmt)).scalar_one()

    async def claim_cap_alert(self, day: date) -> bool:
        """Marca o alerta do teto na linha de `day` (o dia 1 do mês). True só na primeira vez (atômico)."""
        stmt = (
            pg_insert(DailyOutbound)
            .values(day=day, count=0, alert_sent=True)
            .on_conflict_do_update(
                index_elements=[DailyOutbound.day],
                set_={"alert_sent": True},
                where=DailyOutbound.alert_sent.is_(False),
            )
            .returning(DailyOutbound.day)
        )
        return (await self.db.execute(stmt)).first() is not None
