#!/usr/bin/env python3
"""Сухий прогін контуру A і вимір обсягу (умови 4 і 5 допуску до qa-start; план §12) — без qa-start і без стану експерименту.

qa-collect / qa-settle працюють лише в стані ACTIVE, тому сухий прогін робить той самий ланцюжок на читання:
розклад OddsPapi -> ті самі фільтри, що й qa-collect (b5.SCOPE, без парних) -> розпізнавання імен робочою моделлю
(b5.resolve) -> оцінка моделі (tracka.model_eval: група B за games_share_fav ≥ quality.GAP, невалідні p) -> для матчів,
що вже мали скінчитися, — зіставлення фактів K4 (k4match, поточні data/ за маніфестом) і перевірки:
  - обсяг: матчі в межах і з розпізнаними гравчинями за днями й ISO-тижнями, оцінка на 7 днів (умова 5);
  - частки FACT / NOT_FOUND / AMBIGUOUS / TOURNAMENT_MISMATCH / WALKOVER, правила й прапорці K4 (параметри K4);
  - простори id: чи flashscoreId розкладу = match_id рядка факту (правило 3 вимкнене до цієї перевірки, N7);
  - часовий пояс `_fs_`: різниця (дата рядка − дата S за UTC) для рядків з точною датою.
Не вимірюються (потрібні інші дані): запаси L за класами, ринок переможця Pinnacle і in-play у закритті (qa-close).

Режими:
  python tools/tracka_dryrun.py --fixtures ФАЙЛ --out ТЕКА          # збережена відповідь /v4/fixtures; без мережі
  python tools/tracka_dryrun.py --fetch --days 7 --out ТЕКА          # лише кошторис: 1 платний запит; мережі немає
  python tools/tracka_dryrun.py --fetch --days 7 --out ТЕКА --yes    # 1 запит fixtures за минулі N днів через облік квоти
ТЕКА — поза проєктом (сира відповідь, dryrun.json, dryrun.md). Проєкт лише читається; журналів, реєстру, стану експерименту
не створює. Запускати там, де data/ містять свіжі щоденні імпорти результатів (VPS), інакше K4 дасть переважно NOT_FOUND.
На VPS — під замком cron: flock /tmp/itf.lock python3 tools/tracka_dryrun.py …
"""
import argparse, datetime, json, os, sys, time
from collections import Counter, defaultdict

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from itfbot import b5, config, k4match, provenance as P, quality as QL, tracka as T   # noqa: E402
from itfbot.core.match import _core_index, core_ctx                                    # noqa: E402

VOLUME_HINT = {"undetermined_le": 150, "meaningful_ge": 300}     # план §3.9 «Потужність», підсумковий звіт §1 умова 5


def _day(ts):
    return datetime.datetime.fromtimestamp(ts, datetime.timezone.utc).date()


def _week(ts):
    y, w, _ = _day(ts).isocalendar()
    return f"{y}-W{w:02d}"


def load_fixtures(path):
    with open(path, encoding="utf-8") as f:
        d = json.load(f)
    return b5.OP._op_list(d, "fixtures")


def fetch_fixtures(days, now, out_dir):
    """Один платний запит /v4/fixtures за [сьогодні − days; сьогодні] (UTC) через спільний облік квоти — як qa-collect."""
    acc = b5.account()
    if b5._budget(acc, 1) < 1:
        raise SystemExit("квоту OddsPapi неможливо перевірити або безпечну межу вичерпано; розклад не запитано")
    d1 = _day(now)
    d0 = d1 - datetime.timedelta(days=days)
    raw = b5.OP._op_get("fixtures", sportId=b5.OP.OP_TENNIS, **{"from": d0.isoformat(), "to": d1.isoformat()})
    with open(os.path.join(out_dir, "fixtures_raw.json"), "w", encoding="utf-8") as f:
        json.dump(raw, f, ensure_ascii=False)
    return b5.OP._op_list(raw, "fixtures"), {"from": d0.isoformat(), "to": d1.isoformat(), "account_before": acc}


def analyze(fixtures, now=None):
    """-> dict результатів. Нічого не пише."""
    now = time.time() if now is None else now
    ctx = core_ctx()
    _core_index(ctx)
    man = P.data_manifest(identity=True)
    rows, _, extra = k4match.read_rows(manifest=man)
    ix = k4match.Index(rows)
    cnt, k4s, rules, flags = Counter(), Counter(), Counter(), Counter()
    by_cat, ids, tz, ident = Counter(), Counter(), Counter(), Counter()
    days, weeks = defaultdict(Counter), defaultdict(Counter)
    examples = defaultdict(list)
    for f in sorted(fixtures, key=lambda x: b5.OP._op_ts(x) or 0):
        cnt["fixtures"] += 1
        cat = str(f.get("categoryName") or "")
        st = b5.OP._op_ts(f)
        if st is None:
            cnt["no_start_time"] += 1
            continue
        if cat not in b5.SCOPE:
            continue
        p1s, p2s = b5.norm_fx_name(f.get("participant1Name")), b5.norm_fx_name(f.get("participant2Name"))
        if "/" in p1s + p2s:
            cnt["excluded_doubles"] += 1
            continue
        d, w = _day(st).isoformat(), _week(st)
        by_cat[cat] += 1
        cnt["in_scope_singles"] += 1
        days[d]["in_scope"] += 1
        weeks[w]["in_scope"] += 1
        if f.get("hasOdds"):
            days[d]["has_odds"] += 1
            weeks[w]["has_odds"] += 1
        r1, r2 = b5.resolve(p1s, ctx), b5.resolve(p2s, ctx)
        ident[f"{r1['status']}+{r2['status']}" if r1["status"] != "ok" or r2["status"] != "ok" else "ok"] += 1
        if r1["status"] != "ok" or r2["status"] != "ok" or r1["name"] == r2["name"]:
            cnt["excluded_identity"] += 1
            if len(examples["identity"]) < 15:
                examples["identity"].append([d, cat, p1s, p2s, r1["status"], r2["status"]])
            continue
        pr = T.model_eval(ctx, r1["name"], r2["name"], st)
        if pr["invalid_p"]:
            cnt["invalid_p"] += 1
            continue
        days[d]["A"] += 1
        weeks[w]["A"] += 1
        gsf = pr.get("games_share_fav")
        if gsf is not None and gsf >= QL.GAP:
            days[d]["B"] += 1
            weeks[w]["B"] += 1
        if pr.get("t2_fav") is None:
            cnt["t2_tie"] += 1
        if st > now - b5.SETTLE_AFTER_S:
            cnt["k4_too_early"] += 1
            continue
        fsid = (f.get("externalProviders") or {}).get("flashscoreId")
        res = k4match.match(ix, {"p1": r1["name"], "p2": r2["name"], "S": st, "tournament": f.get("tournamentName"),
                                 "flashscore_id": fsid}, man["sha256"], (man.get("identity_log") or {}).get("sha256"))
        k4s[res["status"]] += 1
        rules[str(res["rule"])] += 1
        for fl in res["flags"]:
            flags[fl] += 1
        if res["status"] in ("NOT_FOUND", "AMBIGUOUS", "TOURNAMENT_MISMATCH") and len(examples[res["status"]]) < 10:
            examples[res["status"]].append([d, f.get("tournamentName"), r1["name"], r2["name"], len(res["match_basis"]["candidates"])])
        row = res.get("row")
        if res["status"] == "FACT" and row is not None:
            mid = row.get("mid")
            ids["no_flashscore_id" if not fsid else "no_match_id" if not mid else "equal" if str(fsid) == str(mid) else "different"] += 1
            if row.get("date_kind") == "exact" and row.get("date") is not None:
                rd = row["date"] if hasattr(row["date"], "toordinal") else k4match._date(row["date"])    # РРРРММДД -> date
                tz[str(rd.toordinal() - _day(st).toordinal())] += 1
    nd = len(days) or 1
    sums = {k: sum(c[k] for c in days.values()) for k in ("in_scope", "has_odds", "A", "B")}
    per7 = {k: round(v / nd * 7, 1) for k, v in sums.items()}
    k4n = sum(k4s.values())
    return {"generated_at": datetime.datetime.fromtimestamp(now, datetime.timezone.utc).isoformat(),
            "runtime": P.runtime_info(), "model_sha256": P.file_fp(config.MODEL_FILE)["sha256"],
            "data_manifest_sha256": man["sha256"], "data_rows": len(rows), "data_files_outside_manifest": extra,
            "counts": dict(cnt), "by_category": dict(by_cat), "identity": dict(ident),
            "by_day": {k: dict(v) for k, v in sorted(days.items())}, "by_week": {k: dict(v) for k, v in sorted(weeks.items())},
            "days_covered": len(days), "per_7_days": per7, "volume_hint": VOLUME_HINT,
            "k4": {"checked": k4n, "status": dict(k4s), "share": {k: round(v / k4n, 3) for k, v in k4s.items()} if k4n else {},
                   "rules": dict(rules), "flags": dict(flags)},
            "id_spaces": dict(ids), "fs_date_minus_S_utc_days": dict(tz), "examples": {k: v for k, v in examples.items()},
            "not_measured": ["запаси L за класами (§12)", "ринок переможця Pinnacle й in-play у закритті (qa-close)"]}


def summary_md(r, src):
    p7 = r["per_7_days"]
    lines = [f"# Сухий прогін контуру A — {r['generated_at'][:16]} UTC", "",
             f"- Джерело розкладу: {src}; днів у вибірці: {r['days_covered']}; матчів у відповіді: {r['counts'].get('fixtures', 0)}",
             f"- Модель {r['model_sha256'][:16]}…, дані {r['data_manifest_sha256'][:16]}… ({r['data_rows']} рядків), "
             f"{r['runtime']['platform']}", "",
             "## Обсяг (умова 5)",
             f"- У межах (b5.SCOPE, одиночні): {r['counts'].get('in_scope_singles', 0)}; за категоріями: {r['by_category']}",
             f"- Виключено: парні {r['counts'].get('excluded_doubles', 0)}, розпізнавання {r['counts'].get('excluded_identity', 0)}, "
             f"невалідні p {r['counts'].get('invalid_p', 0)}",
             f"- **Оцінка на 7 днів:** у межах {p7['in_scope']}, з кефами {p7['has_odds']}, **A ≈ {p7['A']}**, з них B {p7['B']}",
             f"- Орієнтир плану: ≤ {VOLUME_HINT['undetermined_le']} на тиждень — майже напевно UNDETERMINED; "
             f"≈ {VOLUME_HINT['meaningful_ge']}+ — змістовний результат. A тут — до виключень qa-settle (K4) і in_training.",
             "", "| Тиждень | у межах | з кефами | A | B |", "|---|---|---|---|---|"]
    lines += [f"| {w} | {c.get('in_scope', 0)} | {c.get('has_odds', 0)} | {c.get('A', 0)} | {c.get('B', 0)} |" for w, c in r["by_week"].items()]
    k = r["k4"]
    lines += ["", "## K4 (умова 4)", f"- Перевірено матчів, що мали скінчитися: {k['checked']}; статуси: {k['status']}; частки: {k['share']}",
              f"- Правила: {k['rules']}; прапорці: {k['flags']}",
              f"- Простори id (FACT): {r['id_spaces']}", f"- `_fs_`: дата рядка − дата S (UTC), днів: {r['fs_date_minus_S_utc_days']}",
              f"- Розпізнавання імен: {r['identity']}", "", "Не виміряно: " + "; ".join(r["not_measured"]) + "."]
    return "\n".join(lines) + "\n"


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    src = ap.add_mutually_exclusive_group(required=True)
    src.add_argument("--fixtures", help="збережена відповідь /v4/fixtures (JSON)")
    src.add_argument("--fetch", action="store_true", help="запитати розклад за минулі --days днів (1 платний запит)")
    ap.add_argument("--days", type=int, default=7)
    ap.add_argument("--out", required=True, help="тека результатів поза проєктом")
    ap.add_argument("--yes", action="store_true", help="дозвіл на платний запит (без нього — лише кошторис)")
    a = ap.parse_args(argv)
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass
    out = os.path.realpath(a.out)
    here = os.path.realpath(config.HERE)
    if os.path.commonpath([out, here]) == here:
        raise SystemExit("--out: тека результатів має бути поза проєктом (це стан, а не код)")
    if a.fetch and not a.yes:
        print(f"Кошторис: 1 платний запит OddsPapi /v4/fixtures за {a.days} дн. (+ безкоштовна звірка квоти /v4/account). "
              "Нічого не запитано; для запуску додай --yes.")
        return 0
    if not 1 <= a.days <= 14:
        raise SystemExit("--days: від 1 до 14")
    os.makedirs(out, exist_ok=True)
    now = time.time()
    if a.fetch:
        fixtures, meta = fetch_fixtures(a.days, now, out)
        srcname = f"OddsPapi /v4/fixtures {meta['from']}…{meta['to']} (1 платний запит)"
    else:
        fixtures, srcname = load_fixtures(a.fixtures), f"файл {os.path.basename(a.fixtures)}"
    r = analyze(fixtures, now)
    r["source"] = srcname
    with open(os.path.join(out, "dryrun.json"), "w", encoding="utf-8") as f:
        json.dump(r, f, ensure_ascii=False, indent=1, sort_keys=True)
    md = summary_md(r, srcname)
    with open(os.path.join(out, "dryrun.md"), "w", encoding="utf-8") as f:
        f.write(md)
    print(md)
    return 0


if __name__ == "__main__":
    sys.exit(main())
