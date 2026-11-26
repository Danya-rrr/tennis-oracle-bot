#!/usr/bin/env python3
"""Контур A: повідомлення в Telegram для експерименту, що йде без нагляду (cron). Лише читає стан; нічого не рахує заново.

  python3 tools/tracka_notify.py run qa-collect            # запускає команду бота; збій або стан ≠ ACTIVE -> тривога в Telegram
  python3 tools/tracka_notify.py run --send qa-report --look interim   # те саме + вивід команди завжди йде в Telegram
  python3 tools/tracka_notify.py daily                     # щоденне зведення: стан, прогнози, факти, свіжість моделі, тривоги
  … --dry                                                  # надрукувати замість надсилання

Що вважається тривогою (план §3.9a, §3.10, §3.4 п. 5):
  - команда завершилась з кодом ≠ 0;
  - стан експерименту не ACTIVE (LOCKED — зміна входів поза записувачами, потрібен qa-ack; INCONSISTENT — розбіжність журналу);
  - останній запуск qa-collect давніше за 14 год;
  - щотижнева версія моделі старша 7 діб (на 8-й qa-collect відмовить);
  - прогнози без факту понад 6 діб після старту (джерело результатів віддає лише 7 днів назад — далі факт втрачається).
Токен і чат Telegram читає сам бот (integrations.telegram); цей інструмент їх не бачить.
"""
import argparse, datetime, os, subprocess, sys, time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from itfbot import expguard as G, modelreg as R, tracka as T   # noqa: E402
from itfbot.integrations import telegram as TG                # noqa: E402

COLLECT_STALE_H = 14
MODEL_STALE_D = 7
FACT_LOST_D = 6
TAIL = 20


def _iso_ts(s):
    try:
        return datetime.datetime.strptime(s, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=datetime.timezone.utc).timestamp()
    except (TypeError, ValueError):
        return None


def _ago(ts, now):
    if ts is None:
        return "ніколи"
    h = (now - ts) / 3600
    return f"{h:.0f} год тому" if h < 48 else f"{h / 24:.1f} дн. тому"


def send(text, dry=False, out=print):
    if dry:
        out("[dry] " + text)
        return True
    ok, why = TG.tg_send(text)
    out(f"Telegram: {why}")
    return ok


def state_alerts(st):
    if st["status"] == "ACTIVE":
        return []
    hint = {"LOCKED": "зміна входів поза записувачами: розібратися й зняти через qa-ack (межа сегмента)",
            "INCONSISTENT": "журнал/кеш/якорі не узгоджені: нічого не запускати, qa-status і qa-recover",
            "INACTIVE": "експеримент не запущено"}.get(st["status"], "")
    return [f"стан {st['status']}: {hint}" + (" — " + "; ".join(st["reasons"][:3]) if st.get("reasons") else "")]


def digest(now=None):
    """-> (текст, [тривоги]). Нічого не пише."""
    now = time.time() if now is None else now
    st = G.state()
    alerts = state_alerts(st)
    lines = [f"🧪 Контур A — {datetime.datetime.fromtimestamp(now, datetime.timezone.utc):%d.%m.%Y %H:%M} UTC", f"Стан: {st['status']}"]
    if st["status"] in ("INACTIVE", "INCONSISTENT"):
        return "\n".join(lines + ["⚠ " + a for a in alerts]), alerts
    v = T.journal_view()
    exp = v["exp"] or {}
    t0 = _iso_ts(exp.get("t0"))
    if t0 is not None:
        rnb = _iso_ts((((exp.get("calendar") or {}).get("looks") or {}).get("12") or {}).get("report_not_before"))
        head = f"Тиждень {int((now - t0) // (7 * 86400)) + 1} з 12" if now >= t0 else f"до T0 {(t0 - now) / 86400:.1f} дн."
        lines.append(head + (f"; звіт 12 тижнів — не раніше ніж через {max(0, (rnb - now) / 86400):.0f} дн." if rnb else ""))
    preds = list(v["preds"].values())
    p24 = sum(1 for p in preds if (_iso_ts(p.get("predicted_at")) or 0) >= now - 86400)
    runs = [_iso_ts(r.get("started_at")) for r in v["runs"]]
    last_run = max([x for x in runs if x is not None], default=None)
    lines.append(f"Прогнози: {len(preds)} (за добу +{p24}); останній qa-collect: {_ago(last_run, now)}")
    facts = v["facts"]
    f24 = sum(1 for f in facts.values() if (_iso_ts(f.get("settled_at")) or 0) >= now - 86400)
    fst = {}
    for f in facts.values():
        fst[f.get("status")] = fst.get(f.get("status"), 0) + 1
    pend = [p for pid, p in v["settle"].items() if pid not in facts]
    pst = {}
    for p in pend:
        pst[p.get("status")] = pst.get(p.get("status"), 0) + 1
    lines.append(f"Факти: {len(facts)} (за добу +{f24}) {fst if fst else ''}; без факту: {pst if pst else 0}")
    lost = sum(1 for pid, p in v["preds"].items() if pid not in facts and (p.get("start_ts") or now) < now - FACT_LOST_D * 86400)
    if v["changes"]:
        alerts.append(f"fact_changed: {len(v['changes'])} (повторна звірка знайшла інший факт — розібратися)")
    mv = R.latest("weekly", before_ts=now)
    if mv is None:
        alerts.append("немає щотижневої версії моделі: qa-collect відмовляє")
    else:
        age = (now - R._parse_iso(mv["registered_at"])) / 86400
        lines.append(f"Модель: {mv['label']}, зареєстрована {age:.1f} дн. тому")
        if age > MODEL_STALE_D:
            alerts.append(f"щотижнева версія старша {MODEL_STALE_D} діб ({age:.1f}): перевір cron model-build --weekly")
    collect_due = t0 is None or now > t0 - 86400 + COLLECT_STALE_H * 3600     # cron починає збір за добу до T0
    if st["status"] == "ACTIVE" and collect_due and (last_run is None or now - last_run > COLLECT_STALE_H * 3600):
        alerts.append(f"qa-collect не запускався понад {COLLECT_STALE_H} год")
    if lost:
        alerts.append(f"прогнозів без факту понад {FACT_LOST_D} діб після старту: {lost} (результати старші 7 днів джерело вже не віддасть)")
    lines += ["⚠ " + a for a in alerts]
    if not alerts:
        lines.append("✓ без тривог")
    return "\n".join(lines), alerts


def run(cmd, send_output=False, dry=False, out=print):
    """Запускає `itf_bot.py <cmd>` тим самим Python; вивід — у консоль (cron-лог). -> код виходу команди."""
    p = subprocess.run([sys.executable, os.path.join(ROOT, "itf_bot.py")] + list(cmd), capture_output=True, text=True,
                       encoding="utf-8", errors="replace")
    text = (p.stdout or "") + (p.stderr or "")
    out(text.rstrip())
    name = " ".join(cmd[:1])
    tail = "\n".join(text.strip().splitlines()[-TAIL:])
    if p.returncode != 0:
        send(f"⚠ Контур A: {' '.join(cmd)} — код {p.returncode}\n{tail}", dry, out)
    elif send_output:
        send(f"🧪 Контур A: {' '.join(cmd)}\n{text.strip()[-3500:]}", dry, out)
    try:
        alerts = state_alerts(G.state())
    except Exception as e:                       # стан не читається — теж тривога
        alerts = [f"стан не читається: {e}"]
    if alerts:
        send(f"⚠ Контур A після {name}: " + "; ".join(alerts), dry, out)
    return p.returncode


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dry", action="store_true", help="друкувати замість надсилання")
    sub = ap.add_subparsers(dest="mode", required=True)
    pr = sub.add_parser("run")
    pr.add_argument("--send", action="store_true", help="надсилати вивід команди завжди")
    pr.add_argument("cmd", nargs=argparse.REMAINDER)
    sub.add_parser("daily")
    a = ap.parse_args(argv)
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass
    if a.mode == "run":
        if not a.cmd or not a.cmd[0].startswith(("qa-", "model-", "ledger-")):
            raise SystemExit("run: лише команди qa-*, model-*, ledger-*")
        return run(a.cmd, a.send, a.dry)
    text, _ = digest()
    send(text, a.dry)
    return 0


if __name__ == "__main__":
    sys.exit(main())
