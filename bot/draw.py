import random
from collections.abc import Mapping, Sequence

_rng = random.SystemRandom()


def build_chains(ids: Sequence[int], fixed: Mapping[int, int]) -> list[list[int]]:
    """Розбиває учасників на ланцюжки з фіксованих пар.

    Наприклад, фіксовані 40→57 і 57→12 дають ланцюжок [40, 57, 12],
    а кожен учасник без фіксованих пар — окремий ланцюжок [id].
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
    chains = []
    for start in ids:
        if start in recipients:
            continue
        chain, cur = [start], start
        while cur in fixed:
            cur = fixed[cur]
            chain.append(cur)
        chains.append(chain)
    if sum(len(c) for c in chains) != len(ids):
        raise ValueError("Фіксовані пари утворюють замкнене коло")
    return chains


def make_assignment(
    ids: Sequence[int],
    fixed: Mapping[int, int] | None = None,
    rng: random.Random | None = None,
) -> dict[int, int]:
    """Повертає {санта_id: підопічний_id}.

    Учасники з'єднуються в одне велике коло A → B → C → ... → A, тому
    ніхто не дарує сам собі, немає «взаємних пар» (A↔B) і замкнених
    міні-груп. Фіксовані пари (fixed: {санта: підопічний}) гарантовано
    потрапляють у коло, решта порядку — випадкова.
    """
    if len(set(ids)) != len(ids):
        raise ValueError("Дублікати учасників")
    if len(ids) < 3:
        raise ValueError("Для жеребкування потрібно щонайменше 3 учасники")
    # Пари з учасниками, яких уже видалили, просто ігноруємо
    idset = set(ids)
    fixed = {a: b for a, b in (fixed or {}).items() if a in idset and b in idset}

    chains = build_chains(ids, fixed)
    (rng or _rng).shuffle(chains)
    order = [x for chain in chains for x in chain]
    n = len(order)
    return {order[i]: order[(i + 1) % n] for i in range(n)}
