#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
apify_odds_probe.py - одна пробна перевірка актора architekture/tennis-odds-scraper (Pinnacle, Kambi) зі стелею витрат $0.50.

Що робить: рахує найгірші витрати за прайсом актора (рядок кефів $0.0015 * maxItems), відмовляється запускати, якщо вони понад стелю,
запускає актор ОДИН раз із maxTotalChargeUsd, чекає, зберігає СИРІ результати без змін і час отримання.
Токен читається функціями бота (itfbot.integrations.apify) і ніде не друкується й не пишеться. Журнали й data/ не чіпає.
Результат: apify_probe_out/run.json, items_raw.json, output_record.json, meta.json
Використання: python tools/apify_odds_probe.py [maxItems, типово 300]
"""
import datetime as dt
import json
import os
import sys
import time
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from itfbot.integrations import apify as A  # noqa: E402

ACTOR = "architekture~tennis-odds-scraper"
PRICE_ROW = 0.0015
CAP = 0.50
OUT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "apify_probe_out")


def main():
    max_items = int(sys.argv[1]) if len(sys.argv) > 1 else 300
    worst = max_items * PRICE_ROW
    print(f"Оцінка: до {max_items} рядків x ${PRICE_ROW} = ${worst:.3f} (стеля ${CAP:.2f})")
    if worst > CAP:
        sys.exit("Найгірша вартість перевищує стелю: запуск не виконується.")
    os.makedirs(OUT, exist_ok=True)
    if os.path.exists(os.path.join(OUT, "run.json")):
        sys.exit("apify_probe_out/run.json уже є: пробу вже виконано, нічого не перезаписується.")
    inp = {"books": ["pinnacle", "kambi"], "tours": ["ITF"], "markets": ["games-total", "games-handicap"],
           "includeDoubles": False, "includeLive": False, "includeAlternateLines": False, "includeBetfair": False,
           "hoursAhead": 24, "maxMatchesPerBook": 100, "maxItems": max_items,
           "feedback": "integration probe, single run"}
    token = A._apify_token()
    started = time.time()
    r = A._apify_call("POST", f"acts/{ACTOR}/runs", token, inp, {"maxTotalChargeUsd": f"{CAP:.2f}"})
    run = r.get("data") or {}
    rid = run.get("id")
    if not rid:
        sys.exit("Apify не повернув номер запуску")
    print("run_id:", rid)
    while run.get("status") not in ("SUCCEEDED", "FAILED", "ABORTED", "TIMED-OUT"):
        if time.time() - started > 20 * 60:
            sys.exit(f"Запуск {rid} триває довше 20 хв; він іде далі в Apify, перевір вручну.")
        time.sleep(10)
        run = (A._apify_call("GET", f"actor-runs/{rid}", token) or {}).get("data") or {}
        print(" ", run.get("status"), f"витрачено ${float(run.get('usageTotalUsd') or 0):.4f}", flush=True)
    finished = time.time()
    ds = run.get("defaultDatasetId")
    items = []
    fetch_ts = None
    if ds:
        req = urllib.request.Request(f"{A.APIFY_BASE}/datasets/{ds}/items?clean=false&format=json", headers={"Authorization": "Bearer " + token})
        with urllib.request.urlopen(req, timeout=120) as resp:
            items = json.loads(resp.read().decode("utf-8"))
        fetch_ts = dt.datetime.now(dt.timezone.utc).isoformat()
    kv = run.get("defaultKeyValueStoreId")
    rec = None
    if kv:
        try:
            req = urllib.request.Request(f"{A.APIFY_BASE}/key-value-stores/{kv}/records/OUTPUT", headers={"Authorization": "Bearer " + token})
            with urllib.request.urlopen(req, timeout=60) as resp:
                rec = json.loads(resp.read().decode("utf-8"))
        except Exception as e:                                    # запис може бути відсутнім
            rec = {"error": str(e).replace(token, "***")}
    run_final = (A._apify_call("GET", f"actor-runs/{rid}", token) or {}).get("data") or run
    with open(os.path.join(OUT, "items_raw.json"), "w", encoding="utf-8") as f:
        json.dump(items, f, ensure_ascii=False, indent=1)
    with open(os.path.join(OUT, "output_record.json"), "w", encoding="utf-8") as f:
        json.dump(rec, f, ensure_ascii=False, indent=1)
    with open(os.path.join(OUT, "meta.json"), "w", encoding="utf-8") as f:
        json.dump({"actor": ACTOR, "input": inp, "run_id": rid, "fetch_ts_utc": fetch_ts,
                   "started_utc": dt.datetime.fromtimestamp(started, dt.timezone.utc).isoformat(),
                   "finished_utc": dt.datetime.fromtimestamp(finished, dt.timezone.utc).isoformat(),
                   "price_per_row_usd": PRICE_ROW, "cap_usd": CAP}, f, ensure_ascii=False, indent=1)
    with open(os.path.join(OUT, "run.json"), "w", encoding="utf-8") as f:                   # останнім: ознака завершеної проби
        json.dump(run_final, f, ensure_ascii=False, indent=1)
    print("статус:", run_final.get("status"), "| рядків:", len(items), "| usageTotalUsd:", run_final.get("usageTotalUsd"),
          "| подій:", run_final.get("chargedEventCounts"), "| build:", (run_final.get("buildNumber") or run_final.get("options", {}).get("build")))


if __name__ == "__main__":
    main()
