# Progress log

Append-only. Newest entries at the bottom. Format:

## YYYY-MM-DD HH:MM - T-XXX - short title
- Done: ...
- Checks: tests pass/fail, lint pass/fail
- Next: ...

## 2026-11-26 - T-000 - AEF scaffold created
- Done: `.aef/` created by init-project.ps1
- Next: run /aef-new-project to audit the repository and fill the profile

## 2026-11-27 - T-000 - AEF onboarding audit
- Done: architect audit (module map, data flow, risks) and QA assessment; profile, architecture, context,
  tasks and onboarding report written. Verified the same_player matching bug and the uncapped Apify call in auto.
- Checks: tests pass (`python -m unittest discover -s tests -b`: 1095 OK, 2 skipped, 301 s; state files unchanged);
  lint not configured.
- Next: T-001 (same_player bugfix); T-002 needs owner's Apify cap value.
