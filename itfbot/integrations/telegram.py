"""Telegram: ежедневные прогнозы и сообщения о сбоях (весь текст для чата — на русском, по решению владельца 24.11.2026)."""
import datetime, json, os, sys, time, urllib.request, urllib.error, urllib.parse

from ..config import HERE, ODDS_HI, ODDS_LO
from .. import calibration as _cal
from .. import multis as _multis
from ..core.match import _db_gaps
from ..core.state import _dstr, _me
from ..util import redact


# ---------- Telegram: отчёт ежедневного отбора и сообщение о сбое ----------
TG_TOKEN_FILE = os.path.join(HERE, ".telegram_token")
TG_CHAT_FILE = os.path.join(HERE, ".telegram_chat")
DAY_RU = ("Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс")
TG_PAUSE = 3.2                       # секунд между сообщениями: в группе Telegram ограничивает ≈ 20 сообщений в минуту
CONF_RU = {"висока": "достоверность высокая", "середня": "достоверность средняя", "низька": "достоверность низкая",
           "даних недостатньо": "данных недостаточно"}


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


def _picks(e, tax, k=3, max_odds=2.5):
    """До k линий «меньше» для сообщения: сначала из диапазона 1.43–2.00, затем самые дешёвые до max_odds; по убыванию линии.
    -> [(линия, P с поправкой, мин. кэф)]."""
    pc = {L: _cal.under(p) for L, p, _pl, _n in e["lines"] if p is not None}
    en = [(L, kk) for L, kk in _cal.entries(e, tax) if kk <= max_odds]
    en.sort(key=lambda t: (not ODDS_LO <= t[1] <= ODDS_HI, t[1]))
    return sorted(((L, pc[L], kk) for L, kk in en[:k]), reverse=True)


DOG_MIN_N = 10            # у соперницы меньше матчей в базе -> ⚪ (решение владельца 26.11.2026: на истории 01–11.2026, 81 матч,
                          # «меньше» заходило на 11.5 п.п. реже прогноза; при 10+ матчах прогноз точный). Отбор и модель не меняются.


def _mark(e, tax):
    """🟢 — есть линия с кэфом 1.43–2.00 и данные надёжные; 🟡 — линия есть, но достоверность низкая; ⚪ — нужен кэф выше 2.00
    или у соперницы меньше DOG_MIN_N матчей в базе."""
    if e["D"]["n"] < DOG_MIN_N or not any(ODDS_LO <= kk <= ODDS_HI for _L, kk in _cal.entries(e, tax)):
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


def _match_msg(e, tax):
    m = e["meta"]
    out = [f"{_mark(e, tax)} {_hhmm(e) or _when_ru(m.get('when', ''))} · {str(m.get('t', ''))[:30]}{' · квалификация' if e['qual'] else ''}",
           f"{e['fav']} — {e['dog']}",
           f"Оценка {e['score']:.0f}/100 · {CONF_RU.get(e['conf'], e['conf'])}",
           f"Фаворитка выиграет ≈{min(e['mk']['pw'], 0.99):.0%} · в среднем {e['mk']['mean']:.1f} гейма"]
    if e["D"]["n"] == 0:
        out.append("⚠ Соперницы нет в базе — проверь её на Flashscore (часто это сильная юниорка). Скорее пропустить")
    elif e["D"]["n"] < DOG_MIN_N:
        out.append(f"⚠ У соперницы всего {e['D']['n']} матчей в базе: на истории такие пары заходили заметно реже прогноза. Скорее пропустить")
    out += _warns(e, tax)
    ps = _picks(e, tax)
    out.append("")
    if ps:
        if _mark(e, tax) != "⚪":
            out.append("Ставить «меньше», если кэф не ниже:")
        elif e["D"]["n"] < DOG_MIN_N:
            out.append("Скорее пропустить (мало данных о сопернице). Если всё же ставить — кэф не ниже:")
        else:
            out.append("Скорее пропустить. Только если кэф не ниже (бывает редко):")
        out += [f"• {L:g} — шанс {p:.0%} — от {kk:.2f}{' ★' if ODDS_LO <= kk <= ODDS_HI else ''}" for L, p, kk in ps]
    else:
        en = _cal.entries(e, tax)
        out.append(f"Пропустить: даже на «меньше {en[0][0]:g}» нужен кэф от {en[0][1]:.2f}" if en else "Пропустить: выгодной линии нет")
    eo = [(L_, kk) for L_, kk in _cal.entries_over(e, tax) if kk <= 3.5][:3]
    if eo:                                           # вторая сторона тотала: только показ, на метку и отбор не влияет
        po = {L_: _cal.over(p) for L_, p, _pl, _n in e["lines"] if p is not None}
        out += ["", "«Больше» (экспериментально, на истории не подтверждено), если кэф не ниже:"]
        out += [f"{L_:g} — шанс {po[L_]:.0%} — от {kk:.2f}{' ★' if ODDS_LO <= kk <= ODDS_HI else ''}" for L_, kk in sorted(eo, reverse=True)]
    L = _cal.live_line(e, tax)
    if L is not None and "share" in e:
        lv = [(s, kk) for s, kk in _cal.live_needs(e, tax, L) if kk and kk <= 2.5 and s != "0:0" and int(s[0]) >= int(s[-1])]
        if lv:
            out += ["", f"Лайв «меньше {L:g}» (экспериментально; счёт 1-го сета, фаворитка первая):",
                    " · ".join(f"{s} от {kk:.2f}" for s, kk in lv)]
    pc_by = {L_: _cal.under(p) for L_, p, _pl, _n in e["lines"] if p is not None}
    qs = [b for b in e.get("bets", []) if b["kind"] == "U" and b["key"] in pc_by]
    if qs:
        src = m.get("src") or "контора"
        out += ["", f"Кэфы {src} сейчас: " + " · ".join(
            f"{b['key']:g} @{b['odds']:.2f} ({100 * (pc_by[b['key']] * b['odds'] * (1 - tax) - 1):+.0f}%)" for b in qs)]
    return "\n".join(out)


TG_MAX_MATCHES = 15


def _tg_messages(st, top, n_weak, n_out, ctx, tax, today):
    """Сводка дня (первое сообщение) + по сообщению на матч в порядке начала. -> [текст, ...]."""
    late = today - ctx["day"]
    sel = top[:TG_MAX_MATCHES]
    sel = sorted(sel, key=lambda e: (e["meta"].get("ts") or float("inf"), _hhmm(e)))
    head = [f"🎾 ITF · прогнозы на {DAY_RU[datetime.date.fromordinal(today).weekday()]} {_dstr(today)[:5]}",
            f"В расписании {st.get('усього', 0)} матчей, в прогнозе {len(top)}"]
    if late > 10:
        head.append(f"⚠ База заканчивается {_dstr(ctx['day'])} ({late} дн. назад): свежую форму модель не видит")
    gaps = _db_gaps(ctx)
    if gaps:
        head.append(f"⚠ В базе почти нет матчей за {gaps}")
    if sel:
        head.append("")
        head += [f"{_mark(e, tax)} {_hhmm(e) or '—'}  {_short(e['fav'])} — {_short(e['dog'])}" for e in sel]
        if len(top) > len(sel):
            head.append(f"… и ещё {len(top) - len(sel)} (в консоли)")
        ds = _multis.doubles(sel, tax, ok=lambda e: _mark(e, tax) != "⚪")
        if ds:
            head += [""] + _multis.text(ds, tax, lambda e: f"{_hhmm(e) or '—'} {_short(e['fav'])}")
        head += ["",
                 "🟢 можно ставить, данные надёжные · 🟡 можно, но достоверность низкая · ⚪ скорее пропустить: "
                 "нужен высокий кэф или у соперницы мало матчей в базе",
                 f"«16.5 — шанс 76% — от 1.71»: тотал меньше 16.5 гейма заходит примерно в 76% случаев; ставить, только если "
                 f"кэф в конторе 1.71 или выше (налог {tax:.0%} учтён). ★ — кэф 1.43–2.00.",
                 "Лайв: тот же минимальный кэф, если первый сет идёт с таким счётом. Это экспериментальная оценка: "
                 "на реальных данных по ходу сета ещё не проверена — ставь в лайве осторожнее.",
                 "«Больше» — вторая сторона того же тотала. Это добавка для информации: правило ставки на «больше» на истории "
                 "не подтверждено (7 ставок, зашли 2). Метки 🟢🟡⚪ относятся только к «меньше».",
                 "⚠ — проверь перед ставкой: снятия, усталость, подозрительно высокий кэф.",
                 "Ставки делаешь только ты."]
    else:
        head.append("Пар «сильная против слабой» с нужным разрывом сегодня нет.")
    return ["\n".join(head)] + [_match_msg(e, tax) for e in sel]
