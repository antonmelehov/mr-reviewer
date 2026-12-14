import logging
import re
from collections import Counter

from github import GithubException

from src import pr_memory
from src.diff_review import FileFailure, Finding
from src.github_types import IssueCommentLike, PullRequestLike, ReviewCommentLike
from src.pr_memory import TrackedFinding

logger = logging.getLogger(__name__)

SUMMARY_MARKER = "<!-- mr-reviewer:summary -->"
INLINE_MARKER_RE = re.compile(r"<!-- mr-reviewer:inline:(\w+):(\w+) -->")
HIGH_CONFIDENCE = "high"
BOT_LOGIN = "github-actions[bot]"


def _is_own_comment(comment: IssueCommentLike | ReviewCommentLike) -> bool:
    return comment.user.login == BOT_LOGIN


def _find_summary_comment(pr: PullRequestLike) -> IssueCommentLike | None:
    for comment in pr.get_issue_comments():
        if _is_own_comment(comment) and SUMMARY_MARKER in comment.body:
            return comment
    return None


def get_prior_state(pr: PullRequestLike) -> list[TrackedFinding]:
    comment = _find_summary_comment(pr)
    if comment is None:
        return []
    return pr_memory.decode_state(comment.body)


def post_success(
    pr: PullRequestLike,
    tracked: list[TrackedFinding],
    unverified: list[Finding],
    failed_files: list[FileFailure] | None = None,
) -> None:
    _upsert_summary_comment(pr, _build_success_summary(tracked, unverified, failed_files or []))
    reconcile_inline_comments(pr, tracked)
    logger.info("comment-posting complete")


def update_tracked_state(pr: PullRequestLike, tracked: list[TrackedFinding]) -> None:
    """Patches just the hidden state block in the summary comment in place, leaving the rest of
    its rendered body (counts, prose) untouched. Used by conversational-reply (ADR-015) after a
    dismissal, where recomputing the full summary would need `unverified` data that isn't
    persisted and would be a lossy guess; the next regular review run re-renders it properly."""
    comment = _find_summary_comment(pr)
    if comment is None:
        return
    new_body = pr_memory.STATE_RE.sub(pr_memory.encode_state(tracked), comment.body, count=1)
    if new_body != comment.body:
        comment.edit(new_body)
        logger.info("patched tracked-findings state block")


def post_failure(pr: PullRequestLike, error_message: str) -> None:
    existing = _find_summary_comment(pr)
    preserved_state = ""
    if existing is not None:
        match = pr_memory.STATE_RE.search(existing.body)
        if match:
            preserved_state = f"\n{match.group(0)}"

    body = f"### mr-reviewer\n\nReview could not complete: {error_message}\n\n{SUMMARY_MARKER}{preserved_state}"
    _upsert_summary_comment(pr, body)
    logger.info("comment-posting complete (failure reported)")


def _build_success_summary(
    tracked: list[TrackedFinding], unverified: list[Finding], failed_files: list[FileFailure]
) -> str:
    lines = ["### mr-reviewer", ""]

    total = len(tracked) + len(unverified)
    if not total:
        lines.append("No issues found.")
    else:
        by_category = Counter(finding.category for finding in tracked) + Counter(
            finding.category for finding in unverified
        )
        by_severity = Counter(finding.severity for finding in tracked) + Counter(
            finding.severity for finding in unverified
        )

        lines += [f"Found {total} issue(s).", "", "By category:"]
        lines += [f"- {category}: {count}" for category, count in sorted(by_category.items())]
        lines += ["", "By severity:"]
        lines += [f"- {severity}: {count}" for severity, count in sorted(by_severity.items())]

    if failed_files:
        lines += ["", f"Could not review {len(failed_files)} file(s):"]
        lines += [f"- {failure.filename}: {failure.error}" for failure in failed_files]

    lines += ["", SUMMARY_MARKER, pr_memory.encode_state(tracked)]
    return "\n".join(lines)


def _upsert_summary_comment(pr: PullRequestLike, body: str) -> None:
    comment = _find_summary_comment(pr)
    if comment is not None:
        comment.edit(body)
        logger.info("updated existing summary comment")
        return
    pr.create_issue_comment(body)
    logger.info("created new summary comment")


def reconcile_inline_comments(pr: PullRequestLike, tracked: list[TrackedFinding]) -> None:
    desired = {
        t.id: t for t in tracked if t.confidence == HIGH_CONFIDENCE and t.line is not None and not t.dismissed
    }

    existing_by_id: dict[str, ReviewCommentLike] = {}
    for comment in pr.get_review_comments():
        if not _is_own_comment(comment):
            continue
        match = INLINE_MARKER_RE.search(comment.body)
        if match:
            existing_by_id[match.group(2)] = comment

    for finding_id, finding in desired.items():
        body = f"{finding.message}\n\n<!-- mr-reviewer:inline:{finding.category}:{finding_id} -->"
        existing = existing_by_id.get(finding_id)

        if existing is None:
            _create_inline_comment(pr, finding, body)
        elif existing.line == finding.line:
            if existing.body != body:
                existing.edit(body)
                logger.info("updated inline comment body for %s:%s (%s)", finding.file, finding.line, finding.category)
        else:
            existing.delete()
            logger.info("deleted inline comment for finding %s (line moved from %s to %s)", finding_id, existing.line, finding.line)
            _create_inline_comment(pr, finding, body)

    for finding_id, comment in existing_by_id.items():
        if finding_id not in desired:
            comment.delete()
            logger.info("deleted stale inline comment for finding %s", finding_id)


def _create_inline_comment(pr: PullRequestLike, finding: TrackedFinding, body: str) -> None:
    try:
        pr.create_review_comment(body, pr.head.sha, finding.file, line=finding.line)
    except GithubException as exc:
        logger.error(
            "failed to create inline comment for %s:%s (%s): %s", finding.file, finding.line, finding.category, exc
        )
        return
    logger.info("created inline comment for %s:%s (%s)", finding.file, finding.line, finding.category)
