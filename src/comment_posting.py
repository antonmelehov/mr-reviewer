import logging
import re
from collections import Counter
from dataclasses import replace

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


def load_prior_state(pr: PullRequestLike) -> tuple[list[TrackedFinding], bool]:
    comment = _find_summary_comment(pr)
    if comment is None:
        return [], True
    return pr_memory.read_state(comment.body)


def get_prior_state(pr: PullRequestLike) -> list[TrackedFinding]:
    findings, _readable = load_prior_state(pr)
    return findings


def post_success(
    pr: PullRequestLike,
    tracked: list[TrackedFinding],
    unverified: list[Finding],
    failed_files: list[FileFailure] | None = None,
) -> None:
    merged = _preserve_fresh_dismissals(pr, tracked)
    if merged is None:
        logger.error("prior state became unreadable before posting; leaving comments in place")
        return
    _upsert_summary_comment(pr, _build_success_summary(merged, unverified, failed_files or []))
    reconcile_inline_comments(pr, merged)
    logger.info("comment-posting complete")


def update_tracked_state(pr: PullRequestLike, tracked: list[TrackedFinding]) -> bool:
    """Patches the hidden state block, leaving the rendered summary text alone.

    Re-reads the block first and applies this call's dismissals onto that fresh list, so a
    review that finished while this reply was in flight is not replaced by a stale copy.
    Returns whether the block actually changed.
    """
    comment = _find_summary_comment(pr)
    if comment is None:
        return False
    fresh, readable = pr_memory.read_state(comment.body)
    if not readable:
        return False
    dismissed_ids = {finding.id for finding in tracked if finding.dismissed}
    if not any(finding.id in dismissed_ids for finding in fresh):
        return False
    updated = [replace(finding, dismissed=True) if finding.id in dismissed_ids else finding for finding in fresh]
    new_body = pr_memory.replace_state_block(comment.body, pr_memory.encode_state(updated))
    if new_body == comment.body:
        return False
    comment.edit(new_body)
    logger.info("patched tracked-findings state block")
    return True


def _preserve_fresh_dismissals(
    pr: PullRequestLike, tracked: list[TrackedFinding]
) -> list[TrackedFinding] | None:
    """A dismissal written while this review was in Foundry must survive the summary rewrite."""
    fresh, readable = load_prior_state(pr)
    if not readable:
        return None
    dismissed_by_id = {finding.id: finding for finding in fresh if finding.dismissed}
    merged: list[TrackedFinding] = []
    seen: set[str] = set()
    for finding in tracked:
        merged.append(dismissed_by_id.get(finding.id, finding))
        seen.add(finding.id)
    for finding in dismissed_by_id.values():
        if finding.id not in seen:
            merged.append(finding)
    return merged


def post_failure(pr: PullRequestLike, error_message: str) -> None:
    existing = _find_summary_comment(pr)
    preserved_state = ""
    if existing is not None:
        match = pr_memory.STATE_RE.search(existing.body, pr_memory._state_search_start(existing.body))
        if match:
            preserved_state = f"\n{match.group(0)}"

    safe_error = pr_memory.strip_control_markers(error_message)
    body = f"### mr-reviewer\n\nReview could not complete: {safe_error}\n\n{SUMMARY_MARKER}{preserved_state}"
    _upsert_summary_comment(pr, body)
    logger.info("comment-posting complete (failure reported)")


def _build_success_summary(
    tracked: list[TrackedFinding], unverified: list[Finding], failed_files: list[FileFailure]
) -> str:
    lines = ["### mr-reviewer", ""]

    open_findings = [finding for finding in tracked if not finding.dismissed]
    total = len(open_findings) + len(unverified)
    if not total:
        lines.append("No issues found.")
    else:
        by_category = Counter(finding.category for finding in open_findings) + Counter(
            finding.category for finding in unverified
        )
        by_severity = Counter(finding.severity for finding in open_findings) + Counter(
            finding.severity for finding in unverified
        )

        lines += [f"Found {total} issue(s).", "", "By category:"]
        lines += [f"- {category}: {count}" for category, count in sorted(by_category.items())]
        lines += ["", "By severity:"]
        lines += [f"- {severity}: {count}" for severity, count in sorted(by_severity.items())]

        # Inline comments need a line. Everything else is one file's message, written here.
        not_inlined = [finding for finding in open_findings if not _is_inline_eligible(finding)]
        if not_inlined or unverified:
            lines += ["", "Not posted inline:"]
            lines += [
                f"- {finding.file} ({finding.category}, {finding.severity}): "
                f"{pr_memory.strip_control_markers(finding.message)}"
                for finding in not_inlined
            ]
            lines += [
                f"- {finding.file} ({finding.category}, {finding.severity}, unverified): "
                f"{pr_memory.strip_control_markers(finding.message)}"
                for finding in unverified
            ]

    if failed_files:
        lines += ["", f"Could not review {len(failed_files)} file(s):"]
        lines += [
            f"- {failure.filename}: {pr_memory.strip_control_markers(failure.error)}" for failure in failed_files
        ]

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


def _is_inline_eligible(finding: TrackedFinding) -> bool:
    return finding.confidence == HIGH_CONFIDENCE and finding.line is not None and not finding.dismissed


def last_inline_marker(body: str) -> re.Match[str] | None:
    matches = list(INLINE_MARKER_RE.finditer(body))
    return matches[-1] if matches else None


def reconcile_inline_comments(pr: PullRequestLike, tracked: list[TrackedFinding]) -> None:
    desired = {t.id: t for t in tracked if _is_inline_eligible(t)}

    existing_by_id: dict[str, ReviewCommentLike] = {}
    for comment in pr.get_review_comments():
        if not _is_own_comment(comment):
            continue
        match = last_inline_marker(comment.body)
        if match:
            existing_by_id[match.group(2)] = comment

    for finding_id, finding in desired.items():
        message = pr_memory.strip_control_markers(finding.message)
        body = f"{message}\n\n<!-- mr-reviewer:inline:{finding.category}:{finding_id} -->"
        existing = existing_by_id.get(finding_id)

        if existing is None:
            _create_inline_comment(pr, finding, body)
        elif existing.line == finding.line:
            if existing.body != body:
                existing.edit(body)
                logger.info("updated inline comment body for %s:%s (%s)", finding.file, finding.line, finding.category)
        else:
            # Create first. A line GitHub will not anchor must not delete the only copy.
            if _create_inline_comment(pr, finding, body):
                existing.delete()
                logger.info(
                    "deleted inline comment for finding %s (line moved from %s to %s)",
                    finding_id,
                    existing.line,
                    finding.line,
                )

    for finding_id, comment in existing_by_id.items():
        if finding_id not in desired:
            comment.delete()
            logger.info("deleted stale inline comment for finding %s", finding_id)


def _create_inline_comment(pr: PullRequestLike, finding: TrackedFinding, body: str) -> bool:
    try:
        pr.create_review_comment(body, pr.head.sha, finding.file, line=finding.line)
    except GithubException as exc:
        logger.error(
            "failed to create inline comment for %s:%s (%s): %s", finding.file, finding.line, finding.category, exc
        )
        return False
    logger.info("created inline comment for %s:%s (%s)", finding.file, finding.line, finding.category)
    return True
