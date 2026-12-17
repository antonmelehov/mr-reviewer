import logging

from src.comment_posting import load_prior_state, post_failure, post_success
from src.diff_review import OpenAIClientLike, review_files
from src.github_types import PullRequestLike, RepositoryLike
from src.pr_memory import merge_findings
from src.skeptic import review_and_remember
from src.trigger import FilePatch

logger = logging.getLogger(__name__)


def run_review(
    pr: PullRequestLike,
    review_client: OpenAIClientLike,
    skeptic_client: OpenAIClientLike,
    files: list[FilePatch],
    repo: RepositoryLike,
) -> None:
    prior_state, state_readable = load_prior_state(pr)
    if not state_readable:
        logger.error("prior state could not be decoded; leaving the existing summary and inline comments in place")
        return

    if not files:
        # Dismissals outlive the file. A lockfile-only push still has to keep them,
        # or the next time that path returns the skeptic has no suppression context.
        dismissed = [tracked for tracked in prior_state if tracked.dismissed]
        post_success(pr, tracked=dismissed, unverified=[], failed_files=[])
        return

    result = review_files(review_client, files, repo, ref=pr.head.sha)

    if not result.findings and len(result.failed_files) == len(files):
        logger.error("diff review failed for all %d file(s)", len(files))
        failure_summary = "; ".join(f"{f.filename}: {f.error}" for f in result.failed_files)
        post_failure(pr, failure_summary)
        return

    touched_filenames = {file.filename for file in files}
    dismissed_findings = [tracked for tracked in prior_state if tracked.dismissed]
    active_prior = [tracked for tracked in prior_state if not tracked.dismissed]
    prior_in_diff = [tracked for tracked in active_prior if tracked.file in touched_filenames]
    dropped = len(active_prior) - len(prior_in_diff)
    if dropped:
        logger.info("dropping %d tracked finding(s) for file(s) no longer in this diff", dropped)

    dismissed_for_skeptic = [tracked for tracked in dismissed_findings if tracked.file in touched_filenames]

    verification = review_and_remember(
        skeptic_client,
        result.findings,
        prior_in_diff,
        repo,
        ref=pr.head.sha,
        dismissed_findings=dismissed_for_skeptic,
    )

    unverified = [verdict.finding for verdict in verification.new_verdicts if verdict.confirmed is None]
    tracked = merge_findings(verification.new_verdicts, verification.continuity_verdicts, dismissed_findings)

    post_success(pr, tracked, unverified, failed_files=result.failed_files)
