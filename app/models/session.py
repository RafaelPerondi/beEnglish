"""
Enums usados pelo bot: estados da conversa e níveis de inglês.
O estado em si fica no PostgreSQL (tabela conversations).
"""

from __future__ import annotations

import enum


class ConversationState(str, enum.Enum):
    """Estados possíveis da conversa com o aluno."""

    NEW = "new"                    # acabou de chegar, ainda não recebeu boas-vindas
    WAITING_NAME = "waiting_name"  # boas-vindas enviadas, esperando o nome
    WAITING_LEVEL = "waiting_level"
    WAITING_TOPIC = "waiting_topic"
    CHATTING = "chatting"


class EnglishLevel(str, enum.Enum):
    """Níveis de inglês suportados."""

    A = "A"  # Iniciante
    B = "B"  # Intermediário
    C = "C"  # Avançado

    @property
    def description(self) -> str:
        return {
            "A": "Beginner",
            "B": "Intermediate",
            "C": "Advanced",
        }[self.value]

    @property
    def cefr(self) -> str:
        return {
            "A": "A1-A2",
            "B": "B1-B2",
            "C": "C1-C2",
        }[self.value]
