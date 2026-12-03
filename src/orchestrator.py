import logging

from src.comment_posting import post_failure, post_success
from src.diff_review import OpenAIClientLike, review_files
from src.github_types import PullRequestLike, RepositoryLike
from src.trigger import FilePatch

logger = logging.getLogger(__name__)


def run_review(
    pr: PullRequestLike, openai_client: OpenAIClientLike, files: list[FilePatch], repo: RepositoryLike
) -> None:
    if not files:
        post_success(pr, findings=[], failed_files=[])
        return

    result = review_files(openai_client, files, repo, ref=pr.head.sha)

    if not result.findings and len(result.failed_files) == len(files):
        logger.error("diff review failed for all %d file(s)", len(files))
        failure_summary = "; ".join(f"{f.filename}: {f.error}" for f in result.failed_files)
        post_failure(pr, failure_summary)
        return

    post_success(pr, result.findings, failed_files=result.failed_files)
