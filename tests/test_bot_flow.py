"""Наскрізний сценарій через диспетчер aiogram з підробленим Telegram API."""
import asyncio
import os
import time

from aiogram import Bot
from aiogram.types import Update

ADMIN = 1


class FakeTelegram:
    def __init__(self):
        self.sent: list[tuple[str, int | None, str | None]] = []
        self.uid = 0

    async def __call__(self, bot, method, request_timeout=None):
        self.sent.append(
            (type(method).__name__, getattr(method, "chat_id", None), getattr(method, "text", None))
        )
        return True

    def last_text(self) -> str:
        return next(t for _, _, t in reversed(self.sent) if t)

    def msg(self, user: int, text: str) -> Update:
        self.uid += 1
        extra = {}
        if text.startswith("/"):
            extra["entities"] = [
                {"type": "bot_command", "offset": 0, "length": len(text.split()[0])}
            ]
        return Update.model_validate({"update_id": self.uid, "message": {
            "message_id": self.uid, "date": int(time.time()), "text": text,
            "chat": {"id": user, "type": "private"},
            "from": {"id": user, "is_bot": False, "first_name": f"U{user}"}, **extra}})

    def cb(self, user: int, data: str) -> Update:
        self.uid += 1
        return Update.model_validate({"update_id": self.uid, "callback_query": {
            "id": str(self.uid), "chat_instance": "x", "data": data,
            "from": {"id": user, "is_bot": False, "first_name": "A"},
            "message": {"message_id": 999, "date": int(time.time()), "text": "q",
                        "chat": {"id": user, "type": "private"},
                        "from": {"id": 42, "is_bot": True, "first_name": "bot"}}}})


def test_full_flow_with_mutual_pair(monkeypatch):
    monkeypatch.setenv("BOT_TOKEN", "123456:TEST")
    monkeypatch.setenv("ADMIN_IDS", str(ADMIN))
    monkeypatch.setenv("DATABASE_URL", "sqlite+aiosqlite:///:memory:")
    for k in ("WEBHOOK_URL", "RENDER_EXTERNAL_URL", "MAX_PARTICIPANTS"):
        monkeypatch.delenv(k, raising=False)
    tg = FakeTelegram()

    async def fake_call(self, method, request_timeout=None):
        return await tg(self, method)

    monkeypatch.setattr(Bot, "__call__", fake_call)

    import main
    from bot import db, repo

    async def scenario():
        config, bot, dp = main.build()
        await db.create_tables()
        feed = lambda u: dp.feed_update(bot, u)
        assert config.max_participants == 70

        for u in range(1, 61):
            await feed(tg.msg(u, "/start"))
            await feed(tg.msg(u, f"Name {u}"))
            await feed(tg.msg(u, f"wish {u}"))

        await feed(tg.msg(ADMIN, "/wish 5"))
        assert "wish 5" in tg.last_text()

        await feed(tg.msg(ADMIN, "/fix 40 57"))
        assert "Зафіксовано" in tg.last_text()
        await feed(tg.msg(ADMIN, "/fix 57 40"))
        assert "одне одному" in tg.last_text()
        await feed(tg.msg(ADMIN, "/fix 40 40"))
        assert "❌" in tg.last_text()

        await feed(tg.msg(ADMIN, "/draw"))
        assert "Фіксованих пар: 2" in tg.last_text()
        await feed(tg.cb(ADMIN, "draw:yes"))
        assert "Доставлено: 60/60" in tg.last_text()

        sm = db._session_maker
        async with sm() as s:
            assert (await repo.get_by_id(s, 40)).recipient_id == 57
            assert (await repo.get_by_id(s, 57)).recipient_id == 40

        await feed(tg.msg(ADMIN, "/kick 57"))
        assert "Коло жеребкування відновлено" in tg.last_text()
        async with sm() as s:
            m = {p.id: p.recipient_id for p in await repo.list_participants(s)}
            assert len(m) == 59 and None not in m.values()
            assert sorted(m.values()) == sorted(m)
            assert m[40] != 57
        await db.dispose()

    asyncio.run(scenario())
