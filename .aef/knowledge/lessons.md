# Lessons learned

Each entry: status `hypothesis` (observed once / not verified) or `validated` (evidence below).
Never upgrade to `validated` without evidence.

<!--
## L-001 - short title
- status: hypothesis | validated
- date: YYYY-MM-DD
- scope: where this applies (module, library version, data source)
- source: task id, experiment id, link
- lesson: what to do or avoid
- evidence: test, experiment, commit
-->

## L-001 - Validate fuzzy name matching on full-name corpora, not only on the journal
- status: validated
- date: 2026-11-27
- scope: itfbot/journals/predictions.py same_player/_toks; also matchid.py name_tokens
- source: T-001 (review by aef-code-reviewer)
- lesson: NFKD+strip-combining does not fold ø/đ/æ/ß (they must be transliterated before `[^a-z]` filtering);
  2-letter surnames (Li, Ng, Ma) collide with particles (de, el, van) and with 2-letter given-name syllables (Yu, Ji).
  Checking old vs new only on predictions.csv names showed 0 changes because they are almost all "Surname I.";
  scanning ~16k Sackmann full names exposed new false positives and a wrong-winner path in fill_results.
  When a fuzzy matcher becomes looser, also check every caller that derives direction/identity from it.
- evidence: tests/test_predictions.py NamesAndMarketTests (failed before, pass after); Sackmann scan:
  old false matches removed 3105, new 575, short-form self-match failures 372 -> 78.
