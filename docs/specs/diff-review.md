# Spec: diff-review

Capability: given the kept (post-triage) files from [file-triage](file-triage.md), produce structured review findings by calling the Foundry agent **once per file, in parallel**, and merging the results. Does not cover how findings get posted on the PR (see [comment-posting](comment-posting.md)).

Context: [architecture.md](../../architecture.md) step 3, [ADR-004](../adrs/adr-004-agent-hosting.md) (agent hosting), [ADR-005](../adrs/adr-005-claude-access-path.md) (model access/fallback), [ADR-011](../adrs/adr-011-fan-out-per-file.md) (fan-out per file), [ADR-012](../adrs/adr-012-read-only-tool-use.md) (read-only tool use).

## Requirements
1. Each file's diff is reviewed against four categories: obvious bugs, security smells, missing tests/null-checks, style.
2. **Visibility vs. scope of findings** ([ADR-012](../adrs/adr-012-read-only-tool-use.md)): the agent may use read-only tools to look beyond the diff hunk it was given — fetching a file's full current content, or listing the repo's file tree — to resolve ambiguity about what it's reviewing (e.g. whether a null check is genuinely missing, or handled outside the hunk; whether a test file exists under some naming convention). This is visibility, not scope: findings are still limited to the file's own diff — a pre-existing issue the agent happens to see while reading for context, outside what changed, is still never flagged. No tool gives the agent any other file's *diff* or content beyond the one being reviewed: `get_file_content` for any other path returns a tool error the model can read, and `list_repo_files` returns paths only. Nothing instructs the agent to compare files against each other (cross-file duplication/reuse analysis is explicitly out of scope — see [ADR-012](../adrs/adr-012-read-only-tool-use.md)).
3. Review is performed by one Foundry call per kept file, run in parallel via a thread pool, rather than one call for the whole PR ([ADR-011](../adrs/adr-011-fan-out-per-file.md)) — addressing [ADR-008](../adrs/adr-008-primary-model-quota.md)'s documented quality degradation on multi-file requests. Each call targets the Azure AI Foundry agent configured with a catalog model ([ADR-004](../adrs/adr-004-agent-hosting.md); currently `gpt-oss-120b`, not Claude, due to subscription quota constraints — see [ADR-008](../adrs/adr-008-primary-model-quota.md)). No direct Anthropic API call happens here — that's the manual fallback runbook in [ADR-005](../adrs/adr-005-claude-access-path.md), not automatic code in this capability. The agent's instructions are checked into this repo as the authoritative copy — see [diff-review-agent-instructions.md](diff-review-agent-instructions.md) — since they otherwise only live in the Foundry portal and must stay in lockstep with `src/diff_review.py`'s parsing.
4. Each finding includes: category, location (file, and line where applicable — not every finding is line-anchored, e.g. "missing tests for this change" may be file-level), a severity level, and a human-readable message. `severity` (`high`/`medium`/`low`) is the proposer's own impact assessment only — it is **not** a confidence signal. Confidence is a separate concept, independently produced by a second agent against each finding — see [finding-verification.md](finding-verification.md) and [ADR-013](../adrs/adr-013-skeptic-verification.md) — and that confidence, not severity, is what [comment-posting.md](comment-posting.md) uses to decide what goes inline vs. summary-only.
5. If a single file's Foundry call fails or times out (including surviving its repair attempt per requirement 7), that file's failure never silently disappears and never produces fabricated findings for that file — it is recorded explicitly (requirement 8).
6. Merged findings across files are returned in the files' original order, not the order calls happened to complete in.
7. If a file's agent response cannot be parsed into valid findings (malformed JSON, missing required field, unrecognized category/severity, non-integer line), one repair attempt is made for that file: a second Foundry call is sent containing the original request, the first response's raw output, and the parser's error message. If the repair response also fails to parse, that file's call is treated as failed per requirement 5 — no second repair attempt is made ([ADR-009](../adrs/adr-009-malformed-response-repair.md)).
8. **Partial-failure contract** ([ADR-011](../adrs/adr-011-fan-out-per-file.md)): if some but not all files' calls fail, the step returns the successful files' findings plus an explicit list of which file(s) could not be reviewed — a labeled partial result, not the fabricated-completeness outcome requirement 5 forbids. If **all** files' calls fail, the step reports a total failure for the run, exactly as before fan-out.
9. Every run is logged: which files were reviewed, what findings (or per-file failure) came back, including whether a repair attempt was made and its outcome.
10. No auto-fix or auto-merge action is taken, regardless of findings.
11. **Tool-call loop** ([ADR-012](../adrs/adr-012-read-only-tool-use.md)): when the agent's response contains a tool call, the step executes it (`get_file_content` or `list_repo_files`, both resolved at the PR's head commit) and sends the result back in a follow-up call, repeating until the agent's response is complete. This is bounded by `MAX_TOOL_ROUNDS = 4` tool-execution rounds per file. The response that comes back after the 4th tool round is inspected: if it has no tool calls, it is the file's answer. If it is still calling tools, that file's review is treated as failed per requirement 5/8 — not forced to a final answer under a tool restriction it wasn't given upfront.
12. A tool execution error (e.g. `get_file_content` for a path that doesn't exist) is returned to the agent as a tool result it can reason about, not raised as an exception that aborts the file's review outright. Only exhausting the round cap (requirement 11) is a hard per-file failure.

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

**Tool call resolves missing context**
- Given the diff hunk alone doesn't show whether a null check is handled outside it, and the agent calls `get_file_content` to check
- When diff-review runs for that file
- Then the tool result is fed back to the agent, and the final findings reflect what the full file content showed (e.g. no finding, because the check exists outside the hunk)

**Tool call on a missing path returns an error the agent can see**
- Given the agent calls `get_file_content` for a path that doesn't exist
- When diff-review runs for that file
- Then a tool-result error is sent back to the agent (not an exception that aborts the review), and the agent can still complete the review

**Tool-call loop exceeds its round cap**
- Given the agent keeps requesting tool calls past `MAX_TOOL_ROUNDS` (4) for one file
- When diff-review runs for that file
- Then that file's review is treated as failed, following the same partial-failure contract as any other per-file failure — not forced to answer without further tool access

**Final answer on the last tool round is kept**
- Given the agent uses exactly 4 tool rounds and the follow-up response has no tool calls
- When diff-review runs for that file
- Then that response is parsed as the file's findings, not recorded as a round-cap failure

## Definition of Done
- [x] A file with no issues returns an explicit no-findings result for that file without erroring
- [x] A file with known issues in each of the four categories returns a finding for each, with category, location, severity, and message — observed in the full e2e validation run (PR #5): bug, missing_test, security, and style all returned in one run
- [x] Multiple kept files are reviewed via parallel per-file calls, and the merged result preserves the files' original order regardless of call-completion order — defended with a dedicated test using a real `ThreadPoolExecutor` and a barrier to prove calls overlap, plus an order-preservation test
- [x] One file's call failing while others succeed produces a partial result: successful files' findings plus an explicit list of unreviewed file(s) — never silently dropped
- [x] Every file's call failing produces a total failure for the run, matching pre-fan-out behavior
- [x] A known pre-existing issue outside a file's own diff is not flagged — each call receives one file's patch, `get_file_content` is limited to that file, and out-of-scope findings are dropped, with a dedicated test
- [x] A malformed first response triggers exactly one repair call per file (original request + bad output + parse error), and valid findings from that repair response are returned
- [x] A malformed repair response causes that file's call to be treated as failed, with no third call attempted
- [x] Every run's input (files reviewed) and output (findings or per-file failure) is logged
- [x] No auto-fix or auto-merge action occurs regardless of findings
- [x] A tool call (`get_file_content` or `list_repo_files`) is executed, its result fed back to the agent, and the agent's final findings reflect that result
- [x] A tool call for a missing/invalid path returns a tool-result error to the agent rather than raising, and the review still completes
- [x] Exceeding the tool-call round cap for one file produces a `FileFailure` for that file, following the existing partial-failure contract
