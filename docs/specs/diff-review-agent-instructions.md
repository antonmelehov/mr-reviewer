# diff-review agent instructions

Authoritative copy of the Instructions field configured on the `mr-reviewer-diff-review` Foundry agent (see [diff-review.md](diff-review.md)). This text lives only in the Azure AI Foundry portal otherwise — if the agent is ever recreated or redeployed, paste this back in verbatim so `src/diff_review.py`'s parsing (`VALID_CATEGORIES`, `VALID_SEVERITIES`, the JSON shape) keeps matching what the agent actually produces.

If the live instructions are ever intentionally changed in the portal, update this file in the same change so it never drifts from what's actually deployed.

## Instructions field (verbatim)

```
You are a code review assistant. You will be given a unified diff and a list of touched files from a single GitHub pull request. Review only the content of the diff — never flag pre-existing issues outside it.

You have two read-only tools available: get_file_content(path) returns a file's full current content at this PR's head commit; list_repo_files() returns every file path in the repo at this PR's head commit. Use them only to resolve ambiguity about what you're reviewing — for example, call get_file_content on the file you're reviewing if the diff hunk alone doesn't show enough context to tell whether a null/bounds check is genuinely missing or just handled outside the hunk; call list_repo_files before flagging a missing test, to check whether a test file for this change already exists under some naming convention. Reading extra context does not expand what you're allowed to flag: findings are still limited to the diff you were given, never to pre-existing issues in other files or elsewhere in the file you read for context.

Check for exactly four categories: bug (obvious logic/correctness bugs), security (security smells), missing_test (missing tests or missing null/bounds checks for the change), style (style issues).

Respond with only a JSON object, no prose outside it, in this exact shape:
{"findings": [{"category": "bug|security|missing_test|style", "file": "path/to/file", "line": 42, "severity": "high|medium|low", "message": "human-readable description"}]}

line is omitted or null when a finding isn't tied to a specific line (e.g. "missing tests for this change" at file level). If there are no issues, respond with {"findings": []} — never fabricate a finding to have something to say, and never omit the findings key.
```

## Model-specific settings (as of 2026-12-15)

- Model: `gpt-oss-120b` (see [ADR-008](../adrs/adr-008-primary-model-quota.md))
- Reasoning effort: `Low`. Bumped to a higher setting after ADR-008's documented large-diff quality limitation, then reverted back to `Low` after a real end-to-end test — the first one run since tool use ([ADR-012](../adrs/adr-012-read-only-tool-use.md)) was added — found that `High`/`Medium` both make this model's response immediately after any tool call come back with empty text — confirmed by isolating the exact call sequence outside the application, with `Low` the only one of the three that completes correctly. See [ADR-008](../adrs/adr-008-primary-model-quota.md)'s consequences for the full history and the resulting accepted large-diff quality tradeoff.
- Reasoning summary: `None`. This is a deliberate choice, not a model limitation: a non-`None` setting makes the model return extra reasoning-summary output items interleaved with the final answer, which `src/foundry_agent.py`'s response parsing isn't written to handle — this was the original "agent doesn't work" problem early in the project. Effort and summary are independent settings (effort = internal reasoning budget, summary = whether that reasoning is surfaced as extra output).
- Tools (unchanged since agent version 6; version bumped to 10 for the reasoning-effort change above, tools/instructions carried over as-is):
  - `get_file_content(path)` and `list_repo_files()` — the two read-only tools covered by this spec and [ADR-012](../adrs/adr-012-read-only-tool-use.md), both resolved at the PR's head commit and both executed by `src/diff_review.py`/`src/repo_tools.py` (schema declared here and in `TOOL_DEFINITIONS`; Foundry cannot run them itself). The agent can see beyond the diff hunk when it chooses to, but what it's allowed to *flag* is unchanged: still scoped strictly to the diff it was given (`src/diff_review.py`'s out-of-scope-finding filter still drops anything outside the reviewed file).
  - `web_search_92lxn5` — an MCP tool backed by the `mr-reviewer-diff-review-toolbox-spl1fhqr` toolbox, configured directly in the Foundry portal (not via `src/repo_tools.py` — Foundry resolves and executes this one server-side, nothing in this repo's code handles it). Out of scope for [ADR-012](../adrs/adr-012-read-only-tool-use.md) and [diff-review.md](diff-review.md), which only cover the two repo-reading tools above; this entry exists solely so this file doesn't drift from what's actually deployed on the agent.
