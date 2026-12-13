import asyncio
import logging

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import BotCommand, BotCommandScopeChat, BotCommandScopeDefault
from aiogram.webhook.aiohttp_server import SimpleRequestHandler, setup_application
from aiohttp import web

from bot import db
from bot.config import Config, load_config
from bot.handlers import admin, user
from bot.middlewares import DbSessionMiddleware

log = logging.getLogger("santa")

USER_COMMANDS = [
    BotCommand(command="start", description="Реєстрація / головне меню"),
    BotCommand(command="help", description="Правила"),
    BotCommand(command="cancel", description="Скасувати дію"),
    BotCommand(command="leave", description="Вийти з гри (до жеребкування)"),
]
ADMIN_COMMANDS = USER_COMMANDS + [
    BotCommand(command="admin", description="Команди організатора"),
    BotCommand(command="stats", description="Статистика"),
    BotCommand(command="list", description="Список учасників"),
    BotCommand(command="wishes", description="Побажання всіх учасників"),
    BotCommand(command="draw", description="Провести жеребкування"),
    BotCommand(command="remind", description="Нагадати про побажання"),
    BotCommand(command="export", description="Вивантажити пари й побажання (CSV)"),
]


async def on_startup(bot: Bot, config: Config) -> None:
    await db.create_tables()
    await bot.set_my_commands(USER_COMMANDS, scope=BotCommandScopeDefault())
    for admin_id in config.admin_ids:
        try:
            await bot.set_my_commands(ADMIN_COMMANDS, scope=BotCommandScopeChat(chat_id=admin_id))
        except Exception as e:  # адмін ще не відкривав бота
            log.warning("Не вдалося встановити команди для адміна %s: %s", admin_id, e)
    if config.webhook_url:
        await bot.set_webhook(
            config.webhook_url,
            secret_token=config.webhook_secret,
            allowed_updates=["message", "callback_query"],
        )
        log.info("Webhook встановлено: %s", config.webhook_url)


async def on_shutdown() -> None:
    # Webhook навмисно не видаляємо: коли Render «приспить» сервіс,
    # Telegram усе одно надішле запит і цим його розбудить.
    await db.dispose()


def build() -> tuple[Config, Bot, Dispatcher]:
    config = load_config()
    session_maker = db.init_engine(config.database_url)
    bot = Bot(config.bot_token, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    dp = Dispatcher(storage=MemoryStorage(), config=config)
    dp.update.outer_middleware(DbSessionMiddleware(session_maker))
    dp.include_routers(admin.router, user.router)
    dp.startup.register(on_startup)
    dp.shutdown.register(on_shutdown)
    return config, bot, dp


def run_webhook(config: Config, bot: Bot, dp: Dispatcher) -> None:
    app = web.Application()

    async def health(_: web.Request) -> web.Response:
        return web.Response(text="ok")

    app.router.add_get("/", health)
    app.router.add_get("/health", health)
    SimpleRequestHandler(dispatcher=dp, bot=bot, secret_token=config.webhook_secret).register(
        app, path=config.webhook_path
    )
    setup_application(app, dp, bot=bot)
    web.run_app(app, host="0.0.0.0", port=config.port)


async def run_polling(bot: Bot, dp: Dispatcher) -> None:
    await bot.delete_webhook()
    await dp.start_polling(bot, allowed_updates=["message", "callback_query"])


def main() -> None:
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
    )
    config, bot, dp = build()
    if config.webhook_url:
        log.info("Режим webhook")
        run_webhook(config, bot, dp)
    else:
        log.info("Режим polling (локальний запуск)")
        asyncio.run(run_polling(bot, dp))


if __name__ == "__main__":
    main()
