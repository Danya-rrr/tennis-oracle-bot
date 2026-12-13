"""Аудит збережених відповідей і журналу без мережі та змін файлів. Звіт JSON у stdout."""
import argparse, csv, datetime, json, re, sys
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from itfbot.journals.predictions import _same_pair
from itfbot.util import _truthy, same_player


def read_rows(path: Path) -> list[dict]:
    with path.open(encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def raw_index(root: Path, limit: int) -> tuple[dict, list, list]:
    index, batches, conflicts = {}, [], []
    for pattern in ("fs_raw*.json", "cito_raw*.json", "sol_fs_*.json"):
        for path in sorted((root / "data").glob(pattern)):
            rows = json.loads(path.read_text(encoding="utf-8-sig"))
            if not isinstance(rows, list):
                raise ValueError(f"{path.name}: очікувався список")
            by_date = Counter(str(r.get("date") or "?") for r in rows)
            capped = pattern.startswith("fs_") and len(rows) >= limit
            batches.append(dict(file=path.name, dates=dict(sorted(by_date.items())), rows=len(rows),
                                check=not rows or capped))
            for r in rows:
                mid = r.get("matchId")
                if not mid or _truthy(r.get("isDoubles")) or r.get("status") != "finished":
                    continue
                prev = index.get(mid)
                if prev and any(prev.get(k) != r.get(k) for k in ("date", "score", "winner", "homePlayer", "awayPlayer")):
                    conflicts.append(mid)
                index[mid] = r
    return index, batches, sorted(set(conflicts))


def confirmed_pair(a: dict, b: dict) -> bool:
    """Два постачальники, одна й та сама гра. Для RET потрібна окрема ручна перевірка."""
    if not a or not b or b.get("matchId") != "cito:itf_" + str(a.get("matchId")):
        return False
    if not a.get("date") or not a.get("tournament") or any(
        a.get(k) != b.get(k) for k in ("date", "tournament", "isQualification")
    ):
        return False
    if not b.get("surface") or not (a.get("surface") or "").lower().startswith(b["surface"].lower()):
        return False

    def oriented(r: dict) -> tuple:
        rev = r["winner"] == "away"
        sides = ("away", "home") if rev else ("home", "away")
        sets = [(int(y), int(x)) if rev else (int(x), int(y))
                for x, y in re.findall(r"(\d+)-(\d+)", r.get("score") or "")]
        return sets, [r.get(s + "Player") or "" for s in sides]

    if any(r.get("winner") not in ("home", "away") or "retir" in str(r.get("statusDetail")).lower() for r in (a, b)):
        return False
    sa, pa = oriented(a)
    sb, pb = oriented(b)
    return (len(sa) >= 2 and sa == sb and all(same_player(x, y) for x, y in zip(pa, pb))
            and not any(same_player(x, y) for x, y in zip(pa, reversed(pb))))


def audit(root: Path, limit: int = 400) -> dict:
    raw, batches, conflicts = raw_index(root, limit)
    ids, by_day, missing, disputed = {}, defaultdict(list), [], []
    totals = Counter()
    for path in sorted((root / "data").glob("*_fs_*.csv")):
        for r in read_rows(path):
            mid = r.get("match_id")
            if mid:
                ids[mid] = r
            totals[path.name, r["tourney_date"]] += 1
    for mid, item in raw.items():
        by_day[item.get("date")].append(item)
        if mid not in ids:
            missing.append(mid)
    rows = read_rows(root / "predictions.csv")
    settled, candidates, open_days = defaultdict(list), [], Counter()
    for r in rows:
        day = r["match_day"]
        if r.get("total_games"):
            key = (tuple(sorted((r["p1"], r["p2"]))), r["total_games"], r.get("checked_ts"))
            settled[key].append(day)
            continue
        open_days[day] += 1
        for item in by_day[day]:
            if item.get("score") and _same_pair(r, item.get("homePlayer", ""), item.get("awayPlayer", "")):
                mid = item["matchId"]
                found = ids.get(mid)
                if not found:
                    candidates.append(mid)
                elif not _same_pair(r, found["winner_name"], found["loser_name"]):
                    disputed.append(mid)
    possible = [dict(pair=k[0], days=sorted(ds), total=k[1]) for k, ds in settled.items()
                if len(set(ds)) > 1 and k[2] and
                (datetime.date.fromisoformat(max(ds)) - datetime.date.fromisoformat(min(ds))).days <= 3]
    agreed = []
    for mid in sorted(set(candidates)):
        other = "cito:itf_" + mid
        if other in candidates and not {mid, other}.intersection(conflicts) and confirmed_pair(raw[mid], raw[other]):
            agreed.append(mid)
    return dict(batches=batches, imported=[dict(file=f, date=d, rows=n) for (f, d), n in sorted(totals.items())],
                two_sources=agreed,
                conflicting_ids=conflicts, missing_ids=sorted(missing), unmatched_by_day=dict(sorted(open_days.items())),
                recovery_candidates=sorted(set(candidates)), identity_review=sorted(set(disputed)), double_checks=possible)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--root", type=Path, default=ROOT)
    ap.add_argument("--limit", type=int, default=400)
    a = ap.parse_args()
    print(json.dumps(audit(a.root, a.limit), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
