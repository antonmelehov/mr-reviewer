import logging

from src.comment_posting import (
    BOT_LOGIN,
    get_prior_state,
    last_inline_marker,
    reconcile_inline_comments,
    update_tracked_state,
)
from src.foundry_agent import OpenAIClientLike
from src.github_types import PullRequestLike, RepositoryLike, ReviewCommentLike
from src.pr_memory import TrackedFinding
from src.skeptic import answer_question

logger = logging.getLogger(__name__)

AUTHORIZED_DISMISS_ASSOCIATIONS = {"OWNER", "MEMBER", "COLLABORATOR"}
_DISMISS_PHRASE = "false positive"


def handle_reply(
    pr: PullRequestLike, comment_event: dict, skeptic_client: OpenAIClientLike, repo: RepositoryLike
) -> None:
    """Reacts to a `pull_request_review_comment` webhook event that may be a developer replying
    to one of the bot's own inline findings (ADR-015). `comment_event` is the raw webhook JSON
    for the triggering comment, read the same way src/main.py reads the rest of the event
    payload - not a re-fetched PyGithub object.

    An explicit "false positive" is the only thing that changes what the bot reports, so it's
    the only thing matched deterministically. Anything else is treated as a genuine question and
    answered by the skeptic agent, given the finding and the file's current content - the bot
    always replies to a reply, it never stays silent because it didn't recognize a keyword."""
    if comment_event.get("user", {}).get("login") == BOT_LOGIN:
        return

    in_reply_to_id = comment_event.get("in_reply_to_id")
    if in_reply_to_id is None:
        return

    parent = pr.get_review_comment(in_reply_to_id)
    if parent.user.login != BOT_LOGIN:
        return

    match = last_inline_marker(parent.body)
    if match is None:
        return
    finding_id = match.group(2)

    tracked = get_prior_state(pr)
    finding = next((t for t in tracked if t.id == finding_id), None)
    if finding is None:
        _reply(pr, parent, "I can no longer find this finding's details.")
        return

    body = comment_event.get("body") or ""
    if _is_dismiss_reply(body):
        _handle_dismiss(pr, comment_event, parent, tracked, finding)
    else:
        _handle_question(pr, skeptic_client, repo, parent, finding, body)


def _is_dismiss_reply(body: str) -> bool:
    """The whole reply, not a substring. "not a false positive" is a question."""
    return body.strip().lower().rstrip(".!") == _DISMISS_PHRASE


def _reply(pr: PullRequestLike, parent: ReviewCommentLike, text: str) -> None:
    pr.create_review_comment(text, pr.head.sha, parent.path, line=parent.line, in_reply_to=parent.id)


def _handle_question(
    pr: PullRequestLike,
    skeptic_client: OpenAIClientLike,
    repo: RepositoryLike,
    parent: ReviewCommentLike,
    finding: TrackedFinding,
    question: str,
) -> None:
    reply = answer_question(skeptic_client, finding, question, repo, ref=pr.head.sha)
    if reply is None:
        reply = finding.reasoning or "I don't have a recorded explanation for this finding right now."
    _reply(pr, parent, reply)


def _handle_dismiss(
    pr: PullRequestLike, comment_event: dict, parent: ReviewCommentLike, tracked: list[TrackedFinding], finding: TrackedFinding
) -> None:
    if comment_event.get("author_association") not in AUTHORIZED_DISMISS_ASSOCIATIONS:
        _reply(pr, parent, "Only repository collaborators can dismiss a finding as a false positive.")
        return

    finding.dismissed = True
    if not update_tracked_state(pr, tracked):
        _reply(pr, parent, "I couldn't save this dismissal, so I'm leaving the comment in place.")
        return

    # Reply while `parent` still exists. reconcile_inline_comments deletes it, and GitHub
    # rejects in_reply_to pointing at an already-deleted comment (422).
    _reply(pr, parent, "Got it — marked as a false positive. I won't report this again.")
    reconcile_inline_comments(pr, tracked)
    logger.info("dismissed finding %s as a false positive", finding.id)
