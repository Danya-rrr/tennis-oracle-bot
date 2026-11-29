---
name: aef-debugging
description: Root-cause debugging - reproduce, isolate, form and test hypotheses, fix the cause and prevent regression. Use for errors, stack traces, wrong outputs, flaky tests, performance regressions, and ML issues such as NaN loss, divergence, or metrics that look too good.
---

# Debugging

## Purpose
Find and fix the root cause of a defect, not its symptom, and leave a test that prevents it
from returning.

## When to use
Any bug report, failing test, exception, unexpected output, slowdown, or suspicious ML metric.

## Inputs
Symptom description, error text/stack trace, steps or data to reproduce, environment
(OS, Python and library versions, CPU/GPU), what changed recently.

## Procedure
1. **Reproduce.** Get a minimal, deterministic reproduction. Prefer a failing test. If it does
   not reproduce, collect more data before changing code.
2. **Localize.** Narrow down: read the stack trace from the bottom of our code, bisect inputs,
   `git log`/`git bisect` for regressions, add temporary targeted logging.
3. **Hypothesize.** Write down 1-3 hypotheses with the evidence for each. Test the cheapest
   discriminating one first. One change at a time.
4. **Root cause.** Explain why the defect happens and why it was not caught earlier.
   "It works now" without an explanation is not a root cause.
5. **Fix.** Minimal fix at the cause. Check for the same pattern elsewhere (Grep).
6. **Verify.** Regression test fails before and passes after; full relevant suite passes.
7. **Clean up.** Remove temporary logging and debug code.
8. **Record.** If the cause is non-obvious, add a lesson to `.aef/knowledge/lessons.md`.

## ML-specific checklist
- NaN/inf: check inputs, learning rate, log/div of zero, fp16 overflow, exploding gradients.
- Loss not decreasing: overfit a single batch first; check labels alignment, loss/activation
  pairing, `model.train()`/`eval()`, optimizer receives the right parameters, zero_grad.
- Metrics too good: leakage (features built with future or target info, split after
  preprocessing, duplicates across splits).
- Non-reproducible: seeds (python, numpy, torch, CUDA), dataloader workers, nondeterministic ops.
- Shape/dtype/device mismatches: assert shapes at module boundaries.

## Tools
Bash for running tests and scripts, Grep/Read, `git log`/`git bisect`, debugger or logging.

## Quality criteria
Reproduction exists, root cause explained with evidence, regression test added, no unrelated
changes, temporary debug code removed.

## Output
Symptom -> root cause -> fix -> evidence (commands and results) -> regression test -> lessons.

## Typical mistakes
- Changing several things at once and not knowing which helped.
- Catching and silencing the exception.
- Fixing the test instead of the code.
