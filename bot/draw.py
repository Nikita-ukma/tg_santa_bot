import random
from collections.abc import Sequence

_rng = random.SystemRandom()


def make_assignment(ids: Sequence[int], rng: random.Random | None = None) -> dict[int, int]:
    """Повертає {санта_id: підопічний_id}.

    Учасники перемішуються і з'єднуються в одне велике коло:
    A → B → C → ... → A. Тому ніхто не дарує сам собі, немає
    «взаємних пар» (A↔B) і немає замкнених міні-груп.
    """
    if len(set(ids)) != len(ids):
        raise ValueError("Дублікати учасників")
    if len(ids) < 3:
        raise ValueError("Для жеребкування потрібно щонайменше 3 учасники")
    order = list(ids)
    (rng or _rng).shuffle(order)
    n = len(order)
    return {order[i]: order[(i + 1) % n] for i in range(n)}
