from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from bot.db import Participant, Setting

REG_OPEN = "registration_open"


async def get_participant(session: AsyncSession, tg_id: int) -> Participant | None:
    return await session.scalar(select(Participant).where(Participant.tg_id == tg_id))


async def get_by_id(session: AsyncSession, pid: int) -> Participant | None:
    return await session.get(Participant, pid)


async def count_participants(session: AsyncSession) -> int:
    return await session.scalar(select(func.count(Participant.id))) or 0


async def list_participants(session: AsyncSession) -> list[Participant]:
    result = await session.scalars(select(Participant).order_by(Participant.id))
    return list(result)


async def get_recipient(session: AsyncSession, p: Participant) -> Participant | None:
    if p.recipient_id is None:
        return None
    return await session.get(Participant, p.recipient_id)


async def get_santa(session: AsyncSession, p: Participant) -> Participant | None:
    return await session.scalar(
        select(Participant).where(Participant.recipient_id == p.id)
    )


async def is_draw_done(session: AsyncSession) -> bool:
    found = await session.scalar(
        select(Participant.id).where(Participant.recipient_id.is_not(None)).limit(1)
    )
    return found is not None


async def get_setting(session: AsyncSession, key: str, default: str) -> str:
    s = await session.get(Setting, key)
    return s.value if s else default


async def set_setting(session: AsyncSession, key: str, value: str) -> None:
    s = await session.get(Setting, key)
    if s:
        s.value = value
    else:
        session.add(Setting(key=key, value=value))


async def is_registration_open(session: AsyncSession) -> bool:
    return await get_setting(session, REG_OPEN, "1") == "1"


async def set_registration_open(session: AsyncSession, is_open: bool) -> None:
    await set_setting(session, REG_OPEN, "1" if is_open else "0")
