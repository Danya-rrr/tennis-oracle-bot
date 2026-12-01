#!/usr/bin/env python3
"""Разова перевірка Cito API (T-026): формат відповіді, покриття ITF Women і кваліфікації, витрата кредитів.

Ключ: змінна CITO_API_KEY або файл .cito_key у корені (не друкується). Кожен виклик — 1 кредит безкоштовного тарифу (500/міс.)
для дат до 90 днів тому. Сира відповідь зберігається у --out (за замовч. нікуди), у консоль — лише зведення.

  python tools/cito_probe.py "/api/v1/tennis/matches/past?date=2026-11-30&tour=WTA&limit=100" [--out FILE]
"""
import argparse, collections, json, os, sys, urllib.error, urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BASE = os.environ.get("CITO_BASE", "https://api.citoapi.com").rstrip("/")


def key():
    k = os.environ.get("CITO_API_KEY", "").strip()
    if not k:
        p = os.path.join(ROOT, ".cito_key")
        if os.path.exists(p):
            with open(p, encoding="utf-8") as f:
                k = f.read().strip()
    if not k:
        sys.exit("Немає ключа: CITO_API_KEY або файл .cito_key у корені")
    return k


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("path")
    ap.add_argument("--out")
    a = ap.parse_args()
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    k = key()
    req = urllib.request.Request(BASE + a.path, headers={"x-api-key": k, "Accept": "application/json", "User-Agent": "itf-bot-probe"})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            status, hdr, body = r.status, dict(r.headers), r.read()
    except urllib.error.HTTPError as e:
        status, hdr, body = e.code, dict(e.headers), e.read()
    print("HTTP", status)
    for h, v in hdr.items():
        if h.lower().startswith(("x-cito", "x-ratelimit")):
            print(f"  {h}: {v}")
    try:
        d = json.loads(body.decode("utf-8"))
    except ValueError:
        print(body[:500].decode("utf-8", "replace").replace(k, "***"))
        return
    if a.out:
        with open(a.out, "w", encoding="utf-8") as f:
            json.dump(d, f, ensure_ascii=False, indent=1)
    if not isinstance(d, dict):
        print(type(d).__name__)
        return
    print("keys:", sorted(d))
    for f in ("total", "page", "page_size", "total_pages", "has_next", "error", "message"):
        if f in d:
            print(f"  {f}: {str(d[f])[:300]}")
    items = d.get("items") or []
    print("items:", len(items))
    if items:
        print("item keys:", sorted(items[0]))
        for f in ("tour", "circuit", "level", "tier", "round", "status", "outcome", "surface", "match_date"):
            c = collections.Counter(str(it.get(f)) for it in items)
            print(f"  {f}: {c.most_common(10)}")
        print("  tournaments:", collections.Counter(str(it.get("tournament_name")) for it in items).most_common(8))
        print("  sample:", json.dumps(items[0], ensure_ascii=False)[:1500])


if __name__ == "__main__":
    main()
