# ADR-010: File triage before review

## Status
Accepted

## Context
Every file in `touched_files` currently goes through the same path: its patch is concatenated into one `diff_text` ([trigger.py](../../src/trigger.py)) and sent to the Foundry agent in a single review call ([diff-review.md](../specs/diff-review.md)). Lockfiles, generated/vendored files, and pure docs changes cost the same Foundry call as a genuine code change, wasting quota that [ADR-008](adr-008-primary-model-quota.md) already shows is scarce on this subscription — and, worse, they dilute the request with content the agent has no reason to comment on, which is the same "attention degrades as the diff grows" failure ADR-008 documented.

## Options considered
- **No triage (status quo)** — every touched file is sent for review regardless of content. Simplest, but keeps paying full review cost for files that structurally can't produce a meaningful finding (a lockfile has no "bug" or "missing test" in the reviewed categories).
- **Model-based triage, one batched classification call** — ask the agent to classify all touched files in one call before reviewing. Rejected: this recreates ADR-008's documented failure mode (multiple files in one request degrading quality) in a new place, to protect against the same problem elsewhere.
- **Model-based triage, one call per file** — a per-file classification call ahead of the review call. Rejected for now: doubles Foundry calls for every file that ends up reviewed anyway, and there's no second, cheaper model with quota on this subscription ([ADR-008](adr-008-primary-model-quota.md)) to run classification on instead of the primary reviewer model.
- **Pure heuristic triage (chosen)** — classify each touched file by path/extension against a fixed rule set (lockfiles, generated/vendored paths, binary files with no patch, pure-docs files → `skip`; everything else → `review`). Zero additional Foundry calls, zero added latency, zero quota cost. Matches standard practice elsewhere (`.gitattributes` generated markers, Dependabot path-ignore, CI docs-only skips) for exactly this class of problem.

## Decision
Triage is a **pure heuristic**, applied per file, with no model call: a fixed rule set matches file paths/extensions and classifies each touched file as `skip` or `review` — a binary decision, not a graded one. `skip`ped files are dropped from both `touched_files` and `diff_text` before diff-review runs, and the decision (and reason) is logged.

A third, "light review" tier was considered and rejected: there's no mechanism in the pipeline today that would do anything different for a "lightly" reviewed file than a fully reviewed one (both still collapse into the same single combined Foundry call — [diff-review.md](../specs/diff-review.md)) — until fan-out-per-file exists. Adding a tier with no distinct behavior behind it would be speculative. If a graded tier is ever justified (e.g. fan-out-per-file wants to run fewer focus categories against some files), that's a decision for whichever future ADR introduces that behavior, not this one.

## Consequences
- A new capability, with its own spec ([file-triage.md](../specs/file-triage.md)) — triage runs between trigger and diff-review, filtering the data trigger already fetched rather than changing what trigger fetches. [mr-trigger.md](../specs/mr-trigger.md)'s requirements are unaffected: trigger still fetches the *full* diff and touched-files list: triage is a separate, later filtering step.
- The heuristic rule set (which paths/extensions count as lockfile/generated/docs) lives in code and is a maintenance surface: a new ecosystem's lockfile format or generated-file convention won't be skipped until someone adds a rule. Accepted — the cost of a missed `skip` is just one wasted review call, not a wrong finding.
- A file with no patch (GitHub reports `patch: None` for binary files, already handled distinctly in `trigger.py`) is classified `skip` by the same mechanism — there's no diff content to review regardless.
- If a PR's *entire* touched-files list is classified `skip`, diff-review still runs with an empty file list and reports its normal "no findings" result — triage does not introduce a new no-review-at-all path; [comment-posting.md](../specs/comment-posting.md)'s requirement 4 (always confirm the bot ran) still holds.
- Revisit toward model-based or graded triage only if the heuristic demonstrably misclassifies files in practice, or if a future capability (e.g. fan-out-per-file) gives a third tier an actual behavioral meaning — not speculatively.
