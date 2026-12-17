# Spec: finding-memory

Capability: persist confirmed findings' identity across runs on the same PR, and use a continuity check — not re-derived key matching — to decide whether a previously-reported finding is still genuinely present. Does not decide severity/confidence for a brand-new candidate finding (that's [finding-verification](finding-verification.md)'s job) or how tracked findings get rendered/posted (that's [comment-posting](comment-posting.md)'s job). Also carries human-dismissed findings so [conversational-reply](conversational-reply.md) can feed them back as suppression context — see requirement 10.

Context: [ADR-014](../adrs/adr-014-finding-memory.md) (persisted finding memory, supersedes [ADR-003](../adrs/adr-003-comment-posting.md)'s dedup mechanism), [ADR-015](../adrs/adr-015-conversational-replies.md) (adds `reasoning`/`dismissed` and the suppression contract).

## Requirements
1. A confirmed finding (new or continuing) is represented as a `TrackedFinding`: a stable `id`, `file`, `category`, `severity`, `message`, `line`, `confidence`, `reasoning` (the verifying call's own explanation), and `dismissed` (default `False`, set `True` only by an authorized "false positive" reply). [conversational-reply](conversational-reply.md) answers a question with a fresh skeptic call and uses stored `reasoning` only when that call fails. Only confirmed findings are tracked — disproved findings are dropped entirely (unchanged from [ADR-013](../adrs/adr-013-skeptic-verification.md)), and unverified findings (a skeptic call failed outright for that file) are never tracked, only ever shown in the summary for the run in which they occurred.
2. The current set of `TrackedFinding`s is encoded as JSON, then base64-encoded, then embedded in the PR's summary comment as a hidden block (`<!-- mr-reviewer:state:{b64} -->`), next to the existing summary marker. Base64 encoding is required, not optional — a finding's message could contain the literal substring `-->`, which would otherwise corrupt the HTML comment and the parser.
3. Decoding the prior state never raises. A missing state block means there is no prior state (an empty list) and the run continues. A corrupted base64 payload, invalid JSON, or an unexpected shape is not treated as a clean empty review: the run leaves the existing summary comment and inline comments in place and does not write a new state block. `reasoning` and `dismissed` are optional on a persisted finding — state written before they existed decodes with their defaults (`None`, `False`) rather than being rejected as malformed.
4. On each run, for every file that (a) is still part of the current diff (kept by triage) and (b) has `TrackedFinding`s persisted from a prior run, a continuity check asks: is each of those findings still genuinely present, given the file's current full content? This is a semantic check (via the skeptic agent), not a re-derived key match.
5. A continuity check's per-finding verdict is `still_present` (true/false) plus, when true, an updated `confidence`/`line`/`reasoning`.
6. If continuity-checking fails outright for a file (the call errors, or its response still doesn't parse/match even after one repair attempt), that file's prior `TrackedFinding`s are carried forward **unchanged** (same id, line, message, confidence) — not dropped. A transient failure must never silently lose track of a previously-confirmed issue.
7. A file that is no longer part of the current diff (not kept by triage, or simply not touched by this push) has its prior non-dismissed `TrackedFinding`s silently dropped from the new state — no continuity call is made for it. Dismissed findings are the exception (requirement 10).
8. **Dedup rule:** if a continuing `TrackedFinding` already exists for a `(file, category)` this run, any newly-confirmed candidate finding this run for that same `(file, category)` is treated as a redundant rediscovery of the same issue and is not separately tracked or assigned a new id.
9. A `TrackedFinding`'s `id` is assigned once, the first time it's confirmed, and carried forward unchanged for as long as it continues to be reported (including through line shifts and message rewording) — it is never regenerated for the same logical finding.
10. A finding with `dismissed: true` is carried forward into every future run's state unchanged, forever, by this capability — it is never continuity-checked (there is no "is this dismissed finding still present" question to ask) and never dropped by the file-no-longer-in-diff rule, including when triage keeps no files at all. While its file is absent from the kept set it is only stored, not sent to the skeptic. When that same path is kept again, it is handed to that file's skeptic call as suppression context so a newly-confirmed candidate that is the same underlying issue is not tracked as a fresh finding ([skeptic-agent-instructions.md](skeptic-agent-instructions.md)). Suppression is by path: a rename does not match.

## Scenarios

**First confirmation assigns an id**
- Given a brand-new confirmed finding with no corresponding prior state
- When this run's tracking step runs
- Then it is assigned a fresh id and included in the new state

**Reworded or line-shifted finding is recognized as continuing**
- Given a prior `TrackedFinding` and a new run where the underlying file's content shows the same issue still holds, even though its line shifted or its wording would differ if freshly proposed
- When the continuity check runs for that file
- Then the verdict is `still_present: true`, and the finding keeps its original id with an updated line/confidence

**Resolved finding is dropped**
- Given a prior `TrackedFinding` whose file's current full content shows the issue no longer holds
- When the continuity check runs for that file
- Then the verdict is `still_present: false`, and the finding is not carried into the new state

**Continuity check fails outright**
- Given a file's continuity call errors, or its response still fails to parse/match after one repair attempt
- When the tracking step runs
- Then every prior `TrackedFinding` for that file is carried forward unchanged into the new state, not dropped

**File drops out of the diff**
- Given a file with prior non-dismissed `TrackedFinding`s is no longer part of the current diff
- When the tracking step runs
- Then no continuity call is made for that file, and those prior findings are not carried into the new state

**Dismissed finding survives its file leaving the diff**
- Given a `TrackedFinding` has `dismissed: true` and its file is not in the kept set, including when the kept set is empty
- When the tracking step runs
- Then the dismissed finding is still in the new state, and no skeptic call is made for that file

**Duplicate rediscovery is deduped**
- Given a continuing `TrackedFinding` for `(file.py, bug)` and a newly-confirmed candidate this run also for `(file.py, bug)`
- When the tracking step runs
- Then only the continuing finding is kept; the new candidate is not separately tracked

**Missing state is an empty review**
- Given the summary comment has no state block
- When state is decoded
- Then it decodes to an empty list, and the run proceeds as if there were no prior findings

**Corrupted state is left untouched**
- Given the summary comment has a state block that is corrupted base64, invalid JSON, or an unexpected shape
- When the tracking step runs
- Then the run does not raise, does not post "No issues found.", and does not delete inline comments

**Old-format state decodes with new fields defaulted**
- Given a state block persisted before `reasoning`/`dismissed` existed
- When state is decoded
- Then each finding decodes successfully with `reasoning: None` and `dismissed: False`

**Dismissed finding persists indefinitely and suppresses rediscovery**
- Given a `TrackedFinding` has `dismissed: true`
- When the tracking step runs on a later push, with or without a new candidate for the same issue
- Then the dismissed finding is carried into the new state unchanged, is not continuity-checked, and is passed to the skeptic as context for that file

## Definition of Done
- [x] A brand-new confirmed finding is assigned a fresh id on first confirmation
- [x] A finding whose line or wording changed between runs, but is still genuinely present, is recognized as continuing (same id, updated line/confidence) rather than treated as new-plus-stale
- [x] A finding the continuity check confirms is resolved is dropped from the new state
- [x] A file whose continuity check fails outright has all of its prior findings carried forward unchanged, none dropped
- [x] A file no longer part of the current diff has its prior non-dismissed findings dropped from state, with no continuity call made for it — defended in `src/orchestrator.py` (filters non-dismissed prior state to currently-touched files before calling the skeptic) and a dedicated orchestrator test
- [x] A newly-confirmed candidate colliding on `(file, category)` with a continuing finding is not separately tracked
- [x] State encoding round-trips correctly, including a message containing the literal substring `-->`
- [x] State decoding never raises on a missing, corrupted, or invalid-JSON state block. A missing block is empty prior state. A corrupt block leaves the existing summary and inline comments in place.
- [x] A state block written before `reasoning`/`dismissed` existed still decodes, with both fields defaulted
- [x] A dismissed finding is carried forward unchanged indefinitely, including when its file leaves the diff or triage keeps nothing, skipped by continuity-checking, and passed to the skeptic as suppression context only when that same path is kept again
