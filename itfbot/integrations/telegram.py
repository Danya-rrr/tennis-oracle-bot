"""Telegram: ежедневные прогнозы и сообщения о сбоях (весь текст для чата — на русском, по решению владельца 24.11.2026)."""
import datetime, json, os, sys, time, urllib.request, urllib.error, urllib.parse

from ..config import HERE, JUNIOR_W, PICK_P, REL_BLUE_DOG_N, REL_GREEN, REL_YELLOW
from .. import calibration as _cal
from .. import pick as _pick
from ..core import markets as _mk
from ..core.match import _db_gaps
from ..core.state import _dstr, _me
from ..util import decode_secret, redact


# ---------- Telegram: отчёт ежедневного отбора и сообщение о сбое ----------
TG_TOKEN_FILE = os.path.join(HERE, ".telegram_token")
TG_CHAT_FILE = os.path.join(HERE, ".telegram_chat")
DAY_RU = ("Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс")
TG_PAUSE = 3.2                       # секунд между сообщениями: в группе Telegram ограничивает ≈ 20 сообщений в минуту


def _read_secret(path: str) -> str:
    """Файл токена/чата -> строка; кодировку (UTF-16 из PowerShell, BOM) и пробелы разбирает util.decode_secret. Нет файла — ''."""
    try:
        with open(path, "rb") as f:
            return decode_secret(f.read())
    except OSError:
        return ""


def _tg_conf():
    tok = os.environ.get("TELEGRAM_TOKEN", "").strip()
    chat = os.environ.get("TELEGRAM_CHAT", "").strip()
    if not tok:
        tok = _read_secret(TG_TOKEN_FILE)
    if not chat:
        chat = _read_secret(TG_CHAT_FILE)
    return tok, chat


def _tg_call(tok, method, params):
    req = urllib.request.Request(f"https://api.telegram.org/bot{tok}/{method}", data=urllib.parse.urlencode(params).encode())
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read().decode("utf-8"))


def tg_send(text):
    """Отправляет текст в Telegram (частями до 3 800 символов). -> (удалось ли, пояснение). Никогда не бросает исключение."""
    tok, chat = _tg_conf()
    if not tok or not chat:
        return False, (f"Telegram не настроен: положи токен бота в {TG_TOKEN_FILE}, а номер чата в {TG_CHAT_FILE} "
                       f"(проверка: {_me()} tg-test)")
    text = redact(text, tok)                     # текст ошибок может нести токены и ключи из URL (T-005)
    parts, cur = [], ""
    for ln in text.split("\n"):
        while len(ln) > 3800:
            if cur:                                  # сначала накопленное: иначе длинная строка обгонит предыдущие
                parts.append(cur)
                cur = ""
            parts.append(ln[:3800])
            ln = ln[3800:]
        if len(cur) + len(ln) + 1 > 3800:
            parts.append(cur)
            cur = ln
        else:
            cur = (cur + "\n" + ln) if cur else ln
    if cur:
        parts.append(cur)
    try:
        for p in parts:
            prm = {"chat_id": chat, "text": p, "disable_web_page_preview": "true"}
            try:
                _tg_call(tok, "sendMessage", prm)
            except urllib.error.HTTPError as e:
                if e.code != 429:                    # 429 = «слишком часто»: подождать, сколько просит Telegram, и повторить один раз
                    raise
                try:
                    wait = int(json.loads(e.read().decode("utf-8", "ignore")).get("parameters", {}).get("retry_after", 5))
                except (ValueError, AttributeError):
                    wait = 5
                time.sleep(min(max(wait, 1), 60))
                _tg_call(tok, "sendMessage", prm)
    except urllib.error.HTTPError as e:
        return False, redact(f"Telegram ответил ошибкой {e.code}: {e.read().decode('utf-8', 'ignore')[:200]}", tok)
    except Exception as e:                       # сеть, тайм-аут: отчёт в консоли уже есть, запуск не должен падать из-за Telegram
        return False, redact(f"Нет связи с Telegram: {e}", tok)
    return True, f"отправлено в Telegram (сообщений: {len(parts)})"


def tg_test_cmd(a):
    tok, chat = _tg_conf()
    if not tok:
        sys.exit("Нет токена. 1) В Telegram напиши @BotFather: /newbot, получи токен. 2) Сохрани его:\n"
                 f"   echo ТОКЕН > {TG_TOKEN_FILE}; chmod 600 {TG_TOKEN_FILE}\n3) Напиши боту что угодно и запусти: {_me()} tg-test --find-chat")
    if a.find_chat or not chat:
        try:
            upd = _tg_call(tok, "getUpdates", {})
        except Exception as e:
            sys.exit(redact(f"Не удалось обратиться к Telegram: {e}", tok))
        chats = {}
        for u in upd.get("result", []):
            c = (u.get("message") or u.get("channel_post") or {}).get("chat") or {}
            if c.get("id") is not None:
                chats[c["id"]] = c.get("title") or c.get("username") or c.get("first_name") or ""
        if not chats:
            sys.exit("Бот ещё не видел ни одного сообщения. Напиши ему в Telegram (в группе — /start@логин_бота) и повтори команду.")
        for cid, nm in chats.items():
            print(f"   чат {cid}  ({nm})")
        print(f"Сохрани нужный номер: echo НОМЕР > {TG_CHAT_FILE}   и проверь: {_me()} tg-test")
        return
    ok, msg = tg_send("ITF bot: связь работает. Сюда будут приходить ежедневные прогнозы и сообщения о сбоях.")
    print(("✔ " if ok else "✘ ") + msg)
    if not ok:
        sys.exit(1)


def tg_send_many(msgs):
    """Каждый текст — отдельным сообщением, с паузой (в группе Telegram пропускает ≈ 20 сообщений в минуту).
    -> (удалось ли всё, пояснение). Никогда не бросает исключение."""
    sent = 0
    for i, m in enumerate(msgs):
        if i and TG_PAUSE:
            time.sleep(TG_PAUSE)
        ok, why = tg_send(m)
        if not ok:
            return False, f"{why} (отправлено {sent} из {len(msgs)})"
        sent += 1
    return True, f"отправлено в Telegram (сообщений: {sent})"


def _when_ru(w):
    """'Нд 29.11 10:00' (день недели из расписания) -> 'Вс 29.11 10:00'."""
    w = str(w or "")
    return "Вс" + w[2:] if w.startswith("Нд") else w


def _hhmm(e):
    """Время начала 'ЧЧ:ММ' из строки расписания ('Ср 25.11 11:30'), иначе ''."""
    w = str(e["meta"].get("when", "")).split()
    return w[-1] if w and ":" in w[-1] else ""


_short = _pick.short          # 'Katarina Zavatska' -> 'Zavatska' (функция живёт в pick: ей пользуется и главный выбор)


SUSPECT_GAP = 0.15        # кэф конторы «подозрительно высокий»: P модели выше вероятности по кэфу (1/кэф) на 15 п.п. и больше


def _warns(e: dict) -> list[str]:
    """Предупреждения для сообщения матча (только подача: прогноз и правило не меняются). -> [строка].
    Подозрительно высокий кэф на «меньше L» — предупреждение о риске без самих чисел кэфа (в чате кэфов нет)."""
    out, F, D, day = [], e.get("F") or {}, e.get("D") or {}, e.get("day")
    h = F.get("h") or []
    if day is not None:
        for x in h[-2:][::-1]:                       # запись истории: [день, соперница, победа, геймы, геймы соп., сетов, …, ret, …]
            if len(x) > 9 and x[9] and not x[2] and 0 <= day - x[0] <= 45:
                out.append(f"⚠ Фаворитка снялась по ходу матча {day - x[0]} дн. назад — проверь, не травма ли")
                break
        if h and len(h[-1]) > 5 and 0 <= day - h[-1][0] <= 1 and h[-1][5] >= 3:
            out.append("⚠ Фаворитка " + ("сегодня" if day == h[-1][0] else "вчера") + " играла 3 сета — усталость")
        dh = D.get("h") or []
        if dh and len(dh[-1]) > 9 and dh[-1][9] and not dh[-1][2] and 0 <= day - dh[-1][0] <= 14:
            out.append("⚠ Соперница недавно снялась по ходу матча — матч может не доиграться (правила возврата у конторы свои)")
    if (F.get("m7") or 0) >= 5:
        out.append(f"⚠ Нагрузка: у фаворитки {F['m7']} матчей за 7 дней")
    pc_by = {L: _cal.under(p) for L, p, _pl, _n in e.get("lines") or () if p is not None}
    for b in e.get("bets") or ():
        if b["kind"] == "U" and b["key"] in pc_by and b["odds"] > 1 and pc_by[b["key"]] - 1.0 / b["odds"] >= SUSPECT_GAP:
            out.append(f"⚠ Рынок оценивает «меньше {b['key']:g}» намного ниже модели — проверь новости и состав")
            break
    return out


def full_short(e, tax):
    """Короткий расклад остальных рынков для консоли (T-027, решение владельца 03.12.2026): победа и сеты, фора, счёт
    1-го сета. Вероятности с поправкой T-028 (config.FULL_SHIFT). Порог «от» — только у ставок за сильную (2:0, фора
    сильной): поправка поднимает их пороги, то есть ошибается в осторожную сторону. Это только показ: поправки
    calibration у этих рынков нет, ставкой они не становятся (решение владельца 09.12.2026), «от» — справочный.
    Модель без сетов -> []."""
    if not e.get("full"):
        return []
    fm, fl = e["full"]
    fav, dog = _names(e)
    sw, st = fm["set_w"], fm["sets"]

    def ot(p, p_lo):
        k = _mk.need(p, _mk.pess(p, p_lo), tax)
        return f" (от {k:.2f})" if k and k <= _cal.TABLE_MAX_ODDS else ""

    out = ["РАСКЛАД (с поправкой на 2026; «от» — минимальный кэф, налог учтён; только показ: ставкой не становится, "
           "«от» справочный):",
           f"Победа {fav} {fm['pw']:.0%} · 2:0 {st['2-0']:.0%}{ot(st['2-0'], fl['sets']['2-0'])} · 2:1 {st['2-1']:.0%} · "
           f"{dog} берёт сет {st['2-1'] + st['1-2'] + st['0-2']:.0%} · 3 сета {fm['p3']:.0%}",
           f"Сеты за {fav}: 1-й {sw[0]:.0%} · 2-й {sw[1]:.0%}" + (f" · 3-й (если будет) {sw[2]:.0%}" if sw[2] is not None else "")]
    hs = _mk._pick(_mk.HCP_LINES, lambda h: fm["hcp"][h], 3)
    if hs:
        out.append(f"Фора {fav}: " + " · ".join(f"−{h:g} {fm['hcp'][h]:.0%}{ot(fm['hcp'][h], fl['hcp'][h])}" for h in hs))
    if fm["s1"]:
        out.append("Счёт 1-го сета: " + " · ".join(
            (k.replace("-", ":") if _mk._won(k) else f"{dog} {k.split('-')[1]}:{k.split('-')[0]}") + f" {p:.0%}" for k, p in fm["s1"][:3]))
    return out


def _names(e):
    """(сильная, слабая) для чтения в моменте: фамилии; если совпали — полные имена."""
    f, d = _short(e["fav"]), _short(e["dog"])
    return (f, d) if f.lower() != d.lower() else (e["fav"], e["dog"])


# ---------- сообщение матча без кэфов (решение владельца 08.12.2026; itfbot/pick.py) ----------
def _pct(p: float) -> str:
    """0.864 -> '86 %'; края не округляются в 0 и 100."""
    r = round(100 * p)
    return "<1 %" if r < 1 else ">99 %" if r > 99 else f"{r} %"


def _rng(a: int, b: int) -> str:
    return f"{a}" if a == b else f"{a}–{b}"


def _games(title: str, h: dict | None) -> list[str]:
    """'Всего геймов: ≈17 (чаще 15–19)': медиана и самый узкий отрезок с половиной массы. Пустое распределение -> []."""
    if not h or not any(v > 0 for v in h.values()):
        return []
    return [f"{title}: ≈{_pick.median(h)} (чаще {_rng(*_pick.top_range(h))})"]


def _margin(M: dict | None, fav: str, dog: str) -> list[str]:
    """Фора по геймам по распределению разницы геймов фаворитки минус слабой: кто выигрывает и на сколько."""
    if not M or not any(v > 0 for v in M.values()):
        return []
    m, (a, b) = _pick.median(M), _pick.top_range(M)
    if m == 0:
        return [f"Фора по геймам: ≈ поровну (разница геймов {fav} минус {dog} чаще от {a:+d} до {b:+d})"]
    who, sg = (fav, 1) if m > 0 else (dog, -1)
    lo, hi = sorted((sg * a, sg * b))
    tail = f"чаще {_rng(lo, hi)}" if lo > 0 else f"чаще от {lo:+d} до {hi:+d} в её пользу"
    return [f"Фора по геймам: {who} выигрывает на ≈{abs(m)} ({tail})"]


def _set_line(title: str, pw: float, scores: list, fav: str, dog: str) -> str:
    """'1-й сет: Иванова 84 % (чаще 6:2)': более вероятная победительница сета и её самый вероятный счёт
    (со стороны победительницы)."""
    mine = pw >= 0.5
    who, p = (fav, pw) if mine else (dog, 1.0 - pw)
    sc = next((k for k, _v in scores if _mk._won(k) == mine), None)       # scores — по убыванию вероятности
    if sc is None:
        return f"{title}: {who} {_pct(p)}"
    a, _, b = sc.partition("-")                                          # счёт со стороны фаворитки
    return f"{title}: {who} {_pct(p)} (чаще {a}:{b})" if mine else f"{title}: {who} {_pct(p)} (чаще {b}:{a})"


def _market_lines(fm: dict, fav: str, dog: str) -> list[str]:
    """Все рынки расклада: по каждому — самый вероятный исход и его P (со стороны фаворитки или слабой)."""
    pw, st = fm["pw"], fm["sets"]
    order = sorted(("2-0", "2-1", "1-2", "0-2"), key=lambda k: -st[k])
    out = [f"Победитель: {fav if pw >= 0.5 else dog} {_pct(max(pw, 1.0 - pw))}",
           f"Счёт по сетам: {order[0].replace('-', ':')} — {_pct(st[order[0]])} ("
           + ", ".join(f"{k.replace('-', ':')} — {_pct(st[k])}" for k in order[1:]) + ")",
           f"Сетов: {'2' if fm['p3'] <= 0.5 else '3'} — {_pct(max(fm['p3'], 1.0 - fm['p3']))}",
           f"Гандикап по сетам: {fav} −1.5 — {_pct(st['2-0'])}" if st["2-0"] >= 0.5
           else f"Гандикап по сетам: {dog} +1.5 — {_pct(1.0 - st['2-0'])}",
           _set_line("1-й сет", fm["set_w"][0], fm["s1"], fav, dog),
           _set_line("2-й сет", fm["set_w"][1], fm["s2"], fav, dog)]
    if fm["set_w"][2] is not None:
        p3 = fm["set_w"][2]
        out.append(f"3-й сет, если будет: {fav if p3 >= 0.5 else dog} {_pct(max(p3, 1.0 - p3))}")
    out += _games("Всего геймов", fm.get("T")) + _games(f"Геймы {fav}", fm.get("GF"))
    out += _games(f"Геймы {dog}", fm.get("GD"))
    out += _margin(fm.get("M"), fav, dog)
    out.append(f"Чёт/нечет: {'чёт' if fm['even'] >= 0.5 else 'нечет'} {_pct(max(fm['even'], 1.0 - fm['even']))}")
    return out


def _pick_text(pk) -> str:
    return f"{pk[1]} — {_pct(pk[2])}" if pk else "нет"


def _junior_lines(e: dict) -> list[str]:
    """Пометка юниорских матчей (ev["junior"]) и тот же прогноз без них (ev["alt"])."""
    info, alt = e.get("junior"), e.get("alt")
    if not info:
        return []
    who = ", ".join(f"{_short(n)} ({k}, вес {JUNIOR_W:g})" for n, k in info.items())
    txt = f"🎓 с юниорскими матчами {who}."
    if alt:
        af, ad = _names(alt)
        full = alt.get("full")
        pw = full[0]["pw"] if full else alt["mk"]["pw"]
        T = full[0].get("T") if full else (alt["mk"].get("d") or {}).get("T")
        parts = [f"победитель {af if pw >= 0.5 else ad} {_pct(max(pw, 1.0 - pw))}"]
        if T:
            parts.append(f"≈{_pick.median(T)} геймов")
        parts.append(f"выбор «{_pick_text(_pick.main_pick(alt))}»")
        txt += " Без них: " + ", ".join(parts)
    return [txt]


PICK_CAVEAT = "заход ≠ выгода: прибыльность не доказана, сверь с кэфом"      # у главного выбора нет кэфа: P — не ценность


def _match_msg(e: dict) -> str:
    """Сообщение матча (решение владельца 08.12.2026): все рынки, как у конторы, БЕЗ кэфов — что вероятнее всего
    и с какой вероятностью; рейтинг надёжности данных пары; один главный выбор (pick.main_pick). Строки — из расклада
    с поправкой T-028 (ev["full"][0]); старая модель без сетов — только тотал и главный выбор."""
    m = e["meta"]
    fav, dog = _names(e)
    score, col, why = _pick.reliability(e)
    jn = e.get("junior") or {}
    mf, md = (" 🎓" if e["fav"] in jn else ""), (" 🎓" if e["dog"] in jn else "")
    out = [f"{col} {score}/100 · {_hhmm(e) or _when_ru(m.get('when', ''))} · {str(m.get('t', ''))[:30]}"
           f"{' · квалификация' if e.get('qual') else ''}",
           f"{fav.upper()} (сильная){mf} — {dog} (слабая){md}"]
    if e.get("full"):
        out += _market_lines(e["full"][0], fav, dog)
    else:
        out += _games("Всего геймов", ((e.get("mk") or {}).get("d") or {}).get("T"))
    pk = _pick.main_pick(e)
    out += ["", f"➡ ГЛАВНЫЙ ВЫБОР: {_pick_text(pk)}" if pk
            else f"➡ Главного выбора нет: ни один рынок не набрал {PICK_P:.0%}"]
    if pk:
        out.append(PICK_CAVEAT)
    out += _junior_lines(e) + _warns(e)
    if col != _pick.GREEN and why:
        out.append("ℹ Рейтинг снижен: " + "; ".join(why))
    return "\n".join(out)


TG_MAX_MATCHES = 15


def _start_key(e: dict) -> tuple[float, str]:
    return (e["meta"].get("ts") or float("inf"), _hhmm(e))


def _tg_select(top: list[dict]) -> tuple[list[dict], dict]:
    """Матчи для чата (решение владельца 08.12.2026, заменяет «только 🟢» от 30.11.2026): все отобранные, включая 🔵
    и 🔴, но не больше TG_MAX_MATCHES — по группам 🟢, 🟡, 🔵, 🔴, внутри с наибольшим рейтингом, затем раньше по
    времени; показ — в порядке начала. -> (матчи, id -> pick.reliability)."""
    rel = {id(e): _pick.reliability(e) for e in top}
    best = sorted(top, key=lambda e: (_pick.COLORS.index(rel[id(e)][1]), -rel[id(e)][0], _start_key(e)))
    return sorted(best[:TG_MAX_MATCHES], key=_start_key), rel


def _names_ru(named: dict[str, list[tuple[str, str, int]]] | None) -> list[str]:
    """Строки сводки об именах расписания, которых нет в базе, но есть похожее написание (name_links.hints): кандидат и
    команда name-link. Бот кандидата не подставляет, решение записывает владелец. Без кандидатов — []."""
    if not named:
        return []
    out = [f"❓ Имена под вопросом: {len(named)} — нет в базе, есть похожее написание; модель считает их новичками. "
           "Проверь и запиши решение до прогноза:"]
    for nm, found in named.items():
        alts = "; ".join(f"«{n}» ({k} м.{', отличие в 1 букву' if t == 'B' else ''})" for n, t, k in found[:3])
        first = found[0][0]
        out.append(f"• «{nm}» — похоже на {alts}. Та же: name-link \"{nm}\" \"{first}\"; "
                   f"другая: name-link \"{nm}\" \"{first}\" --other")
    return out


def _tg_messages(st: dict, top: list[dict], n_weak: int, n_out: int, ctx: dict, tax: float, today: int,
                 names: dict[str, list[tuple[str, str, int]]] | None = None) -> list[str]:
    """Сводка дня (первое сообщение) + по сообщению на матч в порядке начала. -> [текст, ...].
    n_weak, n_out, tax остаются в подписи для вызова из core_cmds: в сообщениях без кэфов они не нужны.
    names — имена под вопросом (core_cmds.name_hints): строки в сводке, только если они есть."""
    late = today - ctx["day"]
    sel, rel = _tg_select(top)
    head = [f"🎾 ITF · прогнозы на {DAY_RU[datetime.date.fromordinal(today).weekday()]} {_dstr(today)[:5]}",
            f"В расписании {st.get('усього', 0)} матчей, в прогнозе {len(top)}"
            + (f" (начало раньше --from: {st['раніше --from']}, не оценивались)" if st.get("раніше --from") else "")]
    if late > 10:
        head.append(f"⚠ База заканчивается {_dstr(ctx['day'])} ({late} дн. назад): свежую форму модель не видит")
    gaps = _db_gaps(ctx)
    if gaps:
        head.append(f"⚠ В базе почти нет матчей за {gaps}")
    head += _names_ru(names)
    if not sel:
        head.append("Подходящих пар «сильная против слабой» нет — по этому расписанию прогнозов нет.")
        return ["\n".join(head)]
    head.append("")
    head += [f"{rel[id(e)][1]} {rel[id(e)][0]} {_hhmm(e) or '—'} {_short(e['fav'])} — {_short(e['dog'])}" for e in sel]
    if len(top) > len(sel):
        head.append(f"… и ещё {len(top) - len(sel)} ниже по цвету и рейтингу (в консоли и журнале)")
    head += ["",
             f"Рейтинг — надёжность данных о паре, а не вероятность: 🟢 от {REL_GREEN}, 🟡 {REL_YELLOW}–{REL_GREEN - 1}, "
             f"🔴 ниже {REL_YELLOW}.",
             f"🔵 — у слабой меньше {REL_BLUE_DOG_N} матчей: свой расчёт рейтинга, на истории такие «меньше» заходили "
             "реже прогноза.",
             "Строки матча — вероятности отдельных рынков, а не один связный сценарий.",
             "⚠ — проверь перед ставкой. Ставки делаешь только ты."]
    return ["\n".join(head)] + [_match_msg(e) for e in sel]
