import asyncio

from aiogram import Bot, F, Router
from aiogram.filters import Command, CommandObject
from aiogram.types import CallbackQuery, Message
from sqlalchemy.ext.asyncio import AsyncSession

from bot import repo, services, texts
from bot import keyboards as kb
from bot.middlewares import IsAdmin

router = Router(name="admin")
router.message.filter(IsAdmin())
router.callback_query.filter(IsAdmin())

# Захист від подвійного натискання «Так» під час жеребкування
_draw_lock = asyncio.Lock()


def _chunks(lines: list[str], limit: int = 3800) -> list[str]:
    out, buf = [], ""
    for line in lines:
        if len(buf) + len(line) + 1 > limit:
            out.append(buf)
            buf = ""
        buf += line + "\n"
    if buf:
        out.append(buf)
    return out


def _failed_report(failed) -> str:
    if not failed:
        return ""
    names = "\n".join(f"• {texts.e(p.full_name)} (#{p.id})" for p in failed)
    return (
        "\n\n⚠️ Не доставлено (людина заблокувала бота або не натискала /start):\n"
        f"{names}\nПопроси їх відкрити бота і натиснути «🎅 Кому я дарую»."
    )


@router.message(Command("admin"))
async def admin_help(message: Message):
    await message.answer(texts.ADMIN_HELP.format(uid=message.from_user.id))


@router.message(Command("stats"))
async def stats(message: Message, session: AsyncSession, config):
    people = await repo.list_participants(session)
    with_wish = sum(1 for p in people if p.wishlist)
    reg = "відкрита 🟢" if await repo.is_registration_open(session) else "закрита 🔴"
    draw = "проведено ✅" if await repo.is_draw_done(session) else "ще ні ⏳"
    await message.answer(
        "📊 <b>Статистика</b>\n\n"
        f"Учасників: <b>{len(people)}</b> / {config.max_participants}\n"
        f"Заповнили побажання: <b>{with_wish}</b>\n"
        f"Без побажань: <b>{len(people) - with_wish}</b>\n"
        f"Реєстрація: {reg}\n"
        f"Жеребкування: {draw}"
    )


@router.message(Command("list"))
async def list_people(message: Message, session: AsyncSession):
    people = await repo.list_participants(session)
    if not people:
        await message.answer("Поки ніхто не зареєструвався.")
        return
    lines = [f"👥 <b>Учасники ({len(people)})</b>  🎁 — є побажання\n"]
    for p in people:
        mark = "🎁" if p.wishlist else "▫️"
        user = f" @{texts.e(p.username)}" if p.username else ""
        lines.append(f"{mark} #{p.id} {texts.e(p.full_name)}{user}")
    for chunk in _chunks(lines):
        await message.answer(chunk)


@router.message(Command("open"))
async def open_reg(message: Message, session: AsyncSession):
    await repo.set_registration_open(session, True)
    await session.commit()
    await message.answer("🟢 Реєстрацію відкрито.")


@router.message(Command("close"))
async def close_reg(message: Message, session: AsyncSession):
    await repo.set_registration_open(session, False)
    await session.commit()
    await message.answer("🔴 Реєстрацію закрито.")


# ---------- Жеребкування ----------

@router.message(Command("draw"))
async def draw(message: Message, session: AsyncSession):
    if await repo.is_draw_done(session):
        await message.answer(
            "Жеребкування вже проведено. /resend — розіслати ще раз, "
            "/reset_draw — скасувати."
        )
        return
    n = await repo.count_participants(session)
    if n < 3:
        await message.answer("Потрібно щонайменше 3 учасники.")
        return
    people = await repo.list_participants(session)
    no_wish = sum(1 for p in people if not p.wishlist)
    warn = f"\n⚠️ {no_wish} учасник(ів) ще без побажань (/remind)." if no_wish else ""
    await message.answer(
        f"Провести жеребкування для <b>{n}</b> учасників?\n"
        f"Реєстрацію буде закрито, кожен отримає повідомлення.{warn}",
        reply_markup=kb.confirm_kb("draw"),
    )


@router.callback_query(F.data.startswith("draw:"))
async def draw_confirm(cb: CallbackQuery, session: AsyncSession, bot: Bot):
    await cb.answer()
    if cb.data != "draw:yes":
        await cb.message.edit_text("Жеребкування скасовано.")
        return
    async with _draw_lock:
        if await repo.is_draw_done(session):
            await cb.message.edit_text("Жеребкування вже проведено.")
            return
        if await repo.count_participants(session) < 3:
            await cb.message.edit_text("Потрібно щонайменше 3 учасники.")
            return
        participants = await services.run_draw(session)

    await cb.message.edit_text(
        f"🎲 Жеребкування проведено для {len(participants)} учасників. Розсилаю результати…"
    )
    ok, failed = await services.notify_assignments(bot, participants)
    await cb.message.answer(f"✅ Доставлено: {ok}/{len(participants)}" + _failed_report(failed))


@router.message(Command("resend"))
async def resend(message: Message, session: AsyncSession, bot: Bot):
    if not await repo.is_draw_done(session):
        await message.answer("Жеребкування ще не проведено.")
        return
    participants = await repo.list_participants(session)
    await message.answer("Розсилаю…")
    ok, failed = await services.notify_assignments(bot, participants)
    await message.answer(f"✅ Доставлено: {ok}/{len(participants)}" + _failed_report(failed))


@router.message(Command("reset_draw"))
async def reset_draw(message: Message, session: AsyncSession):
    if not await repo.is_draw_done(session):
        await message.answer("Жеребкування ще не проведено.")
        return
    await message.answer(
        "⚠️ Скасувати результати жеребкування? Пари буде стерто, "
        "далі можна знову зробити /draw.",
        reply_markup=kb.confirm_kb("reset"),
    )


@router.callback_query(F.data.startswith("reset:"))
async def reset_confirm(cb: CallbackQuery, session: AsyncSession):
    await cb.answer()
    if cb.data != "reset:yes":
        await cb.message.edit_text("Залишаємо як є.")
        return
    async with _draw_lock:
        await services.reset_draw(session)
    await cb.message.edit_text(
        "🗑 Результати жеребкування скасовано. Не забудь попередити учасників "
        "через /broadcast перед новим /draw."
    )


# ---------- Розсилки ----------

@router.message(Command("remind"))
async def remind(message: Message, session: AsyncSession, bot: Bot):
    targets = [p for p in await repo.list_participants(session) if not p.wishlist]
    if not targets:
        await message.answer("Усі вже заповнили побажання 🎉")
        return
    ok, failed = await services.broadcast(bot, [(p, texts.REMIND_WISHLIST) for p in targets])
    await message.answer(f"🔔 Нагадано: {ok}/{len(targets)}" + _failed_report(failed))


@router.message(Command("broadcast"))
async def broadcast(message: Message, command: CommandObject, session: AsyncSession, bot: Bot):
    if not command.args:
        await message.answer("Використання: /broadcast <i>текст повідомлення</i>")
        return
    text = "📢 <b>Повідомлення від організатора</b>\n\n" + texts.e(command.args)
    people = await repo.list_participants(session)
    ok, failed = await services.broadcast(bot, [(p, text) for p in people])
    await message.answer(f"📢 Надіслано: {ok}/{len(people)}" + _failed_report(failed))


@router.message(Command("kick"))
async def kick(message: Message, command: CommandObject, session: AsyncSession, bot: Bot):
    arg = (command.args or "").strip().lstrip("#")
    if not arg.isdigit():
        await message.answer("Використання: /kick <i>номер</i> (номер з /list)")
        return
    p = await repo.get_by_id(session, int(arg))
    if p is None:
        await message.answer("Учасника з таким номером немає.")
        return
    name, tg_id = p.full_name, p.tg_id
    santa = await services.remove_participant(session, p)
    report = f"🗑 Видалено: {texts.e(name)}"
    if santa:
        recipient = await repo.get_recipient(session, santa)
        await services.send_safe(bot, santa.tg_id, texts.new_recipient(recipient))
        # Імен не показуємо: організатор теж може бути учасником
        report += (
            "\n🔄 Коло жеребкування відновлено: Санта цього учасника "
            "автоматично отримав нового підопічного і повідомлення про це."
        )
    await services.send_safe(
        bot, tg_id, "Організатор видалив тебе зі списку учасників Таємного Санти."
    )
    await message.answer(report)
