from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError
from aiogram.filters import Command, CommandStart, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, Message, ReplyKeyboardRemove
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from bot import repo, texts
from bot import keyboards as kb
from bot.config import Config
from bot.db import Participant
from bot.services import remove_participant, send_safe

router = Router(name="user")


class Reg(StatesGroup):
    name = State()
    wishlist = State()


class EditWish(StatesGroup):
    text = State()


class Chat(StatesGroup):
    to_recipient = State()
    to_santa = State()


async def _require(message: Message, session: AsyncSession) -> Participant | None:
    p = await repo.get_participant(session, message.from_user.id)
    if p is None:
        await message.answer(texts.NOT_REGISTERED, reply_markup=ReplyKeyboardRemove())
    return p


# ---------- Загальне ----------

@router.message(Command("cancel"))
@router.message(F.text == kb.BTN_CANCEL)
async def cancel(message: Message, state: FSMContext, session: AsyncSession):
    await state.clear()
    if await repo.get_participant(session, message.from_user.id):
        await message.answer(texts.CANCELLED, reply_markup=kb.main_menu())
    else:
        await message.answer(texts.CANCELLED_REG, reply_markup=ReplyKeyboardRemove())


@router.message(CommandStart())
async def start(message: Message, state: FSMContext, session: AsyncSession, config: Config):
    await state.clear()
    p = await repo.get_participant(session, message.from_user.id)
    if p:
        await message.answer(texts.welcome_back(p), reply_markup=kb.main_menu())
        return
    if not await repo.is_registration_open(session):
        await message.answer(texts.REG_CLOSED, reply_markup=ReplyKeyboardRemove())
        return
    if await repo.count_participants(session) >= config.max_participants:
        await message.answer(texts.REG_FULL, reply_markup=ReplyKeyboardRemove())
        return
    await state.set_state(Reg.name)
    await message.answer(texts.ASK_NAME, reply_markup=kb.name_kb(message.from_user.full_name))


@router.message(Command("help"))
@router.message(F.text == kb.BTN_INFO)
async def info(message: Message, config: Config):
    await message.answer(texts.rules(config.event_info))


# ---------- Реєстрація ----------

@router.message(Reg.name, F.text)
async def reg_name(message: Message, state: FSMContext):
    name = " ".join(message.text.split())
    if not (2 <= len(name) <= texts.MAX_NAME) or name.startswith("/"):
        await message.answer(texts.BAD_NAME)
        return
    await state.update_data(full_name=name)
    await state.set_state(Reg.wishlist)
    await message.answer(texts.ASK_WISHLIST, reply_markup=kb.skip_kb())


@router.message(Reg.wishlist, F.text)
async def reg_wishlist(message: Message, state: FSMContext, session: AsyncSession, config: Config):
    wish = None if message.text == kb.BTN_SKIP else message.text.strip()
    if wish and len(wish) > texts.MAX_WISH:
        await message.answer(texts.TOO_LONG_WISH)
        return

    full_name = (await state.get_data()).get("full_name")
    await state.clear()
    if not full_name:
        await message.answer(texts.NOT_REGISTERED)
        return

    # Повторні перевірки: поки людина заповнювала, щось могло змінитися
    if await repo.get_participant(session, message.from_user.id):
        await message.answer(texts.ALREADY_REGISTERED, reply_markup=kb.main_menu())
        return
    if not await repo.is_registration_open(session):
        await message.answer(texts.REG_CLOSED, reply_markup=ReplyKeyboardRemove())
        return
    if await repo.count_participants(session) >= config.max_participants:
        await message.answer(texts.REG_FULL, reply_markup=ReplyKeyboardRemove())
        return

    p = Participant(
        tg_id=message.from_user.id,
        username=message.from_user.username,
        full_name=full_name,
        wishlist=wish,
    )
    session.add(p)
    try:
        await session.commit()
    except IntegrityError:
        await session.rollback()
        await message.answer(texts.ALREADY_REGISTERED, reply_markup=kb.main_menu())
        return

    number = await repo.count_participants(session)
    await message.answer(texts.registered(p, number), reply_markup=kb.main_menu())


# ---------- Побажання ----------

@router.message(F.text == kb.BTN_MY_WISH)
async def show_wish(message: Message, session: AsyncSession):
    if p := await _require(message, session):
        await message.answer(texts.my_wishlist(p), reply_markup=kb.main_menu())


@router.message(F.text == kb.BTN_EDIT_WISH)
async def edit_wish(message: Message, state: FSMContext, session: AsyncSession):
    if await _require(message, session):
        await state.set_state(EditWish.text)
        await message.answer(texts.ASK_NEW_WISH, reply_markup=kb.cancel_kb())


@router.message(EditWish.text, F.text)
async def save_wish(message: Message, state: FSMContext, session: AsyncSession, bot: Bot):
    text = message.text.strip()
    if len(text) > texts.MAX_WISH:
        await message.answer(texts.TOO_LONG_WISH)
        return
    await state.clear()
    p = await _require(message, session)
    if p is None:
        return
    p.wishlist = text
    await session.commit()
    await message.answer(texts.WISH_SAVED + "\n\n" + texts.my_wishlist(p), reply_markup=kb.main_menu())

    # Якщо жеребкування вже було — повідомляємо Санту про зміни
    santa = await repo.get_santa(session, p)
    if santa:
        await send_safe(bot, santa.tg_id, texts.wishlist_updated(p))


# ---------- Жеребкування: мій підопічний ----------

@router.message(F.text == kb.BTN_TARGET)
async def show_target(message: Message, session: AsyncSession):
    p = await _require(message, session)
    if p is None:
        return
    recipient = await repo.get_recipient(session, p)
    if recipient:
        await message.answer(texts.my_target(recipient))
    elif await repo.is_draw_done(session):
        await message.answer(texts.NO_RECIPIENT)
    else:
        await message.answer(texts.NO_DRAW_YET)


# ---------- Анонімне листування ----------

@router.message(F.text == kb.BTN_MSG_TARGET)
async def ask_msg_target(message: Message, state: FSMContext, session: AsyncSession):
    p = await _require(message, session)
    if p is None:
        return
    if p.recipient_id is None:
        drawn = await repo.is_draw_done(session)
        await message.answer(texts.NO_RECIPIENT if drawn else texts.NO_DRAW_YET)
        return
    await state.set_state(Chat.to_recipient)
    await message.answer(texts.ASK_MSG_TARGET, reply_markup=kb.cancel_kb())


@router.message(F.text == kb.BTN_MSG_SANTA)
async def ask_msg_santa(message: Message, state: FSMContext, session: AsyncSession):
    p = await _require(message, session)
    if p is None:
        return
    if await repo.get_santa(session, p) is None:
        drawn = await repo.is_draw_done(session)
        await message.answer(texts.NO_SANTA if drawn else texts.NO_DRAW_YET)
        return
    await state.set_state(Chat.to_santa)
    await message.answer(texts.ASK_MSG_SANTA, reply_markup=kb.cancel_kb())


async def _relay(message: Message, bot: Bot, target: Participant, header: str) -> None:
    try:
        await bot.send_message(target.tg_id, header)
        await message.copy_to(target.tg_id)
    except (TelegramForbiddenError, TelegramBadRequest):
        await message.answer(texts.MSG_FAILED, reply_markup=kb.main_menu())
        return
    await message.answer(texts.MSG_SENT, reply_markup=kb.main_menu())


@router.message(Chat.to_recipient)
async def relay_to_recipient(message: Message, state: FSMContext, session: AsyncSession, bot: Bot):
    await state.clear()
    p = await _require(message, session)
    recipient = p and await repo.get_recipient(session, p)
    if not recipient:
        await message.answer(texts.NO_RECIPIENT, reply_markup=kb.main_menu())
        return
    await _relay(message, bot, recipient, texts.HEADER_FROM_SANTA)


@router.message(Chat.to_santa)
async def relay_to_santa(message: Message, state: FSMContext, session: AsyncSession, bot: Bot):
    await state.clear()
    p = await _require(message, session)
    santa = p and await repo.get_santa(session, p)
    if not santa:
        await message.answer(texts.NO_SANTA, reply_markup=kb.main_menu())
        return
    await _relay(message, bot, santa, texts.header_from_recipient(p))


# ---------- Вихід із гри ----------

@router.message(Command("leave"))
async def leave(message: Message, session: AsyncSession):
    if not await _require(message, session):
        return
    if await repo.is_draw_done(session):
        await message.answer(texts.LEAVE_AFTER_DRAW)
        return
    await message.answer(texts.LEAVE_ASK, reply_markup=kb.confirm_kb("leave"))


@router.callback_query(F.data.startswith("leave:"))
async def leave_confirm(cb: CallbackQuery, session: AsyncSession):
    await cb.answer()
    if cb.data != "leave:yes":
        await cb.message.edit_text(texts.CANCELLED)
        return
    p = await repo.get_participant(session, cb.from_user.id)
    if p is None:
        await cb.message.edit_text(texts.NOT_REGISTERED)
        return
    if await repo.is_draw_done(session):
        await cb.message.edit_text(texts.LEAVE_AFTER_DRAW)
        return
    await remove_participant(session, p)
    await cb.message.edit_text(texts.LEAVE_DONE)
    await cb.message.answer("👋", reply_markup=ReplyKeyboardRemove())


# ---------- Усе інше ----------

@router.message(StateFilter(Reg.name, Reg.wishlist, EditWish.text))
async def need_text(message: Message):
    await message.answer(texts.TEXT_ONLY)


@router.message()
async def fallback(message: Message, session: AsyncSession):
    if await repo.get_participant(session, message.from_user.id):
        await message.answer(texts.UNKNOWN, reply_markup=kb.main_menu())
    else:
        await message.answer(texts.NOT_REGISTERED)
