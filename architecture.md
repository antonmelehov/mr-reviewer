# Architecture

## What this is
An AI agent that reviews every pull request on this repo automatically and posts comments on it, and reacts when a developer replies to one of those comments. Three moving parts: GitHub (where the PR lives and both triggers fire), a GitHub Actions workflow (the glue), and two Azure AI Foundry Agent Service agents — a proposer that finds candidate issues, and a skeptic that tries to disprove each one — both backed by the same catalog model, `gpt-oss-120b`, not Claude, for subscription-quota reasons (see [ADR-008](docs/adrs/adr-008-primary-model-quota.md)).

Claude Code — the CLI used to *build* this repo — is not part of this picture. It's a personal dev tool, not the production reviewer.

## Flow
1. **Developer opens or updates a PR on GitHub.** ([ADR-001](docs/adrs/adr-001-platform.md))
2. **A GitHub Actions workflow, triggered on `pull_request`, calls the Foundry agent directly.** It authenticates to Azure via OIDC (no stored long-lived credential), fetches the diff and touched files from the GitHub API, drops files that can't produce a meaningful finding (lockfiles, generated/vendored paths, binary files — a heuristic triage step, no model call involved) ([ADR-010](docs/adrs/adr-010-file-triage.md)), and sends the rest to the agent. ([ADR-002](docs/adrs/adr-002-trigger-mechanism.md))
3. **The Foundry agent — Azure AI Foundry Agent Service, configured with a catalog model (`gpt-oss-120b`) — reviews the diff** against the MVP's review categories (obvious bugs, security smells, missing tests/null-checks, style) and returns its findings to the workflow. ([ADR-004](docs/adrs/adr-004-agent-hosting.md), [ADR-005](docs/adrs/adr-005-claude-access-path.md), [ADR-008](docs/adrs/adr-008-primary-model-quota.md))
4. **A second, independent Foundry agent tries to disprove each finding** against the full current content of the file it's about, batched one call per file. Disproved findings are dropped; confirmed ones get a genuine confidence level, replacing severity's prior double-duty as a confidence signal. The same call also re-checks any findings confirmed on an earlier push against the file's current content — not by re-matching line/text, but by asking the agent "is this still genuinely present?" — so a previously-confirmed issue survives across pushes even if its line shifts or its wording would differ if freshly proposed. ([ADR-013](docs/adrs/adr-013-skeptic-verification.md), [ADR-014](docs/adrs/adr-014-finding-memory.md))
5. **The workflow posts the surviving findings back on the PR**: one summary comment (overview + severity counts), updated in place on every push, plus inline comments on specific lines for findings the skeptic confirmed with high confidence. Both are re-located via a hidden marker so re-pushing the same PR doesn't spam duplicate comments — inline comments specifically by a persisted finding id embedded in both the comment's own marker and a hidden state block in the summary comment, not by re-deriving a line/category key each run. ([ADR-003](docs/adrs/adr-003-comment-posting.md), [ADR-014](docs/adrs/adr-014-finding-memory.md))
6. **A developer can reply to one of the bot's inline comments**, on a second, independent trigger (`pull_request_review_comment`). An explicit, literal "false positive" (checked via the reply's GitHub collaborator association) deterministically dismisses the finding and feeds it back to the skeptic on every later push as context not to re-confirm the same underlying issue — dismissal is a state-changing action, too risky to leave to a model's interpretation of ambiguous text. Any other reply is treated as a genuine question and answered by the skeptic agent, given the finding and the file's current content, rather than a keyword lookup — the bot always replies, it never stays silent because it didn't recognize specific wording. ([ADR-015](docs/adrs/adr-015-conversational-replies.md))

No secrets are stored in the repo or the workflow file. Azure auth is OIDC → an Azure AD access token via RBAC (no Key Vault needed for the current scope — see [ADR-005](docs/adrs/adr-005-claude-access-path.md)); GitHub auth for posting comments uses the Actions-provided token, for both triggers.

## Diagram

```mermaid
sequenceDiagram
    participant Dev as Developer
    participant GH as GitHub (PR)
    participant GA as GitHub Actions workflow
    participant AAD as Azure AD (OIDC)
    participant Proposer as Diff-review agent (gpt-oss-120b)
    participant Skeptic as Skeptic agent (gpt-oss-120b)

    Dev->>GH: Push / open PR
    GH->>GA: pull_request event triggers workflow
    GA->>AAD: Exchange OIDC token for Azure AD access token
    GA->>GH: Fetch diff + touched files
    GA->>GH: Read prior tracked findings from the summary comment's hidden state
    GA->>Proposer: Send diff, invoke review agent (one call per file)
    Proposer-->>GA: Findings (bugs, security, missing tests, style)
    GA->>Skeptic: Send full file + candidate findings + prior findings to re-check (one call per file)
    Skeptic-->>GA: Verdicts (confirmed/disproved + confidence) and continuity verdicts (still present/resolved)
    GA->>GH: Create/update summary comment (incl. new state) + inline comments for confirmed, high-confidence findings
```

**Reply flow:**

```mermaid
sequenceDiagram
    participant Dev as Developer
    participant GH as GitHub (PR)
    participant GA as GitHub Actions workflow
    participant Skeptic as Skeptic agent (gpt-oss-120b)

    Dev->>GH: Reply to a bot inline comment
    GH->>GA: pull_request_review_comment event triggers workflow
    GA->>GH: Fetch the parent comment via in_reply_to_id, read its finding id and the PR's persisted state
    alt "false positive", authorized
        GA->>GH: Mark the finding dismissed in state, reply with an ack, then delete its inline comment
    else "false positive", unauthorized
        GA->>GH: Reply declining, no state change
    else any other reply
        GA->>Skeptic: Send the finding, the file's current content, and the developer's reply
        Skeptic-->>GA: Composed answer
        GA->>GH: Reply with the answer
    end
```

## Out of scope for now
Auto-merge/approve, cross-file analysis, and multi-platform support. The proposer may read the file under review and list repo paths ([ADR-012](docs/adrs/adr-012-read-only-tool-use.md)). Dismissal is limited to `OWNER`, `MEMBER`, and `COLLABORATOR` ([ADR-015](docs/adrs/adr-015-conversational-replies.md)).
