import asyncio
from datetime import date

from aiogram import Bot, F, Router
from aiogram.filters import Command, CommandObject
from aiogram.types import BufferedInputFile, CallbackQuery, Message
from sqlalchemy.ext.asyncio import AsyncSession

from bot import repo, services, texts
from bot import keyboards as kb
from bot.draw import build_chains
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


def _wish_entry(p) -> str:
    user = f" @{texts.e(p.username)}" if p.username else ""
    return f"<b>#{p.id} {texts.e(p.full_name)}</b>{user}\n{texts.wishlist_block(p)}\n"


@router.message(Command("wishes"))
async def all_wishes(message: Message, session: AsyncSession):
    people = await repo.list_participants(session)
    if not people:
        await message.answer("Поки ніхто не зареєструвався.")
        return
    filled = sum(1 for p in people if p.wishlist)
    lines = [f"🎁 <b>Списки побажань</b> (заповнили {filled}/{len(people)})\n"]
    lines += [_wish_entry(p) for p in people]
    for chunk in _chunks(lines):
        await message.answer(chunk)


@router.message(Command("wish"))
async def one_wish(message: Message, command: CommandObject, session: AsyncSession):
    arg = (command.args or "").strip().lstrip("#")
    p = await repo.get_by_id(session, int(arg)) if arg.isdigit() else None
    if p is None:
        await message.answer("Використання: /wish <i>номер</i> (номер з /list)")
        return
    await message.answer(_wish_entry(p))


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
    if fixed := await repo.get_fixed_pairs(session):
        warn += f"\n📌 Фіксованих пар: {len(fixed)} (/fixed)."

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
    changed = await services.remove_participant(session, p)
    report = f"🗑 Видалено: {texts.e(name)}"
    for santa in changed:
        recipient = await repo.get_recipient(session, santa)
        await services.send_safe(bot, santa.tg_id, texts.new_recipient(recipient))
    if changed:
        # Імен не показуємо: організатор теж може бути учасником
        report += (
            "\n🔄 Коло жеребкування відновлено: учасники, яких це зачепило "
            f"({len(changed)}), отримали нових підопічних і повідомлення про це."
        )
    await services.send_safe(
        bot, tg_id, "Організатор видалив тебе зі списку учасників Таємного Санти."
    )
    await message.answer(report)


# ---------- Фіксовані пари ----------

def _pid(arg: str) -> int | None:
    arg = arg.strip().lstrip("#")
    return int(arg) if arg.isdigit() else None


@router.message(Command("fix"))
async def fix_pair(message: Message, command: CommandObject, session: AsyncSession):
    args = (command.args or "").split()
    ids = [_pid(a) for a in args]
    if len(ids) != 2 or None in ids:
        await message.answer(
            "Використання: /fix <i>A B</i> — учасник #A гарантовано дарує учаснику #B "
            "(номери з /list)."
        )
        return
    santa_id, recipient_id = ids
    santa = await repo.get_by_id(session, santa_id)
    recipient = await repo.get_by_id(session, recipient_id)
    if santa is None or recipient is None:
        await message.answer("Учасника з таким номером немає. Перевір /list.")
        return

    fixed = await repo.get_fixed_pairs(session)
    fixed[santa_id] = recipient_id  # нова пара замінює стару для цього Санти
    ids = [p.id for p in await repo.list_participants(session)]
    active = {a: b for a, b in fixed.items() if a in ids and b in ids}
    try:
        build_chains(ids, active)
    except ValueError as err:
        await message.answer(f"❌ Не можна зафіксувати: {err}.")
        return
    await repo.set_fixed_pairs(session, fixed)
    await session.commit()

    note = ""
    if fixed.get(recipient_id) == santa_id:
        note += "\n🔁 Тепер вони дарують подарунки одне одному — окремою парою поза загальним колом."
    if await repo.is_draw_done(session):
        newcomers = santa.recipient_id is None and await repo.get_santa(session, recipient) is None
        note += (
            "\nℹ️ Обидва ще без пари — пара застосується під час /draw_late."
            if newcomers else
            "\n⚠️ Жеребкування вже проведено — пара застосується лише після "
            "/reset_draw і нового /draw."
        )
    await message.answer(
        f"📌 Зафіксовано: <b>{texts.e(santa.full_name)}</b> (#{santa_id}) дарує "
        f"<b>{texts.e(recipient.full_name)}</b> (#{recipient_id}).{note}"
    )


@router.message(Command("unfix"))
async def unfix_pair(message: Message, command: CommandObject, session: AsyncSession):
    santa_id = _pid(command.args or "")
    fixed = await repo.get_fixed_pairs(session)
    if santa_id is None or santa_id not in fixed:
        await message.answer("Використання: /unfix <i>A</i> — номер Санти з /fixed.")
        return
    del fixed[santa_id]
    await repo.set_fixed_pairs(session, fixed)
    await session.commit()
    await message.answer(f"🗑 Фіксовану пару для #{santa_id} прибрано.")


@router.message(Command("fixed"))
async def list_fixed(message: Message, session: AsyncSession):
    fixed = await repo.get_fixed_pairs(session)
    if not fixed:
        await message.answer("Фіксованих пар немає. Додати: /fix <i>A B</i>")
        return
    lines = ["📌 <b>Фіксовані пари</b> (Санта → підопічний)\n"]
    for santa_id, recipient_id in fixed.items():
        santa = await repo.get_by_id(session, santa_id)
        recipient = await repo.get_by_id(session, recipient_id)
        s_name = texts.e(santa.full_name) if santa else "видалений учасник"
        r_name = texts.e(recipient.full_name) if recipient else "видалений учасник"
        lines.append(f"#{santa_id} {s_name} → #{recipient_id} {r_name}")
    await message.answer("\n".join(lines))


# ---------- Дожеребкування та експорт ----------

@router.message(Command("draw_late"))
async def draw_late(message: Message, command: CommandObject, session: AsyncSession):
    if not await repo.is_draw_done(session):
        await message.answer("Основне жеребкування ще не проводилось — використай /draw.")
        return
    people = await repo.list_participants(session)
    newcomers = [p for p in people if p.recipient_id is None]
    if not newcomers:
        await message.answer("Немає нових учасників без пари.")
        return
    arg = (command.args or "").strip().lstrip("#")
    if arg and not arg.isdigit():
        await message.answer("Використання: /draw_late або /draw_late <i>номер</i>")
        return
    host = int(arg) if arg else 0
    names = "\n".join(f"• #{p.id} {texts.e(p.full_name)}" for p in newcomers)
    how = (
        f"Їх буде вбудовано в коло через учасника #{host}: він отримає нового підопічного."
        if host else
        "Їх буде вбудовано в коло через одного випадкового учасника: лише він "
        "отримає нового підопічного (усі інші пари не зміняться).\n"
        "Якщо новачки зафіксовані одне на одного (/fix в обидва боки), "
        "вони дарують одне одному і нікого не зачіпають."
    )
    await message.answer(
        f"Нові учасники без пари ({len(newcomers)}):\n{names}\n\n{how}\n\nПровести?",
        reply_markup=kb.confirm_kb(f"late:{host}"),
    )


@router.callback_query(F.data.startswith("late:"))
async def draw_late_confirm(cb: CallbackQuery, session: AsyncSession, bot: Bot):
    await cb.answer()
    _, host, answer = cb.data.split(":")
    if answer != "yes":
        await cb.message.edit_text("Дожеребкування скасовано.")
        return
    async with _draw_lock:
        try:
            newcomers, host_p = await services.draw_late(session, int(host) or None)
        except ValueError as err:
            await cb.message.edit_text(f"❌ Не вдалося: {err}.")
            return

    items = []
    for p in newcomers:
        items.append((p, texts.assignment(await repo.get_recipient(session, p))))
    if host_p is not None:
        items.append((host_p, texts.new_recipient(await repo.get_recipient(session, host_p))))
    ok, failed = await services.broadcast(bot, items)

    report = f"✅ Дожеребкування проведено для {len(newcomers)} учасник(ів)."
    if host_p is not None:
        report += "\n🔄 Один учасник із попереднього жеребкування отримав нового підопічного."
    await cb.message.edit_text(report)
    await cb.message.answer(f"Доставлено: {ok}/{len(items)}" + _failed_report(failed))


@router.message(Command("export"))
async def export(message: Message, session: AsyncSession):
    data = await services.export_csv(session)
    await message.answer_document(
        BufferedInputFile(data, filename=f"santa_pairs_{date.today():%Y-%m-%d}.csv"),
        caption=(
            "📦 Пари та побажання усіх учасників.\n"
            "⚠️ Файл розкриває всі пари — збережи його локально і не пересилай."
        ),
    )
