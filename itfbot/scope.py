"""Клас сітки матчу (основна / кваліфікація / невідомо). Лише за позитивною ознакою: відсутність ознаки кваліфікації не означає
основну сітку.
  QUALIFYING — джерело прямо каже, що це кваліфікація (прапорець true або слово qualif/qualification/qual у тексті етапу/турніру);
  MAIN       — джерело прямо каже, що це НЕ кваліфікація (прапорець false, повідомлений джерелом);
  UNKNOWN    — інакше (OddsPapi не має прапорця кваліфікації).
"""
import re

MAIN, QUALIFYING, UNKNOWN = "MAIN", "QUALIFYING", "UNKNOWN"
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
