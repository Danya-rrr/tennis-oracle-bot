"""Межі Paper Trading: лише ITF Women Main Draw (тимчасове рішення власника). Кваліфікації виключено.

Класифікація ТІЛЬКИ за позитивною ознакою. Відсутність ознаки кваліфікації не означає основну сітку:
  QUALIFYING — джерело прямо каже, що це кваліфікація (прапорець true або слово qualif/qualification/qual у тексті етапу/турніру);
  MAIN       — джерело прямо каже, що це НЕ кваліфікація (прапорець false, повідомлений джерелом);
  UNKNOWN    — інакше (напр. OddsPapi не має прапорця кваліфікації: у фікстурах його немає).
У Paper Trading записуються лише MAIN. UNKNOWN і QUALIFYING не потрапляють у статистику основної сітки.
"""
import re

MAIN, QUALIFYING, UNKNOWN = "MAIN", "QUALIFYING", "UNKNOWN"
DRAWS = (MAIN, QUALIFYING, UNKNOWN)
_QUAL_RE = re.compile(r"\bqual(?:if\w*)?\b|\bкваліф\w*|\bквалиф\w*", re.I)


def classify_draw(flag=None, *texts):
    """flag: True/False, якщо джерело повідомляє прапорець кваліфікації; None, якщо його немає. texts: етап, назва турніру тощо.
    -> (клас, підстава)."""
    if flag is True:
        return QUALIFYING, "прапорець джерела"
    for t in texts:
        if t and _QUAL_RE.search(str(t)):
            return QUALIFYING, "слово «qualification» у тексті"
    if flag is False:
        return MAIN, "прапорець джерела: не кваліфікація"
    return UNKNOWN, "джерело не повідомляє, основна це сітка чи кваліфікація"


def parse_draw(value):
    """Ввід користувача (--draw main|qualifying|unknown) -> клас; None -> UNKNOWN."""
    v = str(value or "").strip().upper()
    return v if v in DRAWS else UNKNOWN


def in_paper_scope(draw):
    return draw == MAIN
