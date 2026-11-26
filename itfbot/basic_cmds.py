"""find: пошук гравчині в базі за частиною імені. (predict, totals, bets, scan, review прибрано 24.11.2026: їх замінили auto/card/pos.)"""
from .model import load_model


def find(q):
    elo, _, _ = load_model()
    q = q.lower()
    hits = sorted((k for k in elo.r if q in k.lower()), key=lambda k: -elo.n[k])[:15]
    for k in hits:
        print(f"{k:35} Elo {elo.r[k]:.0f}  матчів {elo.n[k]}")
    if not hits:
        print("Нічого не знайдено")

