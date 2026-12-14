import logging

from src.comment_posting import get_prior_state, post_failure, post_success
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
    if not files:
        post_success(pr, tracked=[], unverified=[], failed_files=[])
        return

    result = review_files(review_client, files, repo, ref=pr.head.sha)

    if not result.findings and len(result.failed_files) == len(files):
        logger.error("diff review failed for all %d file(s)", len(files))
        failure_summary = "; ".join(f"{f.filename}: {f.error}" for f in result.failed_files)
        post_failure(pr, failure_summary)
        return

    touched_filenames = {file.filename for file in files}
    prior_state = get_prior_state(pr)
    prior_in_diff = [tracked for tracked in prior_state if tracked.file in touched_filenames]
    dropped = len(prior_state) - len(prior_in_diff)
    if dropped:
        logger.info("dropping %d tracked finding(s) for file(s) no longer in this diff", dropped)

    dismissed_findings = [tracked for tracked in prior_in_diff if tracked.dismissed]
    prior_findings = [tracked for tracked in prior_in_diff if not tracked.dismissed]

    verification = review_and_remember(
        skeptic_client, result.findings, prior_findings, repo, ref=pr.head.sha, dismissed_findings=dismissed_findings
    )

    unverified = [verdict.finding for verdict in verification.new_verdicts if verdict.confirmed is None]
    tracked = merge_findings(verification.new_verdicts, verification.continuity_verdicts, dismissed_findings)

    post_success(pr, tracked, unverified, failed_files=result.failed_files)
