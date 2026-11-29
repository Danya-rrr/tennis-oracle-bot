---
name: aef-research
description: Evidence-based technical research - documentation lookup, version compatibility, comparing libraries or approaches, verifying claims from papers or blogs. Use when a decision depends on facts about external libraries, APIs or methods that may have changed or are not certain.
---

# Technical research

## Purpose
Answer a technical question with verified, versioned facts and a clear recommendation.

## When to use
- "Which library/approach should we use for X?"
- "Does API Y support Z in version N?" / "Why does this deprecation warning appear?"
- Before adopting a method from a paper or blog post.

## Inputs
The question, the decision it informs, project constraints (Python version, OS = Windows,
GPU/CPU, latency/memory budget, license), versions currently installed.

## Procedure
1. Restate the decision being made and the criteria (correctness, cost, maintenance, license).
2. Check what the project already uses: installed versions, existing code using the library.
3. Search primary sources: official docs for the installed version, changelog/release notes,
   GitHub issues for known bugs, source code when docs are unclear.
4. For comparisons: build a small table on the stated criteria. Include "do nothing / keep
   current" as an option when relevant.
5. For performance or accuracy claims: find the original benchmark/paper and its setup.
   Do not transfer numbers to our setting without saying the conditions differ.
6. When cheap and safe, verify with a tiny local check (`python -c ...`) instead of trusting docs.
7. Recommend one option with the main reason and the condition under which you would choose
   differently.

## Tools
WebSearch, WebFetch, Read/Grep for local usage, Bash for read-only version checks.
Context7 MCP, when configured, for library docs.

## Quality criteria
- Each fact has a source and a version. Sources are listed as links.
- Facts, inferences and unverified claims are clearly separated.
- The recommendation fits the project's constraints, not a generic setup.

## Output
Answer (5-15 lines), comparison table if applicable, sources, `unverified` list, JSON contract
when running as a subagent.

## Typical mistakes
- Reading docs for the latest version when the project pins an older one.
- Treating a single blog post or forum answer as authoritative.
- Recommending a new dependency where the standard library or an existing one suffices.
