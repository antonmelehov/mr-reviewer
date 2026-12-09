import logging
import re
from collections import Counter

from github import GithubException

from src.diff_review import FileFailure, Finding
from src.github_types import IssueCommentLike, PullRequestLike, ReviewCommentLike
from src.skeptic import VerifiedFinding

logger = logging.getLogger(__name__)

SUMMARY_MARKER = "<!-- mr-reviewer:summary -->"
INLINE_MARKER_RE = re.compile(r"<!-- mr-reviewer:inline:(\w+) -->")
HIGH_CONFIDENCE = "high"
BOT_LOGIN = "github-actions[bot]"


def _is_own_comment(comment: IssueCommentLike | ReviewCommentLike) -> bool:
    return comment.user.login == BOT_LOGIN


def post_success(
    pr: PullRequestLike, verified: list[VerifiedFinding], failed_files: list[FileFailure] | None = None
) -> None:
    findings = [vf.finding for vf in verified]
    inline_eligible = [vf.finding for vf in verified if vf.confirmed and vf.confidence == HIGH_CONFIDENCE]

    _upsert_summary_comment(pr, _build_success_summary(findings, failed_files or []))
    _reconcile_inline_comments(pr, inline_eligible)
    logger.info("comment-posting complete")


def post_failure(pr: PullRequestLike, error_message: str) -> None:
    body = f"### mr-reviewer\n\nReview could not complete: {error_message}\n\n{SUMMARY_MARKER}"
    _upsert_summary_comment(pr, body)
    logger.info("comment-posting complete (failure reported)")


def _build_success_summary(findings: list[Finding], failed_files: list[FileFailure]) -> str:
    lines = ["### mr-reviewer", ""]

    if not findings:
        lines.append("No issues found.")
    else:
        by_category = Counter(finding.category for finding in findings)
        by_severity = Counter(finding.severity for finding in findings)

        lines += [f"Found {len(findings)} issue(s).", "", "By category:"]
        lines += [f"- {category}: {count}" for category, count in sorted(by_category.items())]
        lines += ["", "By severity:"]
        lines += [f"- {severity}: {count}" for severity, count in sorted(by_severity.items())]

    if failed_files:
        lines += ["", f"Could not review {len(failed_files)} file(s):"]
        lines += [f"- {failure.filename}: {failure.error}" for failure in failed_files]

    lines += ["", SUMMARY_MARKER]
    return "\n".join(lines)


def _upsert_summary_comment(pr: PullRequestLike, body: str) -> None:
    for comment in pr.get_issue_comments():
        if _is_own_comment(comment) and SUMMARY_MARKER in comment.body:
            comment.edit(body)
            logger.info("updated existing summary comment")
            return
    pr.create_issue_comment(body)
    logger.info("created new summary comment")


def _reconcile_inline_comments(pr: PullRequestLike, inline_eligible_findings: list[Finding]) -> None:
    desired_findings = [finding for finding in inline_eligible_findings if finding.line is not None]

    existing_by_key = {}
    for comment in pr.get_review_comments():
        if not _is_own_comment(comment):
            continue
        match = INLINE_MARKER_RE.search(comment.body)
        if match:
            existing_by_key[(comment.path, comment.line, match.group(1))] = comment

    desired_keys = set()
    for finding in desired_findings:
        key = (finding.file, finding.line, finding.category)
        desired_keys.add(key)
        if key not in existing_by_key:
            body = f"{finding.message}\n\n<!-- mr-reviewer:inline:{finding.category} -->"
            try:
                pr.create_review_comment(body, pr.head.sha, finding.file, line=finding.line)
            except GithubException as exc:
                logger.error(
                    "failed to create inline comment for %s:%s (%s): %s",
                    finding.file,
                    finding.line,
                    finding.category,
                    exc,
                )
                continue
            logger.info("created inline comment for %s:%s (%s)", finding.file, finding.line, finding.category)

    for key, comment in existing_by_key.items():
        if key not in desired_keys:
            comment.delete()
            logger.info("deleted stale inline comment for %s", key)
