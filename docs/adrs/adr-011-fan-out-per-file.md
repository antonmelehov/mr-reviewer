# ADR-011: Fan-out per file

## Status
Accepted

## Context
[ADR-008](adr-008-primary-model-quota.md) documents a confirmed quality failure in the current single-call design: `gpt-oss-120b` (the only quota-available model for this subscription) reliably finds real planted issues — a divide-by-zero bug, a missing docstring, a missing test — when given one small file's diff in isolation, but returned **zero** findings for that same file once combined into one request alongside four other, mostly-clean files (~9.4k chars total). ADR-008's own revisit clause names the fix: *"per-file review calls instead of one joined diff, at the cost of more Foundry API calls per PR."* `src/diff_review.py` today builds exactly one combined prompt for every touched file and makes exactly one Foundry call per PR — the thing ADR-008 flagged as the quality risk.

## Options considered
- **Status quo (one call per PR)** — simplest, cheapest in call count, but is the exact shape ADR-008 showed degrades quality as diff size/file count grows.
- **Per-file × per-category** (one call per touched file per review category — bug/security/missing_test/style — 4x the calls) — ADR-008's own anecdote already shows a single isolated file's call returning findings across *multiple* categories (bug + missing_test + security + style) in one shot; the documented failure is cross-file dilution, not within-file category confusion. A 4x split has no supporting evidence of need and would repeat the speculative-scope mistake [ADR-010](adr-010-file-triage.md) already rejected (its three-way `skip|light|full` split, rejected for having no behavior to back it). Rejected for now.
- **Per-file only (chosen)** — one Foundry call per touched (post-triage) file, each still covering all four categories and each still carrying its own [ADR-009](adr-009-malformed-response-repair.md) repair attempt. Matches exactly what ADR-008's revisit clause named, with evidence behind it.

## Decision
Replace the single whole-diff Foundry call with **one call per kept file**, run in parallel via `concurrent.futures.ThreadPoolExecutor` (capped at `min(len(files), 8)` workers). Thread-based concurrency is chosen because the real client (`openai.OpenAI`, returned by `project_client.get_openai_client(...)`) is synchronous and the workload is I/O-bound HTTP calls — threads release the GIL during socket I/O, giving real wall-clock parallelism without an async rewrite of `main.py`/`orchestrator.py` (an `asyncio`/`AsyncOpenAI` path exists but isn't adopted anywhere in this repo today, and switching now is disproportionate to the problem). `concurrent.futures` is stdlib — no new dependency, consistent with [ADR-006](adr-006-implementation-language.md)'s minimal-dependency bias for this CI step.

Results are collected in original file-submission order (not completion order) for deterministic output. If a file's call fails — Foundry call error, or a response that still won't parse after the ADR-009 repair attempt — that failure is recorded per-file rather than aborting the whole run:
- If **some but not all** files fail, the review reports the successful files' findings and explicitly lists which file(s) could not be reviewed. This is a labeled partial result, not the fabricated-completeness outcome [diff-review.md](../specs/diff-review.md) requirement 5 forbids — the distinction is explicitness, not completeness.
- If **all** files fail, the run reports total failure, unchanged from today's behavior.

The old whole-diff entry point is removed, not kept as a fallback — the joined-diff call is the exact mechanism being eliminated.

## Consequences
- Addresses ADR-008's "known quality limitation" bullet as named in its own revisit clause — that bullet stays in ADR-008 as historical record of why this ADR exists, rather than being deleted.
- More Foundry API calls per PR (one per kept file instead of one per PR) — accepted cost, explicitly anticipated by ADR-008. `gpt-oss-120b`'s TPM quota (5000k) is not the constraint; this doesn't change that.
- [diff-review.md](../specs/diff-review.md) and [comment-posting.md](../specs/comment-posting.md) need requirement/scenario updates for the per-file call shape and the partial-failure contract.
- [file-triage.md](../specs/file-triage.md)'s `TriageResult` changes shape: it now passes through per-file patch data instead of a single joined `diff_text` string, since fan-out needs each file's patch independently rather than pre-joined. Triage's own skip/review classification logic is unchanged.
- Introduces this repo's first concurrency primitive (`concurrent.futures`) — nothing in `src/` used threading/asyncio before. Scoped narrowly to parallelizing independent per-file Foundry calls, not a general-purpose concurrency layer.
- Read-only tool use (giving the agent `get_file`/`find_tests`) is explicitly out of scope here — it depends on this ADR (a tool call is ambiguous when one request still covers multiple files) and introduces its own separate concern (Foundry's `FunctionTool` is schema-only; the client must execute the call locally and loop back with `function_call_output`). That's a future ADR.
- Revisit the per-file×category split only if a *new*, evidenced case of within-file category confusion shows up — not speculatively.
