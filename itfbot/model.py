"""Побудова і завантаження model.json (build, load_model), таблиці дебютанток."""
import json, os, sys
from collections import defaultdict

from .config import DQ_FILE, MODEL_FILE, TENDENCY_K
from .core.distributions import CoreCollector, core_finish
from .core.state import _dstr
from .data import load_matches
from .dataquality import build_block as build_dq_block
from .dominance import DOM_NAMES, DomCollector, _pu_from_dist, _state_label
from .ratings import Elo, Totals, walk
from .util import atomic_write


class ModelIntegrityError(Exception):
    """Файл моделі чи dq відсутній, пошкоджений або не збігається з очікуваним SHA (контур A: відмова до розбору)."""


class ModelFrozen(Exception):
    """Перебудова робочої моделі заборонена: заморожування ON або його стан INCONSISTENT (план §3.2, §3.6)."""

    def __init__(self, st):
        self.status, self.reasons = st["status"], st["reasons"]
        super().__init__(f"model.json заморожено (стан {st['status']})" + (": " + "; ".join(st["reasons"]) if st["reasons"] else "")
                         + ("" if st["status"] == "ON" else ". Перевірка: model-freeze / model-verify"))


def _freeze_state():
    from .expguard import freeze_state            # пізній імпорт: expguard не імпортує model, циклу немає
    return freeze_state()


def build_or_skip(a, out=print):
    """Точки виклику build у auto/apify (план §3.6): --no-build -> пропуск; заморожування ON -> «пропущено» і робота далі;
    INCONSISTENT -> зупинка (стан заморожування невідомий). -> True, якщо модель перебудовано."""
    if getattr(a, "no_build", False):
        out("   --no-build: модель не перебудовую")
        return False
    try:
        build(a.tendency_k, a.shift_scale)
        return True
    except ModelFrozen as e:
        if e.status == "ON":
            out("   Модель заморожено (model-freeze): перебудову пропущено")
            return False
        raise SystemExit(str(e))


def build(k=TENDENCY_K, scale=1.0, model_path=None, dq_path=None, until=None, data_dir=None, identity=True):
    """Збірка model.json і dq.json. Без нових аргументів — рівно як до контуру A (ті самі файли, ті самі рядки).
    Контур A (план §3.3, §3.4): model_path/dq_path — куди писати (версії реєстру; MODEL_FILE не чіпається); data_dir — тека
    знімка даних (RA11); until — ретроспективна відсічка 'РРРР-ММ-ДД' (класи L §3.3, турнір цілком, строго L < until);
    identity — як у load_matches. -> статистика відсічки (для реєстру) або None без until.
    Ціль — робоча модель (model_path і dq_path не задано): при заморожуванні ON або INCONSISTENT — ModelFrozen ДО читання даних."""
    if model_path is None and dq_path is None:
        fs = _freeze_state()
        if fs["status"] != "OFF":
            raise ModelFrozen(fs)
    wo = []
    matches = load_matches(wo_out=wo, identity=identity, data_dir=data_dir)
    cut = None
    if until is not None:
        from .k4match import until_filter
        cut = until_filter(until, data_dir=data_dir)
        matches = [m for m in matches if cut["keep"](m)]
        wo[:] = [x for x in wo if cut["keep_wo"](x)]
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
        s_ = core["state"]
        print(f"Core Engine: навчено на {core['n']} жіночих матчах{' рівня ITF' if core['itf_only'] else ''} | профілів {len(s_['prof'])}, "
              f"активних гравчинь {s_['n_active']} | база до {_dstr(s_['day'])}" + (f" | дублікатів пропущено {s_['dups']}" if s_["dups"] else ""))
    else:
        print("Core Engine: замало жіночих матчів, блок не зібрано")
    mp, dp = model_path or MODEL_FILE, dq_path or DQ_FILE
    with atomic_write(mp, "w") as f:
        json.dump({"elo": elo.dump(), "totals": tot.dump(), "pt": pt, "deb": _deb_table(matches), "core": core}, f)
    with atomic_write(dp, "w") as f:                           # окремий файл: model.json лишається байт-у-байт сумісним зі старим форматом
        json.dump(build_dq_block(matches), f)
    n_tot = sum(1 for m in matches if m["total"] is not None and not m["ret"])
    print(f"Матчів: {len(matches)} (з повним рахунком для тоталів: {n_tot}) | гравців: {len(elo.r)}")
    print("Модель збережена:", mp)
    if cut is None:
        return None
    return {"until": until, "rows": cut["rows"], "matches_used": len(matches), "wo_used": len(wo),
            "db_end": max(m["date"] for m in matches)}


_DEB = {}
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


def _deb_lookup(tour, known, new_n):
    """(розподіл геймів, скільки матчів у вибірці, як часто досвідчена вигравала) або None."""
    wr = (_DEB.get("wr") or {}).get(known)
    if wr is None:
        return None
    key = f"{tour}|{_deb_band(wr)}|{0 if new_n == 0 else 1}"
    h = (_DEB.get("hist") or {}).get(key)
    if not h or sum(h.values()) < 150:
        return None
    z = sum(h.values())
    ww = _DEB["wins"][key]
    return {int(t): c / z for t, c in h.items()}, z, ww[0] / ww[1], wr


def _pick_line(d, target=0.62):
    """Найнижча лінія, де Under заходить не рідше target."""
    for L in (13.5, 14.5, 15.5, 16.5, 17.5, 18.5, 19.5, 20.5, 21.5):
        if _pu_from_dist(d, L) >= target:
            return L
    return None


def _read_dq(path=None, strict=False):
    """Без аргументів — як до контуру A (відсутній чи пошкоджений dq.json -> None). strict=True (версії реєстру,
    заморожування; N12) — відмова ModelIntegrityError замість мовчазного None."""
    p = path or DQ_FILE
    try:
        with open(p) as f:
            return json.load(f)
    except (OSError, ValueError) as e:
        if strict:
            raise ModelIntegrityError(f"{os.path.basename(p)}: файл якості даних відсутній або пошкоджений ({e.__class__.__name__})")
        return None


def read_model(model_path, dq_path, expect=None):
    """Контур A: обидва файли читаються як байти ОДИН раз; SHA рахується з тих самих байтів і (якщо expect = {model_sha256,
    dq_sha256}) звіряється ДО розбору JSON. Відсутній, пошкоджений або інший файл — ModelIntegrityError. Глобальний стан
    модуля не змінюється (основна модель і тінь M0 в одному процесі не заважають одна одній).
    -> {"model": dict, "dq": dict, "model_sha256", "dq_sha256"}."""
    import hashlib
    out = {}
    for key, p in (("model", model_path), ("dq", dq_path)):
        try:
            with open(p, "rb") as f:
                b = f.read()
        except OSError as e:
            raise ModelIntegrityError(f"{key}: файл {os.path.basename(str(p))} недоступний ({e.__class__.__name__})")
        sha = hashlib.sha256(b).hexdigest()
        if expect is not None and expect.get(f"{key}_sha256") != sha:
            raise ModelIntegrityError(f"{key}: SHA-256 {sha[:16]}… не збігається з очікуваним {str(expect.get(f'{key}_sha256'))[:16]}…; розбір не виконано")
        try:
            out[key] = json.loads(b.decode("utf-8"))
        except ValueError:
            raise ModelIntegrityError(f"{key}: файл {os.path.basename(str(p))} пошкоджено (не JSON)")
        out[f"{key}_sha256"] = sha
    if not isinstance(out["model"], dict) or not all(k in out["model"] for k in ("elo", "totals")):
        raise ModelIntegrityError("model: файл не від цієї версії бота (немає elo/totals)")
    return out


def load_model(path=None, dq_path=None, expect=None):
    """Без аргументів — як до контуру A (model.json, dq.json; dq необов'язковий). З явними шляхами (версії реєстру) —
    перевірене завантаження read_model: обидва файли обов'язкові, SHA до розбору."""
    global _DEB, _CORE_RAW, _DQ_RAW
    if path is not None or dq_path is not None or expect is not None:
        r = read_model(path or MODEL_FILE, dq_path or DQ_FILE, expect)
        d = r["model"]
        try:
            elo, tot, pt = Elo.load(d["elo"]), Totals.load(d["totals"]), d.get("pt", {})
        except (ValueError, KeyError, TypeError, AttributeError):
            raise ModelIntegrityError("model: структура не від цієї версії бота")
        _DEB, _CORE_RAW, _DQ_RAW = d.get("deb") or {}, d.get("core"), r["dq"]
        return elo, tot, pt
    fs = _freeze_state()
    if fs["status"] == "INCONSISTENT":
        sys.exit("Стан заморожування моделі невідомий (INCONSISTENT): " + "; ".join(fs["reasons"]) + ". Робота зупинена")
    if fs["status"] == "ON":                      # обидва файли — байтами, SHA з model_freeze.json/реєстру ДО розбору
        fz = fs["freeze"]
        try:
            return load_model(MODEL_FILE, DQ_FILE, {"model_sha256": fz["model_sha256"], "dq_sha256": fz["dq_sha256"]})
        except ModelIntegrityError as e:
            sys.exit(f"Заморожена модель {fz.get('label')}: {e}. Робота зупинена")
    if not os.path.exists(MODEL_FILE):
        sys.exit("Немає моделі. Спочатку: python3 itf_bot.py build")
    try:
        with open(MODEL_FILE) as f:
            d = json.load(f)
        elo, tot, pt = Elo.load(d["elo"]), Totals.load(d["totals"]), d.get("pt", {})
    except (ValueError, KeyError, TypeError, AttributeError):
        sys.exit("model.json пошкоджено або не від цієї версії бота. Перебудуй: python3 itf_bot.py build")
    _DEB = d.get("deb") or {}
    _CORE_RAW = d.get("core")
    _DQ_RAW = _read_dq()
    return elo, tot, pt
