# ADR-009: Malformed agent response repair loop

## Status
Accepted — one repair attempt, then failure, is unchanged. [ADR-013](adr-013-skeptic-verification.md) moved that helper into `src/foundry_agent.py`, shared by the proposer, the skeptic, and question answering. Sentences below that keep the repair inside `review_diff()` only are historical.

## Context
[diff-review.md](../specs/diff-review.md) (requirement 5) says a Foundry agent call failure or timeout must produce an explicit failure for that run, never partial or fabricated findings. `src/diff_review.py` currently applies that same all-or-nothing rule to a case ADR-008 didn't anticipate: the agent call *succeeds*, but `_parse_findings`/`_parse_finding` reject the response — malformed JSON, a missing required field, an unrecognized `category`/`severity`, or a non-integer `line` (all covered by `tests/test_diff_review.py`). Today any of these raises `DiffReviewError` immediately and discards the entire review, even though the underlying model call worked and the rest of the response may have been fine.

This gets more likely, not less, once [fan-out per file/focus] ships — more Foundry calls per PR means more chances for one response to come back malformed — so it's worth fixing at the single-call level first, independent of that larger change.

## Options considered
- **Status quo (fail immediately)** — simplest, matches today's code, but throws away a whole review over what might be one stray field, with no chance for the model to self-correct a likely one-off formatting slip.
- **Lenient partial parsing** (drop individually malformed findings, keep the rest of the response) — no extra API call, but silently hides response-quality problems: a systemic schema drift (e.g. the agent instructions and the parser going out of sync) would quietly degrade into fewer findings per run instead of surfacing as an error. Also sits awkwardly next to requirement 5's "never return partial findings as if complete."
- **Repair loop (chosen)** — on a parse failure, make exactly one more Foundry call containing the original request, the model's bad output, and the parser's exact error message, asking it to return corrected JSON; parse that response once. If it still fails to parse, raise `DiffReviewError` exactly as today.
- **Multi-turn thread-based retry** (use Foundry Agent Service's thread/conversation state instead of a fresh stateless call) — would let the repair call reference the original turn implicitly, but `OpenAIClientLike`'s current shape (`responses.create(input: str)`) is a single-shot call with no thread continuity; adopting threads is a bigger client/protocol change than this fix needs.

## Decision
Add one bounded repair attempt inside `review_diff()`: when parsing the first response fails, issue a second Foundry call whose input includes the original prompt, the first response's raw output, and the parser's error message, then parse that response. Exactly one repair attempt — a second parse failure raises `DiffReviewError` as it does today. No thread/conversation state is introduced; the repair call is built as a second ordinary stateless `responses.create(input=...)` call, consistent with `OpenAIClientLike`'s existing shape.

## Consequences
- A malformed response now costs at most one extra Foundry API call before failing — acceptable since it's capped at one retry, not a loop, and malformed responses are expected to be rare.
- [diff-review.md](../specs/diff-review.md) needs a new requirement and scenario (first response malformed, repair call returns valid JSON → success; both malformed → failure as before) and corresponding Definition of Done entries.
- Both the original parse failure and the repair attempt's outcome must be logged, per diff-review.md requirement 6 (every run logged) — a repair that fixes the problem should still be visible in logs, not silently invisible.
- No change to `comment_posting.py`, `orchestrator.py`, or the Foundry agent's checked-in instructions ([diff-review-agent-instructions.md](../specs/diff-review-agent-instructions.md)) — this is contained entirely inside `review_diff()`'s existing error path.
- Still strictly bounded to one retry: if the agent is systemically producing bad output (not a one-off), the repair loop will not mask that — it fails the same as today, just one call later.
