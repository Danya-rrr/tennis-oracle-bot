"""Спільна інфраструктура тестів: синтетична база Sackmann, ізоляція файлового стану, запуск CLI в процесі.

Жодних справжніх даних, токенів і мережі: усі шляхи пакета (HERE/data/model.json/журнали/токени) на час тесту
переспрямовуються в тимчасову папку, а urllib.request.urlopen замінюється на заглушку.
"""
import contextlib, csv, datetime, io, os, random, sys, tempfile, unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import importlib, pkgutil  # noqa: E402

for _s in (sys.stdout, sys.stderr):                    # як main(): кирилиця не має ламати тест на консолі зі старою кодовою сторінкою
    try:
        _s.reconfigure(errors="replace")
    except (AttributeError, ValueError):
        pass

import itfbot  # noqa: E402
from itfbot import config  # noqa: E402

# Усі модулі пакета імпортуються ДО першої ізоляції: інакше модуль, вперше імпортований під час тесту, запам'ятав би
# шляхи tmp-папки назавжди (константи на кшталт POS_FILE рахуються під час імпорту).
for _m in pkgutil.walk_packages(itfbot.__path__, "itfbot."):
    if not _m.name.endswith("__main__"):
        importlib.import_module(_m.name)

COLS = ["tourney_id", "tourney_name", "surface", "tourney_level", "tourney_date", "winner_name", "loser_name",
        "score", "best_of", "round", "winner_rank", "loser_rank"]
ROUNDS = ["Q1", "Q2", "R32", "R16", "QF", "SF", "F"]
FAV_A, FAV_B = "Anna Blinkova", "Hind Heddar"      # фіксовані гравчині для сценаріїв (A дуже слабка, B дуже сильна)


def future_iso(weekday=None, hour=9, min_days=1):
    """Час старту в майбутньому (UTC, ISO): розклад із минулими датами тепер відсікається як застарілий."""
    d = datetime.date.today() + datetime.timedelta(days=min_days)
    while weekday is not None and d.weekday() != weekday:
        d += datetime.timedelta(days=1)
    return d.strftime(f"%Y-%m-%dT{hour:02d}:00:00")


def make_rows(years=(2022, 2023, 2024, 2025), n_players=120, seed=12345, tournaments=3, per_t=24):
    """Детермінована синтетична база: у кожного гравця прихована сила, переможець визначається сигмоїдою."""
    rnd = random.Random(seed)
    names = [f"Player{chr(65 + i % 26)}{chr(97 + (i // 26) % 26)}{i} Surname{i}" for i in range(n_players)]
    names[0], names[1] = FAV_A, FAV_B
    strength = {n: rnd.gauss(0, 1) for n in names}
    strength[FAV_A], strength[FAV_B] = -2.0, 2.0
    out = {}
    for year in years:
        rows, d, wk = [], datetime.date(year, 1, 3), 0
        while d.year == year:
            surf = ("Clay", "Hard", "Grass")[(wk // 4) % 3]
            for t in range(tournaments):
                pl = rnd.sample(names, 32)
                for m in range(per_t):
                    a, b = rnd.sample(pl, 2)
                    p = 1 / (1 + 2.718 ** (-(strength[a] - strength[b])))
                    w, l = (a, b) if rnd.random() < p else (b, a)
                    dom = abs(strength[w] - strength[l])
                    if rnd.random() < 0.8:
                        sets = []
                        for _ in range(2):
                            lg = min(6, max(0, int(rnd.gauss(3.2 - dom, 2.2))))
                            sets.append("7-6(4)" if lg == 6 else "7-5" if lg == 5 else f"6-{lg}")
                    else:
                        sets = [f"6-{rnd.randint(2, 4)}", f"{rnd.randint(2, 4)}-6", f"10-{rnd.randint(3, 8)}"]
                    sc = " ".join(sets) + (" RET" if rnd.random() < 0.02 else "")
                    rows.append({"tourney_id": f"{year}-{t}", "tourney_name": f"W15 Town{t}", "surface": surf,
                                 "tourney_level": "W15", "tourney_date": d.strftime("%Y%m%d"), "winner_name": w,
                                 "loser_name": l, "score": sc, "best_of": 3, "round": ROUNDS[m % 7],
                                 "winner_rank": rnd.randint(200, 1200), "loser_rank": rnd.randint(200, 1200)})
            d += datetime.timedelta(days=7)
            wk += 1
        out[year] = rows
    return out


def write_db(data_dir, rows_by_year=None):
    os.makedirs(data_dir, exist_ok=True)
    for year, rows in (rows_by_year or make_rows()).items():
        with open(os.path.join(data_dir, f"wta_matches_qual_itf_{year}.csv"), "w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, COLS)
            w.writeheader()
            w.writerows(rows)


def _no_network(*a, **k):
    import urllib.error
    raise urllib.error.URLError("network disabled in tests")


class Sandbox:
    """Переспрямовує кожну строкову константу-шлях усіх модулів itfbot (усе, що починається з HERE) у tmp-папку."""

    def __init__(self, root):
        self.root = root
        self._patches = []

    def __enter__(self):
        here = config.HERE
        for name, mod in list(sys.modules.items()):
            if not name.startswith("itfbot") or mod is None:
                continue
            for attr, val in list(vars(mod).items()):
                if isinstance(val, str) and val.startswith(here) and (len(val) == len(here) or val[len(here)] in "/\\"):
                    new = self.root + val[len(here):]
                    p = mock.patch.object(mod, attr, new)
                    p.start()
                    self._patches.append(p)
        p = mock.patch("urllib.request.urlopen", _no_network)
        p.start()
        self._patches.append(p)
        from itfbot.integrations import telegram as _tg            # без пауз між повідомленнями Telegram у тестах
        p = mock.patch.object(_tg, "TG_PAUSE", 0)
        p.start()
        self._patches.append(p)
        os.makedirs(os.path.join(self.root, "data"), exist_ok=True)
        return self

    def __exit__(self, *exc):
        for p in reversed(self._patches):
            p.stop()
        self._patches.clear()


def run_cli(*argv):
    """Запускає itfbot.cli.main() у процесі. Повертає (код_виходу, stdout, stderr)."""
    from itfbot import cli
    out, err = io.StringIO(), io.StringIO()
    code = 0
    with mock.patch.object(sys, "argv", ["itf_bot.py", *map(str, argv)]), \
            contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            cli.main()
        except SystemExit as e:
            code = e.code if isinstance(e.code, int) else (1 if e.code else 0)
            if isinstance(e.code, str):
                err.write(e.code + "\n")
    return code, out.getvalue(), err.getvalue()


class TmpCase(unittest.TestCase):
    """Кожен тест у власній ізольованій папці (без бази, без моделі)."""

    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.tmp = self._td.name
        self.sb = Sandbox(self.tmp).__enter__()
        self.addCleanup(self._td.cleanup)
        self.addCleanup(self.sb.__exit__, None, None, None)

    def path(self, *p):
        return os.path.join(self.tmp, *p)


_MODEL_CACHE = {}


class ModelCase(unittest.TestCase):
    """Один раз на клас: синтетична база + build у tmp-папці. Дає готові model.json і data/ для тестів оцінки матчів."""
    years = (2022, 2023, 2024, 2025)

    @classmethod
    def setUpClass(cls):
        cls._td = tempfile.TemporaryDirectory()
        cls.tmp = cls._td.name
        cls.sb = Sandbox(cls.tmp).__enter__()
        write_db(os.path.join(cls.tmp, "data"), make_rows(cls.years))
        from itfbot.model import build
        with contextlib.redirect_stdout(io.StringIO()):
            build(64.0, 0.75)

    @classmethod
    def tearDownClass(cls):
        cls.sb.__exit__(None, None, None)
        cls._td.cleanup()

    def path(self, *p):
        return os.path.join(self.tmp, *p)
