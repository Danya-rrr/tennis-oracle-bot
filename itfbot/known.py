"""Проход по истории, в котором прогноз матча видит только результаты, известные до его возможного начала.

ratings.walk применяет результат сразу, а порядок строк базы — дата строки и круг. У Sackmann и ручных записей ITF
дата — неделя турнира, поэтому финал турнира («понедельник») попадал в состояние раньше матча, сыгранного во вторник.
Здесь результат ждёт дня known_by, а матчи идут по дню start; правило дней — tails.span (то же, что в backtest-tails).
Ранние круги той же недели Sackmann тоже не видны: дня матча в базе нет, поэтому это строже рабочего запуска.
Нужен бэктестам и калибровкам; рабочая сборка (model.build) по-прежнему идёт через ratings.walk.
"""
import heapq
from collections.abc import Callable
from functools import partial

from .config import TENDENCY_K
from .core.distributions import CoreCollector
from .core.state import P_H, P_LAST, Core, _date_shift
from .ratings import Elo, Totals
from .tails import QUAL_EARLY, SACK_LAG_2W, WO_LAG, check_snapshot, span

# Дней: результат строки с датой раньше D − EMBARGO известен до самого раннего матча с датой строки D.
EMBARGO = SACK_LAG_2W + QUAL_EARLY

Hook = Callable[[dict, Elo, Totals, float], None]


def train_hi(first: int) -> int:
    """Граница обучения (дата не включительно, РРРРММДД) для проверки матчей с датой строки от first."""
    return _date_shift(first, -EMBARGO)


def walk(matches: list[dict], hook: Hook, k: float = TENDENCY_K, scale: float = 1.0) -> None:
    """Как ratings.walk, но результаты применяются по known_by, а hook вызывается в порядке start, а не строк."""
    elo, tot = Elo(), Totals(k, scale)
    spans = [span(m) for m in matches]
    pending: list[tuple[int, int, dict, float]] = []
    snapshot_at = -1
    for seq, i in enumerate(sorted(range(len(matches)), key=lambda j: spans[j][0])):
        m, (start, known_by) = matches[i], spans[i]
        while pending and pending[0][0] < start:
            day, _, old, p_old = heapq.heappop(pending)
            snapshot_at = max(snapshot_at, day)
            if old["total"] is not None and not old["ret"]:
                tot.update(old["tour"], old["bo"], old["surface"], Totals.pbin(p_old), old["total"], old["w"], old["l"])
            elo.update(old["w"], old["l"], old["surface"], old["ret"])
        check_snapshot(snapshot_at, start)
        p = elo.prob(m["w"], m["l"], m["surface"])
        p_fav = max(p, 1 - p)
        hook(m, elo, tot, p_fav)
        heapq.heappush(pending, (known_by, seq, m, p_fav))


class KnownCore(Core):
    """Core, в котором матчи и неявки ждут дня, когда результат известен (apply_known)."""

    def __init__(self) -> None:
        super().__init__()
        self.snapshot_at = -1
        self._pending: list[tuple[int, int, Callable[[], None]]] = []
        self._seq = 0
        self._seen: set[tuple] = set()

    def _push(self, known_by: int, apply: Callable[[], None]) -> None:
        heapq.heappush(self._pending, (known_by, self._seq, apply))
        self._seq += 1

    def apply_known(self, before: int) -> None:
        """Применить всё, что известно раньше дня before."""
        while self._pending and self._pending[0][0] < before:
            day, _, apply = heapq.heappop(self._pending)
            self.snapshot_at = max(self.snapshot_at, day)
            apply()

    @staticmethod
    def _key(m: dict, day: int) -> tuple:
        return day, m["w"], m["l"], m["gw"] or 0, m["gl"] or 0

    def is_dup(self, m: dict, day: int) -> bool:
        """Повтор строки ищется и среди матчей, ещё не применённых к состоянию."""
        return self._key(m, day) in self._seen

    def walkover(self, loser: str, day: int) -> None:
        self._push(day + WO_LAG, partial(super().walkover, loser, day))

    def observe(self, m: dict, day: int) -> None:
        self._seen.add(self._key(m, day))
        self._push(span(m)[1], partial(self._apply, m, day))

    def _apply(self, m: dict, day: int) -> None:
        """Core.observe рассчитан на неубывающие даты, а строка с датой недели применяется и после более поздних матчей.
        Последние дни игроков не уменьшаются, история остаётся по дням: из неё выпадает самый старый матч."""
        late = [(p, self.prof[p][P_LAST], self.prof[p][P_H][0], self.g[p][2] if p in self.g else 0)
                for p in (m["w"], m["l"]) if p in self.prof and self.prof[p][P_LAST] > day]
        super().observe(m, day)
        for p, last, oldest, rated in late:
            pr = self.prof[p]
            pr[P_LAST] = last
            if p in self.g:
                self.g[p][2] = max(self.g[p][2], rated)
            h = pr[P_H]
            dropped = [] if h[0] is oldest else [oldest]
            pr[P_H] = sorted(dropped + h, key=lambda e: e[0])[len(dropped):]


class KnownCollector(CoreCollector):
    """CoreCollector для known.walk: признаки снимаются с состояния без ещё неизвестных результатов."""

    def __init__(self, **kw) -> None:
        super().__init__(**kw)
        self.C = KnownCore()

    def hook(self, m: dict, elo: Elo, tot: Totals, p_fav: float) -> None:
        start = span(m)[0]
        self.C.apply_known(start)
        check_snapshot(self.C.snapshot_at, start)
        super().hook(m, elo, tot, p_fav)
