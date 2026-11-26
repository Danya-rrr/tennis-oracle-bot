"""Команди реєстру ідентичностей: scan, apply, confirm, reject, undo, status, compare, export, wfdiff. Базу CSV вони лише читають."""
import csv, datetime, json, os, sys
from collections import Counter

from . import identity as I
from .data import load_matches

HIGH_N = 12


def _log(a):
    return getattr(a, "log", None) or I.IDENTITY_LOG


def _scan(a):
    ents, played, no_id = I.collect_entities(getattr(a, "data_dir", None))
    if not ents:
        sys.exit("У базі немає рядків із ID гравчинь (колонки winner_id/loser_id): нічого зіставляти")
    return ents, played, no_id, I.find_candidates(ents, played)


def _cand_path(a):
    return getattr(a, "cand", None) or I.CAND_FILE


def identity_scan_cmd(a):
    ents, played, no_id, cands = _scan(a)
    by_name = Counter(e["name"] for e in ents.values())
    same_name = sum(1 for n, k in by_name.items() if k > 1)
    from .expguard import check_out_path
    check_out_path(_cand_path(a), "--cand")
    with open(_cand_path(a), "w", encoding="utf-8") as f:
        json.dump({"created": datetime.datetime.now().isoformat(timespec="seconds"), "ids": len(ents), "candidates": cands}, f, ensure_ascii=False)
    print(f"ID у базі: {len(ents)}, унікальних імен {len(by_name)}, імен із кількома ID: {same_name}, рядків без ID: {no_id}")
    print("УВАГА: модель ключується ІМЕНЕМ, тож різні ID з однаковим іменем вона вже зливає; різні написання вважає різними гравчинями.")
    print(f"Кандидатів: {len(cands)}  " + json.dumps(I.candidate_summary(cands), ensure_ascii=False))
    print(I.render_candidates(cands, a.limit))
    print(f"\nКандидатів збережено: {_cand_path(a)}. Далі: identity-apply --yes (лише висока впевненість і явні тезки), решту вирішує людина: identity-confirm / identity-reject.")


def identity_apply_cmd(a):
    ents, played, no_id, cands = _scan(a)
    plan = Counter(I.decision_for(c) for c in cands)
    print(f"За політикою буде записано: merge {plan['merge']}, split {plan['split']}; без дії (ручна перевірка / різні): {plan[None]}")
    if not a.yes:
        print("Лише план. Запис у журнал ідентичностей: --yes (CSV бази не змінюється; скасування: identity-undo).")
        return
    try:
        m, s, sk = I.apply_auto(cands, _log(a))
    except ValueError as e:
        sys.exit(str(e))
    print(f"Записано: merge {m}, split {s}, уже були {sk}. Журнал: {_log(a)}. Далі: build.")


def _find(a, ia, ib):
    p = _cand_path(a)
    if not os.path.exists(p):
        sys.exit("Спершу: identity-scan")
    with open(p, encoding="utf-8") as f:
        cands = json.load(f)["candidates"]
    pair = {ia, ib}
    for c in cands:
        if {c["a"], c["b"]} == pair:
            return c
    sys.exit(f"Пари {ia}/{ib} немає серед кандидатів (імена не схожі або identity-scan застарів)")


def identity_confirm_cmd(a):
    c = _find(a, a.id1, a.id2)
    try:
        r = I.confirm(c, _log(a), a.force)
    except ValueError as e:
        sys.exit(str(e))
    print(f"Підтверджено злиття #{r['seq']}: «{c['name_a']}» ({c['a']}) + «{c['name_b']}» ({c['b']}). Скасування: identity-undo {r['seq']}")


def identity_reject_cmd(a):
    c = _find(a, a.id1, a.id2)
    r = I.reject(c, _log(a))
    print(f"Позначено як різних гравчинь #{r['seq']}: {c['a']} / {c['b']}")


def identity_undo_cmd(a):
    try:
        r = I.undo(a.seq, _log(a))
    except ValueError as e:
        sys.exit(str(e))
    print(f"Скасовано рішення #{a.seq} (запис #{r['seq']}). Потрібне повторне build.")


def identity_status_cmd(a):
    path = _log(a)
    recs = I._read(path)
    ok, msg = I._ledger.verify_ledger(recs)
    print(f"Журнал ідентичностей: {'OK' if ok else 'ПОРУШЕНО'}: {msg}")
    if not ok:
        sys.exit(1)
    st = I.replay(recs)
    merges = [r for r in st["active"] if r["type"] == "merge"]
    print(f"Активних рішень: merge {len(merges)} (кластерів {len(st['members'])}), split {len(st['splits'])}, reject {len(st['rejects'])}; скасовано {sum(1 for r in recs if r['type'] == 'undo')}")
    print("Історія (останні 10): " + (" | ".join(f"#{r['seq']} {r['type']} {r['data'].get('name_a', r['data'].get('name', ''))}" for r in recs[-10:]) or "порожньо"))
    p = _cand_path(a)
    pending = []
    if os.path.exists(p):
        with open(p, encoding="utf-8") as f:
            cands = json.load(f)["candidates"]
        decided = {frozenset((r["data"]["a"], r["data"]["b"])) for r in merges} | {frozenset(x) for x in st["rejects"]}
        pending = [c for c in cands if c["verdict"] == I.MANUAL and frozenset((c["a"], c["b"])) not in decided]
        print(f"Очікують ручного підтвердження: {len(pending)}")
        for c in pending[:a.limit]:
            print(f"   {c['a']}~{c['b']} «{c['name_a']}» ↔ «{c['name_b']}» [{c['score']}] {c['country_a']}/{c['country_b']} | " + "; ".join(c["reasons"]))
    ddir = getattr(a, "data_dir", None)
    if ddir or os.path.isdir(I.DATA_DIR):
        ents, played, _ = I.collect_entities(ddir)
        conflicts = I.check_conflicts(st, ents, played)
        print(f"Конфлікти: {len(conflicts)}")
        for c in conflicts[:a.limit]:
            print("   - " + c)


def identity_compare_cmd(a):
    import itfbot.data as data_mod
    if a.data_dir:
        data_mod.DATA_DIR = a.data_dir
    path = _log(a)
    before = I.profile_stats(load_matches(identity=False))
    after = I.profile_stats(load_matches(identity=path))
    d = I.compare(before, after)
    print(f"Унікальних гравчинь: {d['players_before']} -> {d['players_after']} (зменшилось на {d['merged_away']})")
    print(f"Профілів зі зміненою кількістю матчів: {d['profiles_changed']}")
    for k in ("0-2", "3-29", "30+"):
        print(f"   гравчинь із {k} матчами: {d['buckets_before'][k]} -> {d['buckets_after'][k]} ({d['buckets_after'][k] - d['buckets_before'][k]:+d})")
    for title, key in (("Найбільше зросли", "top_gained"), ("Найбільше зменшились (роз'єднані тезки)", "top_lost")):
        if d[key]:
            print(title + ": " + "; ".join(f"{n}: {b}->{af}" for n, b, af in d[key][:8]))
    if a.out:
        from .expguard import check_out_path
        check_out_path(a.out)
        with open(a.out, "w", encoding="utf-8") as f:
            json.dump(d, f, ensure_ascii=False, indent=1, default=str)


def identity_export_cmd(a):
    ents, played, _ = I.collect_entities(a.data_dir)
    st = I.replay(I._read(_log(a)))
    from .expguard import check_out_path
    for _fn in ("canonical_players.csv", "player_aliases.csv"):
        check_out_path(os.path.join(a.out, _fn), "identity-export")
    os.makedirs(a.out, exist_ok=True)
    rows = {}
    for pid, e in ents.items():
        cid = I.canonical_id(st, pid)
        r = rows.setdefault(cid, {"canonical_player_id": cid, "canonical_name": I.state_name(st, pid, e["name"]), "source_ids": [], "aliases": set(), "matches": 0, "countries": set()})
        r["source_ids"].append(pid)
        r["aliases"].update(e["names"])
        r["matches"] += e["n"]
        if e["country"]:
            r["countries"].add(e["country"])
    with open(os.path.join(a.out, "canonical_players.csv"), "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["canonical_player_id", "canonical_name", "source_ids", "matches", "countries"])
        for r in sorted(rows.values(), key=lambda r: r["canonical_player_id"]):
            w.writerow([r["canonical_player_id"], r["canonical_name"], " ".join(sorted(r["source_ids"])), r["matches"], " ".join(sorted(r["countries"]))])
    with open(os.path.join(a.out, "player_aliases.csv"), "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["alias", "canonical_player_id", "canonical_name"])
        for r in sorted(rows.values(), key=lambda r: r["canonical_player_id"]):
            for al in sorted(r["aliases"] | {r["canonical_name"]}):
                w.writerow([al, r["canonical_player_id"], r["canonical_name"]])
    print(f"Реєстр: гравчинь {len(rows)} (з {len(ents)} ID) -> {a.out}/canonical_players.csv, player_aliases.csv")


def identity_wfdiff_cmd(a):
    def load(p):
        with open(p, encoding="utf-8") as f:
            return json.load(f)
    b, n = load(a.before), load(a.after)
    print(f"{'сегмент':<20}{'конфіг':<15}{'Brier до':>10}{'після':>9}{'ΔBrier':>9}{'LL до':>8}{'після':>8}{'ECE до':>8}{'після':>8}")
    for seg, d in b["production_train"]["segments"].items():
        if d.get("skipped") or seg not in n["production_train"]["segments"] or n["production_train"]["segments"][seg].get("skipped"):
            continue
        for c, m in d["cfg"].items():
            m2 = n["production_train"]["segments"][seg]["cfg"].get(c)
            if m2 and c in ("production", "rolling_shift"):
                print(f"{seg:<20}{c:<15}{m['brier']:>10.4f}{m2['brier']:>9.4f}{m2['brier'] - m['brier']:>+9.4f}{m['log_loss']:>8.4f}{m2['log_loss']:>8.4f}{m['ece']:>8.4f}{m2['ece']:>8.4f}")
    for key in ("history_gap",):
        hb, hn = b["production_train"].get(key), n["production_train"].get(key)
        if hb and hn:
            print("\nПари з розривом, за кількістю матчів слабшої (до -> після): n, Brier, зсув")
            for k in hb:
                if k in hn:
                    print(f"   {k:<6} n {hb[k]['n']}->{hn[k]['n']}  Brier {hb[k]['brier']:.4f}->{hn[k]['brier']:.4f}  зсув {hb[k]['bias']:+.3f}->{hn[k]['bias']:+.3f}")
