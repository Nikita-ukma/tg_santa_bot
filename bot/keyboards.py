from aiogram.types import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    ReplyKeyboardMarkup,
)

BTN_MY_WISH = "🎁 Мої побажання"
BTN_EDIT_WISH = "✏️ Змінити побажання"
BTN_TARGET = "🎅 Кому я дарую"
BTN_MSG_TARGET = "✉️ Написати підопічному"
BTN_MSG_SANTA = "💌 Написати Санті"
BTN_INFO = "ℹ️ Правила"
BTN_CANCEL = "❌ Скасувати"
BTN_SKIP = "⏭ Заповню пізніше"


def _kb(rows: list[list[str]], placeholder: str | None = None) -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[[KeyboardButton(text=t) for t in row] for row in rows],
        resize_keyboard=True,
        input_field_placeholder=placeholder,
    )


def main_menu() -> ReplyKeyboardMarkup:
    return _kb(
        [
            [BTN_MY_WISH, BTN_EDIT_WISH],
            [BTN_TARGET],
            [BTN_MSG_TARGET, BTN_MSG_SANTA],
            [BTN_INFO],
        ]
    )


def cancel_kb() -> ReplyKeyboardMarkup:
    return _kb([[BTN_CANCEL]])


def name_kb(suggested: str) -> ReplyKeyboardMarkup:
    return _kb([[suggested[:64]], [BTN_CANCEL]], placeholder="Ім'я та прізвище")


def skip_kb() -> ReplyKeyboardMarkup:
    return _kb([[BTN_SKIP], [BTN_CANCEL]], placeholder="Що б ти хотів(-ла) отримати?")


def confirm_kb(prefix: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="✅ Так", callback_data=f"{prefix}:yes"),
                InlineKeyboardButton(text="✖️ Ні", callback_data=f"{prefix}:no"),
            ]
        ]
    )
