import logging

from src.comment_posting import post_failure, post_success
from src.diff_review import OpenAIClientLike, review_files
from src.github_types import PullRequestLike, RepositoryLike
from src.skeptic import verify_findings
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
        post_success(pr, verified=[], failed_files=[])
        return

    result = review_files(review_client, files, repo, ref=pr.head.sha)

    if not result.findings and len(result.failed_files) == len(files):
        logger.error("diff review failed for all %d file(s)", len(files))
        failure_summary = "; ".join(f"{f.filename}: {f.error}" for f in result.failed_files)
        post_failure(pr, failure_summary)
        return

    verified = verify_findings(skeptic_client, result.findings, repo, ref=pr.head.sha)

    disproved = [vf for vf in verified if vf.confirmed is False]
    survivors = [vf for vf in verified if vf.confirmed is not False]
    if disproved:
        logger.info("skeptic disproved %d finding(s), dropping them", len(disproved))

    post_success(pr, survivors, failed_files=result.failed_files)
