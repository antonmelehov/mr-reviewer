# Spec: diff-review

Capability: given the kept (post-triage) files from [file-triage](file-triage.md), produce structured review findings by calling the Foundry agent **once per file, in parallel**, and merging the results. Does not cover how findings get posted on the PR (see [comment-posting](comment-posting.md)).

Context: [architecture.md](../../architecture.md) step 3, [ADR-004](../adrs/adr-004-agent-hosting.md) (agent hosting), [ADR-005](../adrs/adr-005-claude-access-path.md) (model access/fallback), [ADR-011](../adrs/adr-011-fan-out-per-file.md) (fan-out per file).

## Requirements
1. Each file's diff is reviewed against four categories: obvious bugs, security smells, missing tests/null-checks, style.
2. Review is scoped strictly to each file's own diff — no broader repo context, and no flagging of pre-existing issues outside that file's diff.
3. Review is performed by one Foundry call per kept file, run in parallel via a thread pool, rather than one call for the whole PR ([ADR-011](../adrs/adr-011-fan-out-per-file.md)) — addressing [ADR-008](../adrs/adr-008-primary-model-quota.md)'s documented quality degradation on multi-file requests. Each call targets the Azure AI Foundry agent configured with a catalog model ([ADR-004](../adrs/adr-004-agent-hosting.md); currently `gpt-oss-120b`, not Claude, due to subscription quota constraints — see [ADR-008](../adrs/adr-008-primary-model-quota.md)). No direct Anthropic API call happens here — that's the manual fallback runbook in [ADR-005](../adrs/adr-005-claude-access-path.md), not automatic code in this capability. The agent's instructions are checked into this repo as the authoritative copy — see [diff-review-agent-instructions.md](diff-review-agent-instructions.md) — since they otherwise only live in the Foundry portal and must stay in lockstep with `src/diff_review.py`'s parsing.
4. Each finding includes: category, location (file, and line where applicable — not every finding is line-anchored, e.g. "missing tests for this change" may be file-level), a severity level, and a human-readable message. "Confidence" and "severity" are not two separate fields — the implementation has a single `severity` field (`high`/`medium`/`low`) that doubles as the confidence signal comment-posting uses to decide what goes inline vs. summary-only ([comment-posting.md](comment-posting.md) treats `severity == "high"` as "high-confidence").
5. If a single file's Foundry call fails or times out (including surviving its repair attempt per requirement 7), that file's failure never silently disappears and never produces fabricated findings for that file — it is recorded explicitly (requirement 8).
6. Merged findings across files are returned in the files' original order, not the order calls happened to complete in.
7. If a file's agent response cannot be parsed into valid findings (malformed JSON, missing required field, unrecognized category/severity, non-integer line), one repair attempt is made for that file: a second Foundry call is sent containing the original request, the first response's raw output, and the parser's error message. If the repair response also fails to parse, that file's call is treated as failed per requirement 5 — no second repair attempt is made ([ADR-009](../adrs/adr-009-malformed-response-repair.md)).
8. **Partial-failure contract** ([ADR-011](../adrs/adr-011-fan-out-per-file.md)): if some but not all files' calls fail, the step returns the successful files' findings plus an explicit list of which file(s) could not be reviewed — a labeled partial result, not the fabricated-completeness outcome requirement 5 forbids. If **all** files' calls fail, the step reports a total failure for the run, exactly as before fan-out.
9. Every run is logged: which files were reviewed, what findings (or per-file failure) came back, including whether a repair attempt was made and its outcome.
10. No auto-fix or auto-merge action is taken, regardless of findings.

## Scenarios

**Clean diff**
- Given a file's diff has no issues in the four review categories
- When diff-review runs for that file
- Then it returns an explicit "no findings" result for that file, not an error

**Diff with findings across categories**
- Given a file's diff contains, for example, a missing-null-check bug and a style issue
- When diff-review runs for that file
- Then it returns a finding for each, each tagged with category, location, a severity level, and a message — both from the same single per-file call

**All files succeed**
- Given a PR with multiple kept files, each with its own findings or none
- When diff-review runs
- Then one call is made per file, in parallel, and the merged result contains every file's findings in the files' original order

**One file fails, others succeed (partial failure)**
- Given one file's call fails outright (or its response fails to parse even after the repair attempt) while other files' calls succeed
- When diff-review runs
- Then the step returns the successful files' findings plus an explicit record that the failed file could not be reviewed — not silently dropped, not fabricated as a clean result

**All files fail**
- Given every file's call fails outright or fails to parse even after repair
- When diff-review runs
- Then the step reports a total failure for the run, rather than returning partial or fabricated findings

**Malformed response is repaired**
- Given a file's first response fails to parse (e.g. malformed JSON or an unrecognized category)
- When diff-review runs for that file
- Then it sends one repair call with the original request, the bad output, and the parse error, and returns the findings parsed from that repair response

**Malformed response survives repair**
- Given a file's first response fails to parse, and the repair response also fails to parse
- When diff-review runs for that file
- Then that file's call is treated as failed, with no second repair attempt

**Review stays scoped to each file's own diff**
- Given file A's diff is reviewed while file B elsewhere in the repo has an unrelated pre-existing issue
- When diff-review runs
- Then findings are limited to file A's own diff; the pre-existing issue in file B is not flagged

## Definition of Done
- [x] A file with no issues returns an explicit no-findings result for that file without erroring
- [x] A file with known issues in each of the four categories returns a finding for each, with category, location, severity, and message — observed in the full e2e validation run (PR #5): bug, missing_test, security, and style all returned in one run
- [x] Multiple kept files are reviewed via parallel per-file calls, and the merged result preserves the files' original order regardless of call-completion order — defended with a dedicated test using a real `ThreadPoolExecutor` and a barrier to prove calls overlap, plus an order-preservation test
- [x] One file's call failing while others succeed produces a partial result: successful files' findings plus an explicit list of unreviewed file(s) — never silently dropped
- [x] Every file's call failing produces a total failure for the run, matching pre-fan-out behavior
- [x] A known pre-existing issue outside a file's own diff is not flagged — guaranteed structurally (each call only ever receives one file's patch, no repo access) and defended in code (out-of-scope findings are dropped, with a dedicated test)
- [x] A malformed first response triggers exactly one repair call per file (original request + bad output + parse error), and valid findings from that repair response are returned
- [x] A malformed repair response causes that file's call to be treated as failed, with no third call attempted
- [x] Every run's input (files reviewed) and output (findings or per-file failure) is logged
- [x] No auto-fix or auto-merge action occurs regardless of findings
