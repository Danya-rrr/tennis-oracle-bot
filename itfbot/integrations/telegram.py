"""Telegram: ежедневные прогнозы и сообщения о сбоях (весь текст для чата — на русском, по решению владельца 24.11.2026)."""
import datetime, json, os, sys, time, urllib.request, urllib.error, urllib.parse

from ..config import HERE, ODDS_HI, ODDS_LO
from .. import calibration as _cal
from .. import multis as _multis
from ..core import markets as _mk
from ..core.match import _db_gaps
from ..core.state import _dstr, _me
from ..util import redact


# ---------- Telegram: отчёт ежедневного отбора и сообщение о сбое ----------
TG_TOKEN_FILE = os.path.join(HERE, ".telegram_token")
TG_CHAT_FILE = os.path.join(HERE, ".telegram_chat")
DAY_RU = ("Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс")
TG_PAUSE = 3.2                       # секунд между сообщениями: в группе Telegram ограничивает ≈ 20 сообщений в минуту


def _tg_conf():
    tok = os.environ.get("TELEGRAM_TOKEN", "").strip()
    chat = os.environ.get("TELEGRAM_CHAT", "").strip()
    if not tok and os.path.exists(TG_TOKEN_FILE):
        tok = open(TG_TOKEN_FILE).read().strip()
    if not chat and os.path.exists(TG_CHAT_FILE):
        chat = open(TG_CHAT_FILE).read().strip()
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
            sys.exit(f"Не удалось обратиться к Telegram: {e}")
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


def _short(name):
    """'Katarina Zavatska' -> 'Zavatska'; 'Kraljevic N. W.' -> 'Kraljevic'."""
    t = str(name).split()
    if not t:
        return str(name)
    if any(x.endswith(".") for x in t):
        return t[0]
    if len(t) > 2 and t[-2].lower() in ("de", "el", "da", "di", "van", "von", "le", "la", "dos", "del", "du"):
        return " ".join(t[-2:])
    return t[-1]


DOG_MIN_N = 10            # у соперницы меньше матчей в базе -> ⚪ (решение владельца 26.11.2026: на истории 01–11.2026, 81 матч,
                          # «меньше» заходило на 11.5 п.п. реже прогноза; при 10+ матчах прогноз точный). Отбор и модель не меняются.


MARKET_FILTER = False     # фильтр по линиям контор в Telegram (решение владельца 08.12.2026: пока выключен, линии проверяет сам).
                          # True — 🟢 только при линии с порогом 1.43–2.00, который в конторах бывает, и «меньше» с небывалым
                          # порогом не пишется. Отбор, оценка, консоль и экспрессы от переключателя не зависят.


def _mark(e, tax):
    """🟢 — данные надёжные; 🟡 — достоверность низкая; ⚪ — у соперницы меньше DOG_MIN_N матчей в базе. С MARKET_FILTER
    ⚪ ещё и тогда, когда нужен кэф выше 2.00 или такого кэфа в конторах почти не бывает (calibration.entries)."""
    if e["D"]["n"] < DOG_MIN_N:
        return "⚪"
    if MARKET_FILTER and not any(ODDS_LO <= kk <= ODDS_HI for _L, kk in _cal.entries(e, tax)):
        return "⚪"
    return "🟡" if e["conf"] in ("низька", "даних недостатньо") else "🟢"


SUSPECT_GAP = 0.15        # кэф конторы «подозрительно высокий»: P модели выше вероятности по кэфу (1/кэф) на 15 п.п. и больше


def _warns(e, tax):
    """Предупреждения для сообщения матча (только подача: прогноз и правило не меняются). -> [строка]."""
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
    pc_by = {L: _cal.under(p) for L, p, _pl, _n in e["lines"] if p is not None}
    for b in e.get("bets", []):
        if b["kind"] == "U" and b["key"] in pc_by and b["odds"] > 1 and pc_by[b["key"]] - 1.0 / b["odds"] >= SUSPECT_GAP:
            out.append(f"⚠ Кэф {(e.get('meta') or {}).get('src') or 'конторы'} на «меньше {b['key']:g}» @{b['odds']:.2f} подозрительно высокий: "
                       f"рынок ≈{1 / b['odds']:.0%}, модель {pc_by[b['key']]:.0%}. Сначала проверь новости и состав")
            break
    return out


def full_short(e, tax):
    """Короткий расклад остальных рынков (T-027, решение владельца 03.12.2026): победа и сеты, фора, счёт 1-го сета.
    Вероятности с поправкой T-028 (config.FULL_SHIFT). Порог «от» — только у ставок за сильную (2:0, фора сильной): поправка
    поднимает их пороги, то есть ошибается в осторожную сторону. Модель без сетов -> []."""
    if not e.get("full"):
        return []
    fm, fl = e["full"]
    fav, dog = _names(e)
    sw, st = fm["set_w"], fm["sets"]

    def ot(p, p_lo):
        k = _mk.need(p, _mk.pess(p, p_lo), tax)
        return f" (от {k:.2f})" if k and k <= _cal.TABLE_MAX_ODDS else ""

    out = ["РАСКЛАД (с поправкой на 2026; «от» — минимальный кэф, налог учтён):",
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


LIVE_ROWS = ("1:0", "2:0", "3:0", "2:1", "1:1")    # порядок строк лайва: впереди сильная, затем равный счёт


def _names(e):
    """(сильная, слабая) для чтения в моменте: фамилии; если совпали — полные имена."""
    f, d = _short(e["fav"]), _short(e["dog"])
    return (f, d) if f.lower() != d.lower() else (e["fav"], e["dog"])


MSG_MAX_ODDS, MSG_MAX_SCORE_ODDS = 5.0, 15.0     # порог выше — исход в сообщении не показываем (такой кэф бывает редко / ставка не имеет смысла)


def _k(p, p_lo, tax, cap=MSG_MAX_ODDS):
    """Минимальный кэф исхода из расклада (core/markets.need с пессимистичной P) или None, если он выше cap."""
    k = _mk.need(p, _mk.pess(p, p_lo), tax) if p is not None else None
    return k if k and k <= cap else None


def _pair(*sides, head=""):
    """Стороны рынка [(название, кэф|None[, хвост])] -> '[head: ]A → 1.45 | B → 2.10' только с показуемыми сторонами;
    хвост дописывается после кэфа; ни одной стороны -> None."""
    got = [f"{name} → {k:.2f}{''.join(tail)}" for name, k, *tail in sides if k]
    return ((head + ": ") if head else "") + " | ".join(got) if got else None


def _section(title, rows):
    rows = [r for r in rows if r]
    return ["", title] + rows if rows else []


def _totals_rows(e, tax):
    """Тотал геймов: обе стороны по линиям CORE_LINES (кроме NO_ADVICE_LINES), вероятности с поправкой calibration.
    «меньше» показывается с тем, что обычно дают конторы; с MARKET_FILTER порог, которого почти не бывает, не показывается."""
    out = []
    for L, p, pl, _n in e["lines"]:
        if p is None or pl is None or L in _cal.NO_ADVICE_LINES:
            continue
        ku, ko = _cal.need(p, pl, tax), _cal.need_over(p, pl, tax)
        if ku and (ku > MSG_MAX_ODDS or MARKET_FILTER and not _cal.advisable(e, L, p, ku, tax)):
            ku = None
        note = f" ({_cal.market_note(e, L, p, ku, tax)})" if ku else ""
        out.append(_pair(("меньше", ku, note), ("больше", ko if ko and ko <= MSG_MAX_ODDS else None), head=f"{L:g}"))
    return out


def _full_rows(e, tax, fav, dog):
    """Все рынки расклада для сообщения (T-029): [(заголовок, [строки])]. Модель без сетов -> []."""
    if not e.get("full"):
        return []
    fm, fl = e["full"]
    st, sl = fm["sets"], fl["sets"]
    res = [_pair((fav, _k(fm["pw"], fl["pw"], tax)), (dog, _k(1 - fm["pw"], 1 - fl["pw"], tax)), head="Победа"),
           _pair(*((k.replace("-", ":"), _k(st[k], sl[k], tax)) for k in ("2-0", "2-1", "1-2", "0-2")), head=f"Счёт по сетам ({fav} первая)"),
           _pair((f"{fav} −1.5 сета", _k(st["2-0"], sl["2-0"], tax)), (f"{dog} +1.5", _k(1 - st["2-0"], 1 - sl["2-0"], tax))),
           _pair((f"{fav} +1.5 сета", _k(1 - st["0-2"], 1 - sl["0-2"], tax)), (f"{dog} −1.5", _k(st["0-2"], sl["0-2"], tax))),
           _pair(("2", _k(1 - fm["p3"], 1 - fl["p3"], tax)), ("3", _k(fm["p3"], fl["p3"], tax)), head="Сетов"),
           _pair(("да", _k(fm["dog_set"], fl["dog_set"], tax)), ("нет", _k(1 - fm["dog_set"], 1 - fl["dog_set"], tax)), head=f"{dog} возьмёт сет")]
    for i in (0, 1):
        pw, pl = fm["set_w"][i], fl["set_w"][i]
        res.append(_pair((fav, _k(pw, pl, tax)), (dog, _k(1 - pw, 1 - pl, tax)), head=f"{i + 1}-й сет"))
    if fm["combo"] and fl["combo"]:
        nm = {"F": fav, "D": dog}
        res.append(_pair(*((f"{nm[k[0]]}/{nm[k[1]]}", _k(fm["combo"][k], fl["combo"][k], tax)) for k in ("FF", "DF", "FD", "DD")),
                         head="1-й сет / матч"))
    lo1 = dict(fl["s1"])
    score = []
    for k, p in fm["s1"]:
        kk = _k(p, lo1.get(k, 0.0), tax, MSG_MAX_SCORE_ODDS)
        if kk and len(score) < 4:
            a, _, b = k.partition("-")
            score.append((f"{a}:{b}" if _mk._won(k) else f"{dog} {b}:{a}", kk))
    hcp = [_pair((f"{fav} −{h:g}", _k(fm["hcp"][h], fl["hcp"][h], tax)), (f"{dog} +{h:g}", _k(1 - fm["hcp"][h], 1 - fl["hcp"][h], tax)))
           for h in _mk._pick(_mk.HCP_LINES, lambda h: fm["hcp"][h], 4)]
    games = []
    for key, who, k_ in (("gf", fav, 2), ("gd", dog, 3)):
        for L in _mk._pick(_mk.IND_LINES, lambda L: fm[key][L], k_):
            games.append(_pair(("меньше", _k(fm[key][L], fl[key][L], tax)), ("больше", _k(1 - fm[key][L], 1 - fl[key][L], tax)),
                               head=f"{who} {L:g}"))
    return [("🏆 ПОБЕДА И СЕТЫ", res), ("🎯 СЧЁТ 1-ГО СЕТА", [_pair(*score)] if score else []),
            ("⚖️ ФОРА ПО ГЕЙМАМ", hcp), ("👤 ГЕЙМЫ ИГРОКОВ", games),
            ("🔢 ЧЁТ / НЕЧЕТ (тотал геймов)", [_pair(("чёт", _k(fm["even"], fl["even"], tax)), ("нечет", _k(1 - fm["even"], 1 - fl["even"], tax)))])]


def _match_msg(e, tax):
    """Сообщение матча (T-029, решение владельца 03.12.2026): все рынки, как у конторы, — только минимальные кэфы «→», без процентов
    (проценты — в predictions.csv). Исход показывается, если его порог не выше MSG_MAX_ODDS (точный счёт — MSG_MAX_SCORE_ODDS).
    Тотал — с поправкой calibration (линия 18.5 не советуется), остальные рынки — расклад с поправкой T-028."""
    m = e["meta"]
    fav, dog = _names(e)
    out = [f"{_mark(e, tax)} {_hhmm(e) or _when_ru(m.get('when', ''))} · {str(m.get('t', ''))[:30]}{' · квалификация' if e['qual'] else ''}",
           f"{fav.upper()} (сильная) — {dog} (слабая)"]
    out += _warns(e, tax)
    out += ["Бери, только если кэф конторы НЕ НИЖЕ числа после «→». Нет исхода — не ставить."]
    tot = _totals_rows(e, tax)
    out += _section("📊 ТОТАЛ ГЕЙМОВ", tot) or ["", "📊 ТОТАЛ ГЕЙМОВ: нужного кэфа не бывает — не ставить"]
    full = _full_rows(e, tax, fav, dog)
    for title, rows in full[:1] + full[2:4] + full[1:2] + full[4:]:      # порядок: исход и сеты, фора, геймы игроков, счёт сета, чёт/нечет
        out += _section(title, rows)
    L = _cal.live_line(e, tax)
    if L is not None and "share" in e:
        need = dict(_cal.live_needs(e, tax, L))
        lv = [(s, need[s]) for s in LIVE_ROWS if need.get(s) and need[s] <= 2.5]
        if lv:
            out += ["", f"📺 ЛАЙВ: меньше {L:g}, счёт 1-го сета"]
            out += [f"{fav} {s[0]} : {s[-1]} {dog} → {k:.2f}" for s, k in lv]
            out.append(f"{dog} впереди, другой счёт или сет окончен → НЕ СТАВИТЬ")
    limits = {L: _cal.need(p, pl, tax) for L, p, pl, _n in e["lines"] if p is not None and pl is not None and L not in _cal.NO_ADVICE_LINES}
    qs = [b for b in e.get("bets", []) if b["kind"] == "U" and limits.get(b["key"])]
    if qs:
        out += ["", f"💰 Сейчас в {m.get('src') or 'конторе'}:"]
        out += [f"меньше {b['key']:g} @{b['odds']:.2f} — {'✅ подходит' if b['odds'] >= limits[b['key']] else '✘ ниже порога'}" for b in qs]
    return "\n".join(out)


TG_MAX_MATCHES = 15


def _tg_messages(st, top, n_weak, n_out, ctx, tax, today):
    """Сводка дня (первое сообщение) + по сообщению на матч в порядке начала. В чат идут ТОЛЬКО 🟢 (решение владельца
    30.11.2026); остальные кандидаты — в консоли и журнале. -> [текст, ...]."""
    late = today - ctx["day"]
    green = [e for e in top if _mark(e, tax) == "🟢"]
    sel = green[:TG_MAX_MATCHES]
    sel = sorted(sel, key=lambda e: (e["meta"].get("ts") or float("inf"), _hhmm(e)))
    head = [f"🎾 ITF · прогнозы на {DAY_RU[datetime.date.fromordinal(today).weekday()]} {_dstr(today)[:5]}",
            f"В расписании {st.get('усього', 0)} матчей, зелёных {len(green)}"
            + (f"; остальные кандидаты ({len(top) - len(green)}) — в консоли и журнале" if len(top) > len(green) else "")]
    if late > 10:
        head.append(f"⚠ База заканчивается {_dstr(ctx['day'])} ({late} дн. назад): свежую форму модель не видит")
    gaps = _db_gaps(ctx)
    if gaps:
        head.append(f"⚠ В базе почти нет матчей за {gaps}")
    if sel:
        head.append("")
        head += [f"🟢 {_hhmm(e) or '—'}  {_short(e['fav'])} — {_short(e['dog'])}" for e in sel]
        if len(green) > len(sel):
            head.append(f"… и ещё {len(green) - len(sel)} (в консоли)")
        ds = _multis.doubles(sel, tax, ok=lambda e: _mark(e, tax) == "🟢")
        if ds:
            head += [""] + _multis.text(ds, tax, lambda e: f"{_hhmm(e) or '—'} {_short(e['fav'])}")
        head += ["",
                 f"В сообщении матча — минимальный кэф по каждому рынку (налог {tax:.0%} учтён): ставить, только если в конторе не ниже.",
                 "«обычно X, до Y» у «меньше» — кэфы в конторах: половина и 9 из 10 матчей не выше.",
                 "Надёжнее всего проверено «меньше»; «больше», лайв и остальные рынки — слабее. ⚠ — проверь перед ставкой.",
                 "Ставки делаешь только ты."]
    else:
        head.append("Зелёных матчей нет — по этому расписанию в чат ничего не советую.")
    return ["\n".join(head)] + [_match_msg(e, tax) for e in sel]
