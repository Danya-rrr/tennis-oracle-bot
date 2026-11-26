"""Метадані Apify (architekture/tennis-odds-scraper) з УЖЕ ЗБЕРЕЖЕНИХ даних запуску. Нових запусків і мережі немає.

Беруться: Flashscore matchId (і наскільки йому можна вірити: joinConfidence), limitUsd, observedAt, етап турніру, актор, збірка, run_id, вартість.
Ціни кефів сюди НЕ потрапляють: метадані лежать в окремому журналі `source_meta.jsonl` і не змішуються з книгою кефів.
Apify не є джерелом closing odds: його знімок - це спостереження на момент observedAt (див. post_hoc).

Каталог запуску (створює tools/apify_odds_probe.py): items_raw.json, run.json, meta.json.
Ідентифікація: bookEventId реєструється в match_xref (джерело apify_<контора>); Flashscore matchId прив'язується лише коли
Apify повідомляє joinConfidence=exact І наша власна відповідність матчу exact/verified. Інакше id лишається в метаданих без прив'язки.
"""
import datetime as dt, json, os, time

from . import ledger as _ledger
from . import matchid as _mid
from . import scope as _scope
from .config import HERE

META_FILE = os.path.join(HERE, "source_meta.jsonl")


def _ts(s):
    return dt.datetime.fromisoformat(str(s).replace("Z", "+00:00")).timestamp()


def load_run(dirpath):
    out = {}
    for name in ("items_raw.json", "run.json", "meta.json"):
        with open(os.path.join(dirpath, name), encoding="utf-8") as f:
            out[name.split(".")[0]] = json.load(f)
    return out["meta"], out["run"], out["items_raw"]


def extract(meta, run, items):
    """-> (запис запуску, список подій). Жодних цін у результаті."""
    run_id = meta.get("run_id") or run.get("id")
    run_rec = {"run_id": run_id, "actor": meta.get("actor"), "actor_build": run.get("buildNumber") or (run.get("options") or {}).get("build"),
               "started_utc": meta.get("started_utc"), "finished_utc": meta.get("finished_utc"), "fetch_ts_utc": meta.get("fetch_ts_utc"),
               "usage_usd": run.get("usageTotalUsd"), "charged_events": run.get("chargedEventCounts"), "n_items": len(items),
               "input": meta.get("input"), "status": run.get("status")}
    ev = {}
    for x in items:
        if x.get("recordType") != "odds":
            continue
        key = (run_id, x.get("bookEventId"), x.get("bookMarketId"))
        start = _ts(x["startTime"]) if x.get("startTime") else None
        obs = _ts(x["observedAt"]) if x.get("observedAt") else None
        stage, _why = _scope.classify_draw(None, x.get("tournament"))
        e = ev.get(key)
        if e is None:
            ev[key] = {"run_id": run_id, "actor": meta.get("actor"), "actor_build": run_rec["actor_build"], "book": x.get("book"),
                       "book_event_id": x.get("bookEventId"), "book_market_id": x.get("bookMarketId"), "market": x.get("market"),
                       "flashscore_match_id": x.get("matchId"), "apify_join": x.get("joinConfidence"), "tournament": x.get("tournament"),
                       "stage": stage, "p1": x.get("homePlayer"), "p2": x.get("awayPlayer"), "start_ts": start, "observed_ts": obs,
                       "observed_at": x.get("observedAt"), "limit_usd": x.get("limitUsd"), "limit_usd_all": [x.get("limitUsd")],
                       "is_live": bool(x.get("isLive")), "is_doubles": bool(x.get("isDoubles")),
                       "post_hoc": bool(x.get("isLive")) or (start is not None and obs is not None and obs >= start)}
        else:
            if x.get("limitUsd") not in e["limit_usd_all"]:
                e["limit_usd_all"].append(x.get("limitUsd"))
    return run_rec, list(ev.values())


def import_saved(dirpath, meta_path=None, xref_path=None, now=None, register=True):
    """Записує метадані (ідемпотентно) і реєструє матчі в match_xref. -> статистика."""
    meta_path = meta_path or META_FILE
    now = time.time() if now is None else now
    meta, run, items = load_run(dirpath)
    run_rec, events = extract(meta, run, items)
    recs = _ledger.read_ledger(meta_path)
    seen_runs = {r["data"]["run_id"] for r in recs if r.get("type") == "apify_run"}
    seen_ev = {(r["data"]["run_id"], r["data"]["book_event_id"], r["data"]["book_market_id"]) for r in recs if r.get("type") == "apify_event"}
    st = {"run_added": 0, "events_added": 0, "events_dup": 0, "xref": {}, "flashscore_linked": 0, "flashscore_not_linked": 0}
    if run_rec["run_id"] not in seen_runs:
        _ledger.append_record(meta_path, "apify_run", run_rec, now=now)
        st["run_added"] = 1
    done_event = {}
    for e in events:
        k = (e["run_id"], e["book_event_id"], e["book_market_id"])
        if k in seen_ev:
            st["events_dup"] += 1
        else:
            _ledger.append_record(meta_path, "apify_event", e, now=now)
            st["events_added"] += 1
        if not register or e["is_doubles"]:
            continue
        ek = (e["book"], e["book_event_id"])
        if ek in done_event:
            continue
        desc = _mid.make_desc("apify_" + str(e["book"]), e["book_event_id"], e["p1"], e["p2"], e["start_ts"], tournament=e["tournament"], stage=e["stage"])
        res = _mid.register(desc, path=xref_path, now=now)
        done_event[ek] = res
        st["xref"][res["action"]] = st["xref"].get(res["action"], 0) + 1
        fid = e.get("flashscore_match_id")
        if fid and res["uid"] and e["apify_join"] == "exact" and _mid.decision_grade(res["level"]):
            r = _mid.link_external(res["uid"], "flashscore", fid, _mid.EXACT, ["Apify joinConfidence=exact", "власна відповідність " + res["level"]], path=xref_path, now=now)
            st["flashscore_linked"] += 1 if r == "linked" else 0
        elif fid:
            st["flashscore_not_linked"] += 1
    return st
