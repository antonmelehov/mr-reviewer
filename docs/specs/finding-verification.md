# Spec: finding-verification

Capability: given the merged `list[Finding]` from [diff-review](diff-review.md), verify each finding against the full current content of the file it belongs to, via a second, independent Foundry agent whose job is to try to disprove it — producing a genuine confidence signal, separate from the proposer's severity. Does not decide what happens to a disproved finding on the PR (that policy lives in `src/orchestrator.py`) or how confidence drives inline-vs-summary placement (see [comment-posting](comment-posting.md)). Since [ADR-014](../adrs/adr-014-finding-memory.md), a file's call made by this capability may also carry a continuity-check section for that same file's previously-tracked findings — see [finding-memory.md](finding-memory.md) for that half of the contract; the new-candidate verification contract below (requirements 1-9) is unchanged by that addition.

Context: [ADR-013](../adrs/adr-013-skeptic-verification.md) (skeptic verification, separate agent, one call per file), [ADR-014](../adrs/adr-014-finding-memory.md) (the same per-file call may also carry a continuity check).

## Requirements
1. Findings are grouped by file. One Foundry call is made per file that has at least one new candidate finding — never per finding, never one call for the whole PR — mirroring the batching shape [diff-review.md](diff-review.md) already uses per file ([ADR-013](../adrs/adr-013-skeptic-verification.md)). A file may also receive a call solely because it has prior tracked findings to continuity-check, with no new candidates at all — that trigger condition belongs to [finding-memory.md](finding-memory.md), not this capability.
2. Each finding in a file's call is tagged with an explicit index. The agent's response must contain exactly one verdict per index (`0..N-1` for `N` findings in that call) — no fewer, no more, no duplicates — matched back to the originating finding by that index, never assumed by response-list position alone.
3. A verdict has the shape: `confirmed` (bool), `confidence` (`high`/`medium`/`low`, meaningful only when `confirmed` is true), `reasoning` (human-readable). 
4. The context given to the agent is fetched directly by this capability's own code — the file's full current content, and the repo's full file listing — and embedded in the prompt. No tool-calling loop is used for this agent: the code already knows what's relevant, unlike diff-review's proposer which doesn't know upfront whether it'll need extra context.
5. If a file's response cannot be parsed into exactly one verdict per expected index (malformed JSON, missing required field, wrong count, duplicate or missing index), one repair attempt is made: a second call is sent containing the original request, the bad output, and the parse error — reusing the same mechanism [diff-review.md](diff-review.md) requirement 7 uses. If the repair response also fails to parse/match, that file's verification is treated as failed per requirement 6.
6. If a file's verification fails outright (the agent call errors, fetching the file's content or the repo listing fails, or the response still doesn't parse/match after the repair attempt), that file's findings are **not dropped** — every finding in that file comes back marked unverified (`confirmed: None`, `confidence: None`).
7. This capability never drops a disproved finding itself — it reports every verdict it produces, including disproved ones. Dropping a disproved finding is a policy decision made by the caller, not this capability.
8. Output preserves the original input findings' order, regardless of which file's call completed first.
9. Every run is logged: how many findings per file were confirmed, disproved, or left unverified.
10. A skeptic prompt is size-capped: the embedded file is at most `MAX_SKEPTIC_FILE_CHARS` (100,000 characters) and the path listing is at most `MAX_SKEPTIC_LISTING_PATHS` (2,000 paths). Over either cap, that file fails with an explicit size error and follows requirement 6 (new findings unverified, prior findings carried forward). The question-answering call uses the same file-size cap and fails into conversational-reply's stored-reasoning fallback. Foundry clients are constructed with `FOUNDRY_CLIENT_TIMEOUT_SECONDS` (600), which the installed OpenAI client constructor accepts. `responses.create` itself has no timeout argument.

## Scenarios

**Single finding confirmed**
- Given a file has exactly one candidate finding
- When finding-verification runs
- Then one call is made for that file, and the returned verdict is matched to that finding by its index

**Multiple findings in one file are batched**
- Given a file has three candidate findings
- When finding-verification runs
- Then exactly one call is made for that file, carrying all three findings tagged by index, and three verdicts come back correctly matched by index regardless of the order the agent lists them in its response

**Finding is disproved**
- Given the full file content shows a candidate finding doesn't actually hold (e.g. a null check exists outside the diff hunk)
- When finding-verification runs
- Then the verdict for that finding has `confirmed: false`, and it is still included in this capability's output (not silently dropped here)

**Verification context is fetched directly, not via a tool call**
- Given a file has a candidate finding
- When finding-verification runs
- Then the file's full content and the repo's file listing are fetched by this capability's own code and included in the prompt; no tool-calling round trip occurs

**Malformed verdict response is repaired**
- Given a file's first verdict response fails to parse, or doesn't contain exactly one verdict per expected index
- When finding-verification runs for that file
- Then one repair call is sent with the original request, the bad output, and the parse error, and the retried response's verdicts are used if they parse and match correctly

**Verification fails outright for a file**
- Given a file's agent call errors, or its response still doesn't parse/match correctly even after the repair attempt, or fetching its content/the repo listing fails
- When finding-verification runs
- Then every finding in that file is returned as unverified (`confirmed: None`) — none of them are dropped

**Output order is preserved**
- Given findings span multiple files, verified in parallel
- When finding-verification runs
- Then the returned list preserves the original input findings' order, regardless of which file's call finished first

## Definition of Done
- [x] A single finding is verified via one call and matched back correctly by index
- [x] Multiple findings in one file are batched into a single call and all matched back correctly by index — defended with a test where the response lists verdicts out of index order
- [x] A disproved finding comes back with `confirmed: false` and is still present in this capability's output
- [x] The file's full content and the repo's file listing are fetched directly in code and included in the prompt, with no tool-calling loop used
- [x] A malformed or index-mismatched verdict response triggers exactly one repair call, and a correctly-parsed repair response is used
- [x] A file whose verification fails outright (call error, content-fetch error, or still-malformed after repair) returns every one of that file's findings as unverified, none dropped
- [x] Output preserves original input findings' order regardless of per-file call completion order — defended with a dedicated test using a real `ThreadPoolExecutor` and a barrier to prove calls overlap
- [x] Every run's per-file confirmed/disproved/unverified counts are logged
