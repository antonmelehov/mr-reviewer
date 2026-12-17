# Spec: comment-posting

Capability: take the verified findings (or no-findings, or failure) result from [diff-review](diff-review.md) and [finding-verification](finding-verification.md), and post/update comments on the PR, without spamming duplicates on re-push.

Context: [architecture.md](../../architecture.md) step 4, [ADR-003](../adrs/adr-003-comment-posting.md) (hybrid summary + inline, dedup via marker), [ADR-013](../adrs/adr-013-skeptic-verification.md) (confidence now comes from the skeptic, not severity), [ADR-014](../adrs/adr-014-finding-memory.md) (dedup is now by persisted id, not a re-derived key; see [finding-memory](finding-memory.md) for how that id/state is produced).

## Requirements
1. One summary comment is posted per PR, carrying an overview and severity/category counts, plus inline comments for high-confidence findings that have a line (per [ADR-003](../adrs/adr-003-comment-posting.md)'s hybrid approach). "High-confidence" means [finding-verification.md](finding-verification.md) returned `confirmed: true` and `confidence: "high"` for that finding — **not** the finding's own `severity` ([ADR-013](../adrs/adr-013-skeptic-verification.md) separates these two concepts; severity still drives the summary's "by severity" breakdown, confidence alone drives inline-eligibility). A finding with `dismissed: true` ([ADR-015](../adrs/adr-015-conversational-replies.md)) is never inline-eligible and is not included in the counts. Every other surviving finding is one file's message, listed in the summary under "Not posted inline" — there is no multi-file finding. A high-confidence finding with no line stays in that list because GitHub inline comments need a line.
2. The summary comment is located via a hidden marker and updated in place (not recreated) on every subsequent push to the same PR.
3. Inline comments from a prior run are tracked **by the persisted `id` [finding-memory.md](finding-memory.md) assigns each tracked finding** ([ADR-014](../adrs/adr-014-finding-memory.md)) — not by re-deriving a `(path, line, category)` key from GitHub's live comment list — so re-pushing with the same (or a reworded/line-shifted but still-continuing) finding doesn't duplicate comments, and a finding no longer tracked (resolved, disproved, or its file no longer in the diff) has its inline comment removed rather than left stale. A continuing finding at an unchanged line has its existing comment's body updated in place; one whose line shifted has its old comment deleted and a new one created carrying the same id.
4. On every run, the current tracked-findings state is embedded as a hidden block in the summary comment, next to the summary marker, so the next run can read it back ([finding-memory.md](finding-memory.md) requirement 2).
5. A "no findings" result from diff-review produces an explicit "no issues found" summary comment — not silence. The developer should always get confirmation the bot ran.
6. A failure result from diff-review (it couldn't complete the review) produces a summary comment stating the review failed to complete — not silence.
7. A partial result from diff-review — some files' findings came back, but one or more files' calls failed ([ADR-011](../adrs/adr-011-fan-out-per-file.md)) — produces a summary comment that includes the successful findings' counts *and* explicitly names the file(s) that could not be reviewed. This is distinct from requirement 6 (total failure): the review did partially complete, and the comment says so plainly rather than presenting the result as if every touched file was covered.
8. Comments are posted using the GitHub Actions-provided `GITHUB_TOKEN`, not a personal access token ([AGENTS.md](../../AGENTS.md) secrets rule).
9. All of the bot's comments/reviews use a consistent identity and marker so this capability can reliably find its own prior comment, never mistaking another user's comment for its own.
10. A finding the skeptic disproved never reaches this capability at all — it is dropped upstream (`src/orchestrator.py`, per [ADR-013](../adrs/adr-013-skeptic-verification.md)). This capability has no "dismissed" display for it; a disproved finding's absence is indistinguishable from it never having been raised.
11. A finding the skeptic could not verify (its file's verification call failed outright, even after a repair attempt) is never promoted to inline, regardless of the finding's own severity — it is included in the summary's counts like any other surviving finding, but treated the same as a non-high-confidence finding for inline purposes.

## Scenarios

**First review on a PR**
- Given a PR has findings from diff-review for the first time
- When comment-posting runs
- Then it creates a new summary comment (with marker) plus inline comments for the high-confidence findings

**Re-push with unchanged findings**
- Given a summary comment and inline comments already exist from an earlier run on this PR
- When comment-posting runs again with the same findings
- Then the summary comment is updated in place and no duplicate inline comments are created

**Fixed finding on re-push**
- Given an inline comment was posted for a finding on a specific line
- When a later push resolves it — continuity says it is no longer present, or its file left the diff — 
- Then comment-posting removes that inline comment rather than leaving it stale. The proposer omitting it on this run is not, by itself, enough.

**Continuing finding at an unchanged line**
- Given a tracked finding's inline comment already exists at a given line, and this run's state still tracks it at that same line
- When comment-posting runs
- Then the existing comment's body is updated in place (no delete, no duplicate)

**Continuing finding whose line shifted**
- Given a tracked finding's inline comment exists at line N, and this run's state tracks it (same id) at a different line M
- When comment-posting runs
- Then a new comment is created at line M, carrying the same id in its marker, and the comment at line N is deleted only after that create succeeds. If the create fails, the comment at line N is left in place.

**Clean diff**
- Given diff-review returns "no findings"
- When comment-posting runs
- Then it creates or updates the summary comment to explicitly state no issues were found

**diff-review failure**
- Given diff-review reports a total failure for this run (every file's call failed)
- When comment-posting runs
- Then it creates or updates the summary comment to state the review could not complete

**diff-review partial result**
- Given diff-review returns findings for some files and an explicit list of file(s) that could not be reviewed
- When comment-posting runs
- Then the summary comment includes the normal findings counts and separately names the file(s) that could not be reviewed, rather than presenting the result as full PR coverage

**Disproved finding is absent**
- Given the skeptic disproved one of the proposer's findings
- When comment-posting runs
- Then that finding does not appear in the summary counts or as an inline comment — its absence is indistinguishable from never having been raised

**Unverified finding stays summary-only**
- Given a finding's file could not be verified (the skeptic's call for that file failed outright, even after a repair attempt)
- When comment-posting runs
- Then that finding is included in the summary's counts but is never posted as an inline comment, regardless of its severity

## Definition of Done
- [x] First run on a PR creates a summary comment (with marker) and inline comments for high-confidence findings
- [x] A re-push with unchanged findings updates the existing summary comment in place, with no duplicate inline comments — observed directly: same comment IDs across repeated pushes
- [x] A fixed finding has its inline comment removed/resolved on the next run, not left stale — observed directly: inline comment deleted once its finding disappeared
- [x] A "no findings" result produces an explicit "no issues found" comment, not silence
- [x] A total diff-review failure produces a comment stating review could not complete, not silence
- [x] A partial diff-review result produces a summary comment naming the unreviewed file(s) alongside the findings that did come back
- [x] All comments are posted using the Actions-provided `GITHUB_TOKEN`, no personal token
- [x] The bot's own prior comment/review is reliably located via its marker/identity, never confused with another user's comment — observed directly (a real human comment was never touched across 4 live runs) and defended with regression tests for a marker-containing foreign comment
- [x] A disproved finding never appears in the summary counts or as an inline comment
- [x] An unverified finding appears in the summary counts but is never posted inline, regardless of severity
- [x] A continuing finding at an unchanged line has its inline comment body updated in place via `edit()`, not deleted and recreated
- [x] A continuing finding whose line shifted has its old-line comment deleted and a new one created at the current line, carrying the same id
- [x] The current tracked-findings state round-trips through the summary comment's hidden block across runs
- [x] A dismissed finding is never posted inline, regardless of its confidence
