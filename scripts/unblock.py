"""
Desbloqueio manual de números bloqueados pelo anti-spam.

Uso (no servidor):
    docker compose exec bot python scripts/unblock.py 5547999990001
    docker compose exec bot python scripts/unblock.py 5547999990001 --forget
    docker compose exec bot python scripts/unblock.py --list

Por padrão o histórico fica na tabela (blocked_until = agora) e a contagem de
bloqueios continua: a partir do LOOP_PERMANENT_AFTER-ésimo (padrão 3), o bloqueio
é permanente. --forget apaga a linha (ficha limpa).
O bot reconsulta o banco a cada 60 s, então o desbloqueio vale em até 1 minuto.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sqlalchemy import select  # noqa: E402

from app.database.connection import close_db, get_db, init_db  # noqa: E402
from app.database.models import BlockedNumber  # noqa: E402
from app.database.repository import UserRepository  # noqa: E402
from app.services.abuse_guard import SP_TZ  # noqa: E402


async def _list() -> None:
    async with get_db() as db:
        rows = (await db.execute(select(BlockedNumber).order_by(BlockedNumber.blocked_at.desc()))).scalars().all()
    if not rows:
        print("Nenhum número na tabela blocked_numbers.")
        return
    for b in rows:
        status = "ATIVO" if UserRepository.block_is_active(b) else "vencido/desbloqueado"
        until = b.blocked_until.astimezone(SP_TZ).strftime("%d/%m/%Y %H:%M") if b.blocked_until else "PERMANENTE"
        print(f"{b.phone:<16} {status:<22} até {until:<17} {b.times_blocked}x  {b.reason}")


async def _unblock(phone: str, forget: bool) -> int:
    async with get_db() as db:
        found = await UserRepository(db).unblock_number(phone, forget=forget)
    if not found:
        print(f"{phone} não está em blocked_numbers.")
        return 1
    if forget:
        print(f"{phone} desbloqueado e histórico apagado.")
    else:
        print(f"{phone} desbloqueado (histórico mantido: a contagem de bloqueios continua).")
    print("Vale em até 60 s no bot em execução.")
    return 0


async def main() -> int:
    parser = argparse.ArgumentParser(description="Desbloqueia um número do anti-spam.")
    parser.add_argument("phone", nargs="?", help="telefone só com dígitos, como a Meta envia (wa_id)")
    parser.add_argument("--forget", action="store_true", help="apaga o histórico (zera a contagem de bloqueios)")
    parser.add_argument("--list", action="store_true", help="lista os números da tabela")
    args = parser.parse_args()
    if not args.list and not args.phone:
        parser.error("informe o telefone ou --list")

    await init_db()
    try:
        if args.list:
            await _list()
            return 0
        phone = "".join(ch for ch in args.phone if ch.isdigit())
        return await _unblock(phone, args.forget)
    finally:
        await close_db()


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
