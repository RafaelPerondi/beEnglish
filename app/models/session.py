"""
Níveis de inglês suportados pelo bot.
O estado da conversa fica no PostgreSQL (tabela conversations).
"""

from __future__ import annotations

import enum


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
