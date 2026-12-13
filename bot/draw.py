import random
from collections.abc import Mapping, Sequence

_rng = random.SystemRandom()


def build_chains(
    ids: Sequence[int], fixed: Mapping[int, int], standalone: bool = True
) -> tuple[list[list[int]], list[list[int]]]:
    """Розбиває учасників за фіксованими парами на:

    - ланцюжки: 40→57→12 дає [40, 57, 12]; учасник без фіксованих пар — [id].
      Їх потім з'єднують у спільне велике коло.
    - замкнені кола: 40→57 і 57→40 дають [40, 57]. Таке коло стає окремою
      групою (вони дарують одне одному), у загальне коло воно не входить.

    standalone=False — ланцюжки вбудовуються в уже наявне коло (дожеребкування),
    тож один учасник поза колами — це нормально.
    Кидає ValueError, якщо фіксовані пари некоректні.
    """
    idset = set(ids)
    for santa, recipient in fixed.items():
        if santa == recipient:
            raise ValueError("Учасник не може дарувати сам собі")
        if santa not in idset or recipient not in idset:
            raise ValueError("Фіксована пара містить неіснуючого учасника")
    if len(set(fixed.values())) != len(fixed):
        raise ValueError("Один учасник не може мати двох Сант")

    recipients = set(fixed.values())
    chains: list[list[int]] = []
    seen: set[int] = set()
    for start in ids:
        if start in recipients:
            continue
        chain, cur = [start], start
        while cur in fixed:
            cur = fixed[cur]
            chain.append(cur)
        chains.append(chain)
        seen.update(chain)

    # Усі, хто лишився, входять у замкнені фіксовані кола
    cycles: list[list[int]] = []
    for start in ids:
        if start in seen:
            continue
        cycle, cur = [], start
        while cur not in seen:
            seen.add(cur)
            cycle.append(cur)
            cur = fixed[cur]
        cycles.append(cycle)

    if standalone and sum(len(c) for c in chains) == 1:
        raise ValueError(
            "Поза фіксованими колами лишається замало учасників для жеребкування"
        )
    return chains, cycles


def make_assignment(
    ids: Sequence[int],
    fixed: Mapping[int, int] | None = None,
    rng: random.Random | None = None,
) -> dict[int, int]:
    """Повертає {санта_id: підопічний_id}.

    Учасники з'єднуються в одне велике коло A → B → C → ... → A, тому
    ніхто не дарує сам собі і немає «взаємних пар» (A↔B). Фіксовані пари
    (fixed: {санта: підопічний}) гарантовано виконуються; якщо вони
    замикаються (наприклад, 40→57 і 57→40), це коло стає окремою групою.
    """
    if len(set(ids)) != len(ids):
        raise ValueError("Дублікати учасників")
    if len(ids) < 3:
        raise ValueError("Для жеребкування потрібно щонайменше 3 учасники")
    # Пари з учасниками, яких уже видалили, просто ігноруємо
    idset = set(ids)
    fixed = {a: b for a, b in (fixed or {}).items() if a in idset and b in idset}

    chains, cycles = build_chains(ids, fixed)
    result: dict[int, int] = {}
    for cycle in cycles:
        for i, x in enumerate(cycle):
            result[x] = cycle[(i + 1) % len(cycle)]

    (rng or _rng).shuffle(chains)
    order = [x for chain in chains for x in chain]
    n = len(order)
    for i in range(n):
        result[order[i]] = order[(i + 1) % n]
    return result
