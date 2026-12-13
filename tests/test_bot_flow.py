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
    tg = _setup(monkeypatch)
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


def _setup(monkeypatch):
    monkeypatch.setenv("BOT_TOKEN", "123456:TEST")
    monkeypatch.setenv("ADMIN_IDS", str(ADMIN))
    monkeypatch.setenv("DATABASE_URL", "sqlite+aiosqlite:///:memory:")
    for k in ("WEBHOOK_URL", "RENDER_EXTERNAL_URL", "MAX_PARTICIPANTS"):
        monkeypatch.delenv(k, raising=False)
    tg = FakeTelegram()

    async def fake_call(self, method, request_timeout=None):
        return await tg(self, method)

    monkeypatch.setattr(Bot, "__call__", fake_call)

    # Роутери модульні й прив'язуються до одного диспетчера — для кожного
    # тесту, що будує бота заново, відв'язуємо їх
    from bot.handlers import admin, user
    for r in (admin.router, user.router):
        monkeypatch.setattr(r, "_parent_router", None)
    return tg


def _single_cycle(m: dict[int, int]) -> bool:
    start = next(iter(m))
    seen, cur = set(), start
    while cur not in seen:
        seen.add(cur)
        cur = m[cur]
    return cur == start and len(seen) == len(m)


def test_late_draw_and_export(monkeypatch):
    import csv
    import io

    tg = _setup(monkeypatch)
    import main
    from bot import db, repo, services

    async def scenario():
        _, bot, dp = main.build()
        await db.create_tables()
        feed = lambda u: dp.feed_update(bot, u)
        sm = db._session_maker

        async def register(u):
            await feed(tg.msg(u, "/start"))
            await feed(tg.msg(u, f"Name {u}"))
            await feed(tg.msg(u, f"wish {u}"))

        for u in range(1, 21):
            await register(u)
        await feed(tg.msg(ADMIN, "/draw"))
        await feed(tg.cb(ADMIN, "draw:yes"))
        async with sm() as s:
            before = {p.id: p.recipient_id for p in await repo.list_participants(s)}

        # Двоє новачків після жеребкування
        await feed(tg.msg(ADMIN, "/open"))
        await register(101)
        await register(102)
        await feed(tg.msg(ADMIN, "/close"))
        await feed(tg.msg(101, "🎅 Кому я дарую"))
        assert "організатору" in tg.last_text()

        await feed(tg.msg(ADMIN, "/draw_late"))
        assert "Name 101" in tg.last_text() and "Name 102" in tg.last_text()
        await feed(tg.cb(ADMIN, "late:0:yes"))
        assert "Доставлено: 3/3" in tg.last_text()  # 2 новачки + 1 господар

        async with sm() as s:
            after = {p.id: p.recipient_id for p in await repo.list_participants(s)}
        changed = [pid for pid in before if before[pid] != after[pid]]
        assert len(changed) == 1  # змінився лише один «старий» учасник
        assert _single_cycle(after) and len(after) == 22

        await feed(tg.msg(ADMIN, "/draw_late"))
        assert "Немає нових" in tg.last_text()

        # Експорт
        n_before = len(tg.sent)
        await feed(tg.msg(ADMIN, "/export"))
        assert any(m == "SendDocument" for m, _, _ in tg.sent[n_before:])
        async with sm() as s:
            raw = await services.export_csv(s)
        rows = list(csv.reader(io.StringIO(raw.decode("utf-8-sig"))))
        assert rows[0][0] == "Санта №" and len(rows) == 23
        assert all(r[5] for r in rows[1:])  # у кожного є підопічний
        await db.dispose()

    asyncio.run(scenario())


def test_late_draw_mutual_newcomers_touch_nobody(monkeypatch):
    tg = _setup(monkeypatch)
    import main
    from bot import db, repo

    async def scenario():
        _, bot, dp = main.build()
        await db.create_tables()
        feed = lambda u: dp.feed_update(bot, u)
        sm = db._session_maker
        for u in range(1, 11):
            for t in ("/start", f"Name {u}", "w"):
                await feed(tg.msg(u, t))
        await feed(tg.msg(ADMIN, "/draw"))
        await feed(tg.cb(ADMIN, "draw:yes"))
        async with sm() as s:
            before = {p.id: p.recipient_id for p in await repo.list_participants(s)}
        await feed(tg.msg(ADMIN, "/open"))
        for u in (201, 202):
            for t in ("/start", f"Name {u}", "w"):
                await feed(tg.msg(u, t))
        await feed(tg.msg(ADMIN, "/fix 11 12"))
        assert "/draw_late" in tg.last_text()
        await feed(tg.msg(ADMIN, "/fix 12 11"))
        await feed(tg.msg(ADMIN, "/draw_late"))
        await feed(tg.cb(ADMIN, "late:0:yes"))
        async with sm() as s:
            after = {p.id: p.recipient_id for p in await repo.list_participants(s)}
        assert all(after[k] == v for k, v in before.items())
        assert after[11] == 12 and after[12] == 11
        await db.dispose()

    asyncio.run(scenario())
