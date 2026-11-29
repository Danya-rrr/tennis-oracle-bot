---
name: aef-review
description: Self-review checklist for a finished diff - correctness, requirements, security, data safety, tests, maintainability. Use before declaring an M/L task done and for any change touching money, secrets, journals or the match database.
argument-hint: "<base branch or commit range>"
---

# Self-review

Range: $ARGUMENTS (default `git diff master...HEAD`).

You wrote this code, so you are biased towards it. Run the checks first, then review a green
build as if someone else wrote it. A fresh session is the better reviewer for risky changes.

## Procedure
1. Re-read the acceptance criteria. Then read the full diff and the whole body of every changed
   function and its callers, not only the changed lines.
2. Check in this order:
   - correctness: wrong conditions, off-by-one, None/empty/NaN, concurrency, resource leaks,
     error propagation;
   - requirements: each criterion is met, with evidence;
   - security: secrets in code or logs, unsafe deserialization, injection, path traversal;
   - data and money: journals and `data/` never lose or duplicate rows, paid calls are capped and
     not retried blindly, no leakage, chronological splits only;
   - tests: they check behavior, they can fail, edge cases and dates/time zones are covered;
   - maintainability: duplication, dead code, needless abstraction, new dependency.
3. Every finding has `path:line`, a concrete failure scenario and a fix. Doubts that you cannot
   substantiate go to "not verified".

## Output
Findings by severity (critical = wrong results, data loss, security; major = bug in a realistic
case or missing requirement; minor; info), then what was fixed and what stays open. Say that this
was a self-review.
