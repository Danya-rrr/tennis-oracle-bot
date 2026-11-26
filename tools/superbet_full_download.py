#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
superbet_full_download.py - докачка історій /v4/historical-odds (безкоштовний endpoint) для пулу ITF Women з кешу проби C.

Лише historical-odds, 1 запит на матч (pinnacle, superbet.pl, unibet.se), пауза >= 5.5 с. Наявні hist_*.json не перекачуються і не перезаписуються.
Кожна історія пишеться на диск одразу (атомарно). Журнал: oddspapi_probe_out/superbet_full_download_log.jsonl (дописується).
Зупинка: HTTP 401/402/403/429 (можлива квота/доступ) або 5 збоїв поспіль. Ключ не читається тут і не друкується.
Використання: python tools/superbet_full_download.py <КАТАЛОГ_КЕШУ_cov> [--dry]
"""
import datetime as dt
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import oddspapi_history_check as H  # noqa: E402

BOOKS = ["pinnacle", "superbet.pl", "unibet.se"]
STOP_CODES = ("HTTP 401", "HTTP 402", "HTTP 403", "HTTP 429")


def pool(fx):
    now, out = time.time(), []
    for f in fx:
        c = str(H.g(f, "categoryName") or "").lower()
        p1, p2, st = str(H.g(f, "participant1Name") or ""), str(H.g(f, "participant2Name") or ""), H.g(f, "startTime")
        if "itf" in c and "women" in c and p1 and p2 and "/" not in p1 + p2 and st:
            try:
                if H.ts(st) < now - 4 * 3600:
                    out.append(f)
            except ValueError:
                pass
    out.sort(key=lambda f: H.ts(H.g(f, "startTime")))
    return out


def main():
    cov = sys.argv[1]
    dry = "--dry" in sys.argv
    fx = json.load(open(os.path.join(cov, "fixtures_raw.json"), encoding="utf-8"))
    items = pool(fx)
    ids = [str(H.g(f, "fixtureId")) for f in items]
    have = {fid for fid in ids if os.path.exists(os.path.join(cov, f"hist_{fid}.json"))}
    extra = [n for n in os.listdir(cov) if n.startswith("hist_") and n[5:-5] not in set(ids)]
    todo = [f for f in items if str(H.g(f, "fixtureId")) not in have]
    print(f"пул {len(items)}, унікальних id {len(set(ids))}, уже в кеші {len(have)}, історій поза пулом {len(extra)}, до завантаження {len(todo)}", flush=True)
    if dry:
        return
    os.makedirs(H.OUT, exist_ok=True)
    log = open(os.path.join(H.OUT, "superbet_full_download_log.jsonl"), "a", encoding="utf-8")
    ok = fail = streak = 0
    for i, f in enumerate(todo, 1):
        fid = str(H.g(f, "fixtureId"))
        hp = os.path.join(cov, f"hist_{fid}.json")
        if os.path.exists(hp):
            rec = {"fixtureId": fid, "status": "skipped_cached"}
        else:
            h, err = H.get("historical-odds", pause=5.5, fixtureId=fid, bookmakers=",".join(BOOKS))
            if h is not None:
                tmp = hp + ".tmp"
                with open(tmp, "w", encoding="utf-8") as fh:
                    json.dump(h, fh, ensure_ascii=False)
                os.replace(tmp, hp)
                rec = {"fixtureId": fid, "status": "ok"}
                ok += 1
                streak = 0
            else:
                rec = {"fixtureId": fid, "status": "error", "error": err}
                fail += 1
                streak += 1
        rec["ts"] = dt.datetime.now(dt.timezone.utc).isoformat()
        log.write(json.dumps(rec, ensure_ascii=False) + "\n")
        log.flush()
        print(i, len(todo), rec["status"], rec.get("error") or "", flush=True)
        if rec["status"] == "error" and (any(c in str(rec["error"]) for c in STOP_CODES) or streak >= 5):
            print("ЗУПИНКА: можлива проблема квоти/доступу або серія збоїв", flush=True)
            break
    print(f"готово: ok {ok}, помилок {fail}", flush=True)


if __name__ == "__main__":
    main()
