#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
xref_tool.py - допоміжні дії над match_xref.jsonl без мережі й без запитів до платних сервісів.

  python tools/xref_tool.py oddspapi FIXTURES.json [--xref ШЛЯХ]      зареєструвати матчі з уже збереженого списку fixtures OddsPapi
  python tools/xref_tool.py apify КАТАЛОГ_ЗАПУСКУ [--xref ШЛЯХ] [--meta ШЛЯХ]   метадані збереженого запуску Apify + реєстрація матчів
  python tools/xref_tool.py report [--xref ШЛЯХ]                      підсумок і відкриті перегляди
  python tools/xref_tool.py confirm RID MATCH_UID [--xref ШЛЯХ]       підтвердити збіг вручну (рівень verified)
  python tools/xref_tool.py reject RID [--xref ШЛЯХ]                  це окремий матч (новий match_uid)
Стандартний шлях журналу: match_xref.jsonl у корені проєкту (стан; не коміти).
"""
import argparse
import datetime as dt
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from itfbot import apify_meta, matchid  # noqa: E402


def _ts(s):
    return dt.datetime.fromisoformat(str(s).replace("Z", "+00:00")).timestamp()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["oddspapi", "apify", "report", "confirm", "reject"])
    ap.add_argument("args", nargs="*")
    ap.add_argument("--xref")
    ap.add_argument("--meta")
    a = ap.parse_args()
    if a.cmd == "oddspapi":
        fx = json.load(open(a.args[0], encoding="utf-8"))
        cnt = {}
        for f in fx:
            if not (f.get("participant1Name") and f.get("participant2Name") and f.get("startTime")):
                cnt["skipped"] = cnt.get("skipped", 0) + 1
                continue
            d = matchid.make_desc("oddspapi", f["fixtureId"], f["participant1Name"], f["participant2Name"], _ts(f["startTime"]),
                                  tournament=f.get("tournamentName"), category=f.get("categoryName"))
            r = matchid.register(d, path=a.xref)
            cnt[r["action"]] = cnt.get(r["action"], 0) + 1
        print(cnt)
    elif a.cmd == "apify":
        print(apify_meta.import_saved(a.args[0], meta_path=a.meta, xref_path=a.xref))
    elif a.cmd == "report":
        v = matchid.load(a.xref)
        print(matchid.summary(view=v))
        for rv in v["reviews"].values():
            if rv["status"] == "open":
                d = rv["desc"]
                print("ПЕРЕГЛЯД", rv["rid"], d["source"], d["source_id"], d["p1"], "-", d["p2"], d["tournament"], "|", rv["reason"], "| кандидати:", [(c["uid"], c["level"]) for c in rv["candidates"]])
    elif a.cmd == "confirm":
        print(matchid.resolve(a.args[0], "confirm", uid=a.args[1], path=a.xref))
    else:
        print(matchid.resolve(a.args[0], "reject", path=a.xref))


if __name__ == "__main__":
    main()
