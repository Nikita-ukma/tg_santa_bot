import asyncio
import random

import pytest

from bot import db, repo, services
from bot.config import normalize_db_url
from bot.db import Participant
from bot.draw import make_assignment


def _is_single_cycle(mapping: dict[int, int]) -> bool:
    start = next(iter(mapping))
    seen, cur = set(), start
    while cur not in seen:
        seen.add(cur)
        cur = mapping[cur]
    return cur == start and len(seen) == len(mapping)


@pytest.mark.parametrize("n", [3, 4, 10, 70])
def test_assignment_is_valid(n):
    ids = list(range(1, n + 1))
    for seed in range(200):
        m = make_assignment(ids, rng=random.Random(seed))
        assert sorted(m) == ids
        assert sorted(m.values()) == ids  # кожен отримує рівно один подарунок
        assert all(k != v for k, v in m.items())  # ніхто не дарує собі
        assert all(m[v] != k for k, v in m.items())  # немає взаємних пар
        assert _is_single_cycle(m)


def test_assignment_too_few():
    with pytest.raises(ValueError):
        make_assignment([1, 2])


def test_normalize_db_url():
    assert normalize_db_url("postgres://u:p@h/db") == "postgresql+asyncpg://u:p@h/db"
    url = normalize_db_url("postgresql://u:p@h/db?sslmode=require&channel_binding=require")
    assert url == "postgresql+asyncpg://u:p@h/db?ssl=require"
    assert normalize_db_url("sqlite+aiosqlite:///x.db") == "sqlite+aiosqlite:///x.db"


def test_draw_and_kick_repairs_cycle():
    async def scenario():
        sm = db.init_engine("sqlite+aiosqlite:///:memory:")
        await db.create_tables()
        async with sm() as s:
            for i in range(62):
                s.add(Participant(tg_id=1000 + i, full_name=f"P{i}"))
            await s.commit()

            people = await services.run_draw(s)
            assert not await repo.is_registration_open(s)
            assert await repo.is_draw_done(s)
            assert _is_single_cycle({p.id: p.recipient_id for p in people})

            victim = people[5]
            old_santa = await repo.get_santa(s, victim)
            victim_recipient = victim.recipient_id
            changed = await services.remove_participant(s, victim)
            assert [c.id for c in changed] == [old_santa.id]
            santa = changed[0]
            assert santa.recipient_id == victim_recipient

            rest = await repo.list_participants(s)
            assert len(rest) == 61
            assert _is_single_cycle({p.id: p.recipient_id for p in rest})

            await services.reset_draw(s)
            assert not await repo.is_draw_done(s)
        await db.dispose()

    asyncio.run(scenario())


def test_fixed_pair_always_respected():
    ids = list(range(1, 71))
    for seed in range(500):
        m = make_assignment(ids, {40: 57}, rng=random.Random(seed))
        assert m[40] == 57
        assert m[57] != 40
        assert _is_single_cycle(m)


def test_fixed_chain_and_stale_pairs():
    ids = list(range(1, 11))
    m = make_assignment(ids, {1: 2, 2: 3, 99: 5}, rng=random.Random(1))  # 99 не існує
    assert m[1] == 2 and m[2] == 3 and _is_single_cycle(m)


@pytest.mark.parametrize("fixed", [{1: 1}, {1: 2, 3: 2}, {1: 2, 2: 3, 3: 4, 4: 1}])
def test_invalid_fixed_pairs(fixed):
    with pytest.raises(ValueError):
        make_assignment(list(range(1, 6)), fixed)


def test_fixed_pairs_in_db_draw_and_kick():
    async def scenario():
        sm = db.init_engine("sqlite+aiosqlite:///:memory:")
        await db.create_tables()
        async with sm() as s:
            for i in range(70):
                s.add(Participant(tg_id=1000 + i, full_name=f"P{i}"))
            await s.commit()
            await repo.set_fixed_pairs(s, {40: 57, 3: 4})
            await s.commit()
            assert await repo.get_fixed_pairs(s) == {40: 57, 3: 4}

            people = await services.run_draw(s)
            by_id = {p.id: p for p in people}
            assert by_id[40].recipient_id == 57 and by_id[3].recipient_id == 4

            await services.remove_participant(s, by_id[4])
            assert await repo.get_fixed_pairs(s) == {40: 57}
        await db.dispose()

    asyncio.run(scenario())


def _cycles(mapping):
    left, out = set(mapping), []
    while left:
        cur, cyc = next(iter(left)), []
        while cur in left:
            left.discard(cur); cyc.append(cur); cur = mapping[cur]
        out.append(len(cyc))
    return sorted(out)


def test_mutual_pair():
    ids = list(range(1, 71))
    for seed in range(300):
        m = make_assignment(ids, {40: 57, 57: 40}, rng=random.Random(seed))
        assert m[40] == 57 and m[57] == 40
        assert sorted(m.values()) == ids
        assert _cycles(m) == [2, 68]  # пара окремо, решта — одне коло


def test_mutual_pair_kick_splices_partner_back():
    async def scenario():
        sm = db.init_engine("sqlite+aiosqlite:///:memory:")
        await db.create_tables()
        async with sm() as s:
            for i in range(10):
                s.add(Participant(tg_id=2000 + i, full_name=f"P{i}"))
            await s.commit()
            await repo.set_fixed_pairs(s, {4: 7, 7: 4})
            await s.commit()
            people = await services.run_draw(s)
            by_id = {p.id: p for p in people}
            assert by_id[4].recipient_id == 7 and by_id[7].recipient_id == 4

            changed = await services.remove_participant(s, by_id[7])
            assert {c.id for c in changed} >= {4}
            rest = await repo.list_participants(s)
            m = {p.id: p.recipient_id for p in rest}
            assert len(m) == 9 and None not in m.values()
            assert sorted(m.values()) == sorted(m)
            assert _is_single_cycle(m)
            assert await repo.get_fixed_pairs(s) == {}
        await db.dispose()

    asyncio.run(scenario())


def test_one_left_outside_cycles_is_error():
    with pytest.raises(ValueError):
        make_assignment([1, 2, 3], {1: 2, 2: 1})
