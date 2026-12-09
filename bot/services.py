import asyncio
import logging
from collections.abc import Iterable

from aiogram import Bot
from aiogram.exceptions import (
    TelegramBadRequest,
    TelegramForbiddenError,
    TelegramRetryAfter,
)
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession

from bot import repo, texts
from bot.db import Participant
from bot.draw import make_assignment

log = logging.getLogger(__name__)

# Пауза між масовими повідомленнями (ліміт Telegram ~30 повідомлень/с)
SEND_DELAY = 0.05


async def send_safe(bot: Bot, chat_id: int, text: str, **kwargs) -> bool:
    for _ in range(3):
        try:
            await bot.send_message(chat_id, text, **kwargs)
            return True
        except TelegramRetryAfter as e:
            await asyncio.sleep(e.retry_after + 1)
        except (TelegramForbiddenError, TelegramBadRequest) as e:
            log.warning("Не вдалося надіслати %s: %s", chat_id, e)
            return False
    return False


async def broadcast(
    bot: Bot, items: Iterable[tuple[Participant, str]]
) -> tuple[int, list[Participant]]:
    """Розсилає пари (учасник, текст). Повертає (к-сть успішних, невдалі)."""
    ok, failed = 0, []
    for p, text in items:
        if await send_safe(bot, p.tg_id, text):
            ok += 1
        else:
            failed.append(p)
        await asyncio.sleep(SEND_DELAY)
    return ok, failed


async def run_draw(session: AsyncSession) -> list[Participant]:
    participants = await repo.list_participants(session)
    fixed = await repo.get_fixed_pairs(session)
    mapping = make_assignment([p.id for p in participants], fixed)
    for p in participants:
        p.recipient_id = mapping[p.id]
    await repo.set_registration_open(session, False)
    await session.commit()
    return participants


async def reset_draw(session: AsyncSession) -> None:
    await session.execute(update(Participant).values(recipient_id=None))
    await session.commit()


async def notify_assignments(
    bot: Bot, participants: list[Participant]
) -> tuple[int, list[Participant]]:
    by_id = {p.id: p for p in participants}
    items = [
        (p, texts.assignment(by_id[p.recipient_id]))
        for p in participants
        if p.recipient_id in by_id
    ]
    return await broadcast(bot, items)


async def remove_participant(
    session: AsyncSession, p: Participant
) -> Participant | None:
    """Видаляє учасника. Якщо жеребкування вже було — «латає» коло:
    Санта видаленого отримує його підопічного (S → X → R стає S → R).
    Повертає Санту, якому змінився підопічний (щоб його повідомити)."""
    santa = await repo.get_santa(session, p)
    reassigned = None
    if santa is not None and santa.id != p.id:
        new_rid = p.recipient_id if p.recipient_id != santa.id else None
        santa.recipient_id = new_rid
        reassigned = santa if new_rid is not None else None
    p.recipient_id = None
    fixed = await repo.get_fixed_pairs(session)
    cleaned = {a: b for a, b in fixed.items() if p.id not in (a, b)}
    if cleaned != fixed:
        await repo.set_fixed_pairs(session, cleaned)
    await session.flush()
    await session.delete(p)
    await session.commit()
    return reassigned
