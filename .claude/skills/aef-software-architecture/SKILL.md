---
name: aef-software-architecture
description: Designing software changes and systems - components, interfaces, data flow, dependencies, error handling, trade-offs and a step-by-step implementation plan. Use before implementing a non-trivial feature, refactoring, new service or ML pipeline, or when reviewing a design proposal.
---

# Software architecture

## Purpose
Produce a design that meets the requirements with the least complexity, fits the existing
codebase, and can be implemented and verified in small steps.

## When to use
- L-size features, new components, cross-module changes, refactoring plans.
- ML pipelines: data -> features -> training -> evaluation -> inference.
- Evaluating someone's design or an architecture decision record.

## Inputs
Requirements and acceptance criteria, constraints (latency, memory, GPU, cost, deadlines),
the relevant existing code, project profile.

## Procedure
1. **Requirements.** Functional requirements, non-functional constraints, explicit
   out-of-scope. Flag ambiguities that change the design.
2. **Current state.** How the affected area works now, with file references. Identify the
   seams where the change can attach.
3. **Options.** When a real trade-off exists, 2-3 options with effort, risk, runtime cost and
   reversibility. Otherwise one design.
4. **Design.** Components and responsibilities; public interfaces (function/class signatures,
   data schemas); data flow; error handling and failure modes; configuration; where state lives.
5. **Dependencies.** New libraries only with justification. Dependency direction between
   modules must not create cycles.
6. **Plan.** Ordered steps. Each step: goal, files, how to verify (test/command), and it leaves
   the system working. Put risky or uncertain parts first so they fail early.
7. **Tests.** What is covered by unit, integration and acceptance checks.
8. **Decision record.** For decisions that are costly to reverse, draft an entry from
   `.claude/aef/templates/docs/decision.md`.

## Tools
Read/Grep/Glob for code. Bash read-only. `aef-researcher` for external facts.

## Quality criteria
- Every abstraction answers a concrete requirement.
- Interfaces are specific enough to implement without guessing.
- The plan can be executed and verified step by step.
- ML designs state the split strategy, metric, baseline and reproducibility approach.

## Output
Sections 1-7 in Markdown; optional decision record draft; JSON contract as a subagent.

## Typical mistakes
- Designing for hypothetical future needs (plugin systems, generic frameworks).
- Ignoring the existing conventions and introducing a parallel structure.
- A plan with one giant "implement everything" step.
