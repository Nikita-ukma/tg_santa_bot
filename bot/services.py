import asyncio
import csv
import io
import logging
from collections.abc import Iterable

from aiogram import Bot
from aiogram.exceptions import (
    TelegramBadRequest,
    TelegramForbiddenError,
    TelegramRetryAfter,
)
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from bot import repo, texts
from bot.db import Participant
from bot.draw import _rng, build_chains, make_assignment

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
) -> list[Participant]:
    """Видаляє учасника. Якщо жеребкування вже було — «латає» коло:
    Санта видаленого отримує його підопічного (S → X → R стає S → R).

    Якщо X і S дарували одне одному (фіксована взаємна пара), S лишився б
    без підопічного й без Санти, тож його вбудовуємо в загальне коло:
    H → Y стає H → S → Y. Повертає тих, у кого змінився підопічний.
    """
    changed: list[Participant] = []
    fixed = await repo.get_fixed_pairs(session)
    fixed = {a: b for a, b in fixed.items() if p.id not in (a, b)}
    await repo.set_fixed_pairs(session, fixed)

    santa = await repo.get_santa(session, p)
    if santa is not None and santa.id != p.id:
        if p.recipient_id != santa.id:
            santa.recipient_id = p.recipient_id
            changed.append(santa)
        else:
            santa.recipient_id = None
            host = await session.scalar(
                select(Participant)
                .where(
                    Participant.recipient_id.is_not(None),
                    Participant.id.not_in([p.id, santa.id, *fixed]),
                )
                .order_by(func.random())
                .limit(1)
            )
            if host is not None:
                santa.recipient_id = host.recipient_id
                host.recipient_id = santa.id
                changed += [santa, host]
    p.recipient_id = None
    await session.flush()
    await session.delete(p)
    await session.commit()
    return changed


async def draw_late(
    session: AsyncSession, host_id: int | None = None
) -> tuple[list[Participant], Participant | None]:
    """Дожеребкування для тих, хто зареєструвався після /draw.

    Наявні пари не чіпаємо. Новачки, зафіксовані між собою в замкнене коло
    (наприклад, /fix 61 62 і /fix 62 61), дарують одне одному — тоді
    взагалі нікого не зачіпає. Решту новачків вбудовуємо ланцюжком в
    загальне коло через одного «господаря» H: H → Y стає H → N1 → N2 → Y.
    Тобто лише H отримує нового підопічного.
    Повертає (новачки, H або None).
    """
    people = await repo.list_participants(session)
    newcomers = [p for p in people if p.recipient_id is None]
    assigned = [p for p in people if p.recipient_id is not None]
    if not newcomers:
        raise ValueError("немає нових учасників без пари")
    if not assigned:
        raise ValueError("основне жеребкування ще не проводилось — використай /draw")

    new_ids = [p.id for p in newcomers]
    fixed = await repo.get_fixed_pairs(session)
    fixed_new = {a: b for a, b in fixed.items() if a in new_ids and b in new_ids}
    chains, cycles = build_chains(new_ids, fixed_new, standalone=False)
    by_id = {p.id: p for p in people}

    for cycle in cycles:
        for i, x in enumerate(cycle):
            by_id[x].recipient_id = cycle[(i + 1) % len(cycle)]

    host = None
    if chains:
        # Господар не може бути Сантою у фіксованій парі — її не можна ламати
        candidates = [p for p in assigned if p.id not in fixed]
        if host_id is not None:
            host = by_id.get(host_id)
            if host is None or host not in candidates:
                raise ValueError(
                    f"#{host_id} не може прийняти новачків (немає такого учасника, "
                    "він без пари або він Санта у фіксованій парі)"
                )
        elif candidates:
            host = _rng.choice(candidates)
        else:
            raise ValueError("немає кого використати для вбудовування новачків")

        _rng.shuffle(chains)
        order = [x for chain in chains for x in chain]
        old_recipient = host.recipient_id
        host.recipient_id = order[0]
        for a, b in zip(order, order[1:]):
            by_id[a].recipient_id = b
        by_id[order[-1]].recipient_id = old_recipient

    await session.commit()
    return newcomers, host


async def export_csv(session: AsyncSession) -> bytes:
    """CSV з парами та побажаннями (UTF-8 з BOM, щоб Excel не ламав кирилицю)."""
    people = await repo.list_participants(session)
    by_id = {p.id: p for p in people}
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow([
        "Санта №", "Санта", "Санта @username", "Санта Telegram ID", "Побажання Санти",
        "Підопічний №", "Підопічний", "Підопічний @username", "Побажання підопічного",
    ])
    for p in people:
        r = by_id.get(p.recipient_id)
        w.writerow([
            p.id, p.full_name, p.username or "", p.tg_id, p.wishlist or "",
            r.id if r else "", r.full_name if r else "", (r.username or "") if r else "",
            (r.wishlist or "") if r else "",
        ])
    return buf.getvalue().encode("utf-8-sig")
