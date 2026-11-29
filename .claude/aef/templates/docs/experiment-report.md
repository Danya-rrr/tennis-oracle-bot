---
id: EXP-NNN
date: YYYY-MM-DD
status: planned | running | done | abandoned
hypothesis: ""
---

## Setup
- Code: commit <sha>, config: <path>
- Data: version/snapshot, split strategy
- Seeds: ...
- Environment: Python, torch/lib versions, GPU

## Baseline
Metric(s) and value(s) with the same split and seeds.

## Results
| Run | Change | Metric | Delta vs baseline | Seeds |
|---|---|---|---|---|

## Validity checks
- [ ] No leakage between splits
- [ ] Test set not used for tuning
- [ ] Repeated with >= 3 seeds or justified otherwise
- [ ] Reproducible from commit + config

## Conclusion
Supported / not supported / inconclusive, and why. Lesson status: hypothesis | validated.
