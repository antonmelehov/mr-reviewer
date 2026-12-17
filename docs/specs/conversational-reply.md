# Spec: conversational-reply

Capability: react to a developer replying to one of the bot's own inline comments, closing the one-directional feedback loop every other capability has. Does not decide severity/confidence for any finding (that's [finding-verification](finding-verification.md)'s job) or how the regular review posts comments (that's [comment-posting](comment-posting.md)'s job) — this capability only reacts to a reply, and for a dismissal, mutates the persisted state those capabilities already read and write.

Context: [architecture.md](../../architecture.md), [ADR-015](../adrs/adr-015-conversational-replies.md) (trigger choice, reply-threading over `@mention` parsing, the deterministic-dismiss-vs-LLM-answered-question split and why), [ADR-014](../adrs/adr-014-finding-memory.md) (the persisted state and inline marker this capability reads).

## Requirements
1. The capability only acts on a `pull_request_review_comment` `created` event whose comment is a reply (has `in_reply_to_id`) to another comment. A top-level (non-reply) review comment is never acted on.
2. The capability only acts when the parent comment being replied to was posted by the bot itself (`BOT_LOGIN`) and carries the inline finding marker (`<!-- mr-reviewer:inline:{category}:{id} -->`, [ADR-014](../adrs/adr-014-finding-memory.md)). A reply to any other comment (a human's, or the bot's own reply) is never acted on.
3. The capability never acts on a comment authored by the bot itself, as the *replier* — this prevents the bot's own reply from being mistaken for a new trigger and looping.
4. If the finding id resolved from the parent comment's marker is no longer present in the current persisted state (race with a concurrent run, or state was otherwise edited away), the bot replies that it can no longer find that finding's details, and makes no mutation and no agent call — it never crashes and never half-applies a change.
5. **Dismiss path:** the whole reply, after trimming whitespace and case-folding, must be `false positive`, with an optional trailing `.` or `!`. A body that merely contains those words is a question, not a dismissal. The match is deterministic, never inferred by a model — dismissal is a state-changing action and too risky to leave to a model's interpretation of ambiguous text. It's gated on the replier's `author_association` being one of `OWNER`, `MEMBER`, `COLLABORATOR`; an unauthorized reply gets an explicit decline, never a silent ignore. An authorized dismissal sets `dismissed: true` on the matching `TrackedFinding`, persists that into the summary comment's state block, removes that finding's inline comment, and posts a threaded acknowledgment.
6. **Question path:** any reply that isn't the dismiss trigger is treated as a genuine question about the finding and answered by a Foundry agent call (the skeptic, given the finding and the file's current content), not a keyword lookup or a canned string. The capability always replies once a reply is confirmed to be about one of its own findings — it never stays silent because it didn't recognize specific wording.
7. If the question-answering call fails outright (repo or agent error, even after one repair attempt), the bot still replies — falling back to the finding's own stored reasoning, or a short generic line if none is stored — never silence, never a crash.
8. A dismissed finding is never again eligible for an inline comment on this PR, under any confidence level, for as long as it remains dismissed.
9. A dismissed finding is fed to the skeptic's per-file call on every subsequent run on this PR as context, so a new candidate finding that is the same underlying issue is not re-confirmed ([finding-memory.md](finding-memory.md) requirement 10). This is a semantic check by the model, not a text/hash match.

## Scenarios

**Developer asks a genuine question about a finding**
- Given a developer replies to one of the bot's inline comments with a question that isn't a dismissal
- When the capability runs
- Then it calls the skeptic agent with the finding's context, the file's current content, and the developer's own words, and posts the composed answer as a threaded reply

**Question-answering call fails**
- Given the skeptic call for the question path errors outright, even after one repair attempt
- When the capability runs
- Then the bot still posts a threaded reply, falling back to the finding's stored reasoning (or a short generic line if none is stored)

**Collaborator dismisses a finding**
- Given a developer with `COLLABORATOR` association replies "false positive" to one of the bot's inline comments
- When the capability runs
- Then the matching finding is marked dismissed in the persisted state, its inline comment is removed, and an acknowledgment reply is posted, with no agent call made

**Unauthorized dismissal attempt**
- Given a developer with `NONE` or `FIRST_TIME_CONTRIBUTOR` association replies "false positive"
- When the capability runs
- Then no state is mutated, no inline comment is removed, and a reply explains only collaborators can dismiss findings

**Reply to a non-finding comment**
- Given a developer replies to a comment that isn't one of the bot's own marked inline comments
- When the capability runs
- Then nothing happens — no reply, no mutation, no agent call

**Bot's own reply never re-triggers**
- Given the bot has just posted a threaded reply (from either path)
- When that reply itself is evaluated as a potential trigger
- Then it is ignored because its author is the bot

**Stale finding id**
- Given the parent comment's marker names an id no longer present in the current persisted state
- When the capability runs
- Then the bot replies that it can no longer find that finding, makes no mutation, and makes no agent call

**Dismissed finding stays out of future runs**
- Given a finding was dismissed on an earlier reply
- When a later push re-runs the full review and the proposer raises a semantically identical candidate for that file
- Then the skeptic is given the dismissed finding as context and is expected not to re-confirm the matching candidate, and the dismissed finding itself is never re-evaluated for continuity or re-posted inline

## Definition of Done
- [x] A reply to a bot inline comment resolves to the correct finding via `in_reply_to_id` and the marker, not text/quote parsing
- [x] A non-dismissal reply gets an agent-composed answer grounded in the finding and the file's current content, never a canned string
- [x] A failed question-answering call still replies, falling back to stored reasoning rather than failing silently
- [x] "false positive" from an authorized association dismisses the finding deterministically: state updated, inline comment removed, ack posted, no agent call made
- [x] "false positive" from an unauthorized association is declined explicitly, with no mutation
- [x] Replies to non-bot or unmarked comments are no-ops
- [x] The bot's own replies are never treated as a new trigger
- [x] A stale/missing finding id is handled gracefully with an explicit reply and no agent call, never a crash
- [x] A dismissed finding is excluded from inline posting and from continuity-checking, and is passed to the skeptic as suppression context on later runs
