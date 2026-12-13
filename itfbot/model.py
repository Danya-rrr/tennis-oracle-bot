"""Побудова і завантаження model.json (build, load_model), таблиці дебютанток."""
import hashlib, json, os, shutil, sys
from collections import defaultdict
from pathlib import Path

from .config import DATA_DIR, DQ_FILE, MODEL_FILE, NAME_LINKS_FILE, TENDENCY_K
from .core.distributions import CoreCollector, core_finish
from .core.state import _dstr
from .cutoff import until_filter
from .data import base_problems, load_matches, merge_copies
from .dataquality import build_block as build_dq_block
from .dominance import DOM_NAMES, DomCollector, _state_label
from .ratings import Elo, Totals, walk
from .util import atomic_write, journal_lock


def _inputs() -> list[Path]:
    files = sorted(Path(DATA_DIR).glob("*.csv"))
    if os.path.isfile(NAME_LINKS_FILE):
        files.append(Path(NAME_LINKS_FILE))
    return files


def input_digest() -> str:
    """Контрольна сума входів build, незалежна від шляху до копії та закінчень рядків коду."""
    base = Path(__spec__.origin).parent
    code = [base / (name + ".py") for name in (
        "config", "model", "util", "cutoff", "data", "dataquality", "name_links", "ratings", "dominance")]
    code += sorted((base / "core").glob("*.py"))
    hashes = []
    for path in code:
        content = path.read_bytes().replace(b"\r\n", b"\n")
        hashes.append((path.relative_to(base).as_posix(), hashlib.sha256(content).hexdigest()))
    for path in _inputs():
        with path.open("rb") as f:
            hashes.append((path.name, hashlib.file_digest(f, "sha256").hexdigest()))
    return hashlib.sha256(json.dumps(hashes).encode()).hexdigest()


def _generation(path: str) -> dict:
    """Заголовок перед великими блоками, без завантаження всієї моделі."""
    with open(path, encoding="utf-8") as f:
        head = f.read(512)
    if not head.startswith('{"generation": '):
        return {}
    gen, _ = json.JSONDecoder().raw_decode(head, len('{"generation": '))
    return gen if isinstance(gen, dict) else {}


def needs_build(path: str | None = None) -> bool:
    try:
        mp = path or MODEL_FILE
        stamp = os.path.getmtime(mp)
        if any(f.stat().st_mtime > stamp for f in _inputs()):
            return True
        gen = _generation(mp)
        return not gen or gen != _generation(DQ_FILE) or gen.get("inputs") != input_digest()
    except (OSError, ValueError):
        return True


def _save_pair(mp: str, dp: str, payload: dict, quality: dict, generation: dict, inputs: str) -> None:
    """Модель публікується останньою. До цього зберігаємо сумісну копію dq навіть на випадок зупинки процесу."""
    with journal_lock(str(mp)):
        if inputs != input_digest():
            raise SystemExit("Вхідні дані змінилися під час build. Повтори збирання моделі.")
        prev = str(dp) + ".prev"
        try:
            compatible = _generation(mp) == _generation(dp)
        except (FileNotFoundError, ValueError):
            compatible = False
        if compatible:
            with open(dp, "rb") as old, atomic_write(prev, "wb") as saved:
                shutil.copyfileobj(old, saved)
        with atomic_write(mp) as model_out:
            json.dump({"generation": generation, **payload}, model_out)
            with atomic_write(dp) as dq_out:
                json.dump({"generation": generation, **quality}, dq_out)


def build_or_skip(a, out=print):
    """Перебудова після нових результатів (auto, cito, fill), якщо не задано --no-build. -> True, якщо перебудовано."""
    if getattr(a, "no_build", False):
        out("   --no-build: модель не перебудовую")
        return False
    build(a.tendency_k, a.shift_scale)
    return True


def build(k=TENDENCY_K, scale=1.0, model_path=None, dq_path=None, until=None):
    """Збірка model.json і dq.json з data/. model_path/dq_path — куди писати замість робочих файлів; until ('РРРР-ММ-ДД') —
    відсічка без витоку (cutoff.py) для бектесту на реальних кефах."""
    inputs = input_digest()
    generation = {"inputs": inputs, "k": k, "scale": scale, "until": until}
    wo, rep = [], {}
    matches = load_matches(wo_out=wo, report=rep)
    errs, warns = base_problems(rep)
    for w_ in warns:
        print(f"⚠ База: {w_}")
    if errs:                                  # модель без цілого файлу вийшла б мовчки гіршою: краще лишити попередню
        sys.exit("База не пройшла перевірку, model.json не перебудовано:\n  " + "\n  ".join(errs)
                 + "\nВиправ або прибери ці файли з data/ і запусти build ще раз.")
    if until is not None:
        cut = until_filter(until)
        matches = [m for m in matches if cut["keep"](m)]
        wo[:] = [x for x in wo if cut["keep_wo"](x)]
    cp = merge_copies(matches, wo)              # після відсічки: копія з імпорту не губиться разом з відрізаним рядком Sackmann
    if until is not None:
        # Ідентичність зрізу також не має залежати від пізніших результатів.
        digest = hashlib.sha256()
        for row in matches:
            digest.update(repr(row).encode())
        digest.update(repr(wo).encode())
        generation["inputs"] = digest.hexdigest()
    if cp.get("exact"):
        print(f"База: точних повторів в архіві відкинуто {cp['exact']}")
    if cp["renamed"] or cp["fs_copies"] or cp["abbrev"] or cp["fs_twins"] or cp["fs_reordered"]:
        pairs = lambda xs: ": " + ", ".join(f"{a_} -> {b_}" for a_, b_ in xs[:12]) + (" …" if len(xs) > 12 else "") \
            if xs else ""
        print(f"База: копій матчів з імпорту відкинуто {cp['fs_copies']}; імена з іншим порядком слів об'єднано "
              f"{len(cp['renamed'])}{pairs(cp['renamed'])}; скорочені записи з повною тезкою {len(cp['abbrev'])}"
              f"{pairs(cp['abbrev'])}; копій імпорт-імпорт {len(cp['fs_twins'])}; копій Sackmann з іншим порядком сетів "
              f"{len(cp['fs_reordered'])}")
        for d, w, l_, drop, keep in (cp["fs_twins"] + cp["fs_reordered"])[:5]:
            print(f"  копія {d} {w} — {l_}: {drop} -> лишається {keep}")
    _print_links(cp)
    if not matches:
        sys.exit("Немає даних. Спочатку: python3 itf_bot.py download")
    gs = defaultdict(lambda: [0, 0.0])

    def ghook(m, elo, tot, p_fav):
        if m["gw"] is None or m["ret"] or elo.n[m["w"]] < 10 or elo.n[m["l"]] < 10:
            return
        p = elo.prob(m["w"], m["l"], m["surface"])
        tg = m["gw"] + m["gl"]
        share = m["gw"] / tg if p >= 0.5 else m["gl"] / tg
        c = gs[f'{m["tour"]}|{min(int((p_fav - 0.5) * 20), 9)}']
        c[0] += 1; c[1] += share

    dc = DomCollector(None)
    cc = CoreCollector(wo=wo, itf_only=sum(1 for m in matches if m["tour"] == "W" and m["itf"]) >= 50000)

    lh = defaultdict(lambda: defaultdict(int))

    def lhook(m, elo, tot, p_fav):
        if (m["ret"] or m["bo"] != 3 or m["total"] is None or not m["sets"] or len(m["sets"]) < 2
                or elo.n.get(m["w"], 0) < 5 or elo.n.get(m["l"], 0) < 5):
            return
        fav_w = elo.prob(m["w"], m["l"], m["surface"]) >= 0.5
        f1, o1 = m["sets"][0] if fav_w else (m["sets"][0][1], m["sets"][0][0])
        pb = min(int((p_fav - 0.5) * 10), 4)
        lh[f'{m["tour"]}|{_state_label(f1, o1)}|{pb}'][m["total"]] += 1
        lh[f'{m["tour"]}|0|{pb}'][m["total"]] += 1

    def both(m, elo, tot, p_fav):
        ghook(m, elo, tot, p_fav)
        dc.hook(m, elo, tot, p_fav)
        lhook(m, elo, tot, p_fav)
        cc.hook(m, elo, tot, p_fav)

    elo, tot, pt = walk(matches, both, k=k, scale=scale)
    tot.gshare = {k_: v for k_, v in gs.items()}
    tot.live_hist = {k_: {str(t): c for t, c in v.items()} for k_, v in lh.items()}
    wd = dc.fit()
    if wd:
        tot.dom = {"w": [wd[i] for i in range(dc.K)], "form": dc.form, "n": dc.n}
        print("Модель домінування навчена на", dc.n, "матчах: " + ", ".join(f"{DOM_NAMES[i]}={wd[i]:+.3f}" for i in range(dc.K)))
    core = core_finish(cc)
    if core:
        core["merged"] = dict(cp["renamed"] + cp["abbrev"] + cp["linked"])   # розклад пише «Mediorreal A. V.»
        s_ = core["state"]
        print(f"Core Engine: навчено на {core['n']} жіночих матчах{' рівня ITF' if core['itf_only'] else ''} | профілів {len(s_['prof'])}, "
              f"активних гравчинь {s_['n_active']} | база до {_dstr(s_['day']) if s_['day'] else '— (жіночих матчів немає)'}"
              + (f" | дублікатів пропущено {s_['dups']}" if s_["dups"] else ""))
    else:
        print("Core Engine: замало жіночих матчів, блок не зібрано")
    mp, dp = model_path or MODEL_FILE, dq_path or DQ_FILE
    payload = {"elo": elo.dump(), "totals": tot.dump(), "pt": pt, "deb": _deb_table(matches), "core": core}
    _save_pair(mp, dp, payload, build_dq_block(matches), generation, inputs)
    n_tot = sum(1 for m in matches if m["total"] is not None and not m["ret"])
    print(f"Матчів: {len(matches)} (з повним рахунком для тоталів: {n_tot}) | гравців: {len(elo.r)}")
    print("Модель збережена:", mp)


_CORE_RAW = None             # блок Core Engine з model.json (заповнює load_model)
_DQ_RAW = None               # блок якості даних (покриття бази, історії гравчинь); None у старих model.json
DEB_EXP, DEB_NEW = 30, 2     # "досвідчена" = від 30 матчів у базі; "новачка" = не більше 2


def _deb_band(wr):
    return 0 if wr < 0.45 else 1 if wr < 0.55 else 2 if wr < 0.65 else 3


def _deb_table(matches):
    """Історія матчів 'досвідчена проти новачки': гістограми кількості геймів за силою досвідченої та досвідом новачки.
    Саме такі пари дають розгроми 6:0 6:1. Рахується без підглядання: тільки те, що було відомо ДО матчу."""
    n, w = defaultdict(int), defaultdict(int)
    hist, wins = defaultdict(lambda: defaultdict(int)), defaultdict(lambda: [0, 0])
    for m in matches:
        a, b = m["w"], m["l"]
        if m["date"] >= 20150101 and m["total"] is not None and not m["ret"] and m.get("bo", 3) == 3:
            for exp, new, ew in ((a, b, 1), (b, a, 0)):
                if n[exp] >= DEB_EXP and n[new] <= DEB_NEW:
                    key = f"{m['tour']}|{_deb_band(w[exp] / n[exp])}|{0 if n[new] == 0 else 1}"
                    hist[key][m["total"]] += 1
                    wins[key][0] += ew; wins[key][1] += 1
        n[a] += 1; n[b] += 1; w[a] += 1
    return {"hist": {k: dict(v) for k, v in hist.items()}, "wins": dict(wins),
            "wr": {p: round(w[p] / n[p], 3) for p in n if n[p] >= DEB_EXP}}


def _read_dq(generation: dict | None = None) -> dict | None:
    """Змішані версії не використовуємо. Старі збірки без generation сумісні між собою."""
    for path in (DQ_FILE, DQ_FILE + ".prev"):
        try:
            with open(path) as f:
                dq = json.load(f)
            if isinstance(dq, dict) and dq.get("generation") == generation:
                if path != DQ_FILE:
                    print("⚠ Незавершений build, використано попередній dq.json. Повтори build.")
                return dq
        except (OSError, ValueError):
            continue
    if generation:
        print("⚠ Немає сумісного dq.json. Оцінка якості даних недоступна, повтори build.")
    return None


def read_model(model_path):
    """-> (elo, totals, pt, увесь розібраний словник). Глобальний стан модуля не змінюється."""
    with open(model_path) as f:
        d = json.load(f)
    return Elo.load(d["elo"]), Totals.load(d["totals"]), d.get("pt", {}), d


def _print_links(cp: dict) -> None:
    """Звіт build про рішення власника name-link: склеєні пари, відмови з причиною (написання, яких у базі немає, —
    лише числом: name-link зазвичай пише ім'я з розкладу) і пари з матчами в один день."""
    links, skipped, day = cp.get("linked") or [], cp.get("linked_skipped") or [], cp.get("linked_same_day") or []
    if links:
        print(f"Рішення власника (name-link): склеєно {len(links)}: " + ", ".join(f"{a} -> {b}" for a, b in links[:12])
              + (" …" if len(links) > 12 else ""))
    absent = [s for s in skipped if s[2] == f"«{s[0]}» немає в жіночій частині бази"]
    for x, y, why in (s for s in skipped if s not in absent):
        print(f"⚠ name-link не склеєно «{x}» -> «{y}»: {why}")
    if absent:
        print(f"name-link: {len(absent)} рішень про написання, яких у базі немає (діють для розкладу й ручного вводу)")
    for x, y, days in day:
        print(f"⚠ name-link «{x}» / «{y}»: матчі в один день ({len(days)}: {', '.join(map(str, days[:3]))}) — перевір")


def merged_names() -> dict[str, str]:
    """Карта злиття імен з робочої моделі (core.merged): журнали писали імена за нею. Немає моделі чи ключа — {}."""
    if _CORE_RAW is not None:
        return dict(_CORE_RAW.get("merged") or {})
    try:
        with open(MODEL_FILE, encoding="utf-8") as f:
            return dict((json.load(f).get("core") or {}).get("merged") or {})
    except (OSError, ValueError, AttributeError):
        return {}


def load_model():
    global _CORE_RAW, _DQ_RAW
    if not os.path.exists(MODEL_FILE):
        sys.exit("Немає моделі. Спочатку: python3 itf_bot.py build")
    try:
        elo, tot, pt, d = read_model(MODEL_FILE)
    except (ValueError, KeyError, TypeError, AttributeError):
        sys.exit("model.json пошкоджено або не від цієї версії бота. Перебудуй: python3 itf_bot.py build")
    _CORE_RAW = d.get("core")
    _DQ_RAW = _read_dq(d.get("generation"))
    return elo, tot, pt
