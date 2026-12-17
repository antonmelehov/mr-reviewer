import json
import logging
import os

from azure.ai.projects import AIProjectClient
from azure.identity import DefaultAzureCredential
from github import Github

from src.file_triage import triage_files
from src.foundry_agent import FOUNDRY_CLIENT_TIMEOUT_SECONDS
from src.orchestrator import run_review
from src.trigger import fetch_pr_diff

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
logger = logging.getLogger(__name__)


def main() -> None:
    github_token = os.environ["GITHUB_TOKEN"]
    repo_full_name = os.environ["GITHUB_REPOSITORY"]
    foundry_endpoint = os.environ["FOUNDRY_PROJECT_ENDPOINT"]
    foundry_agent_name = os.environ["FOUNDRY_AGENT_NAME"]
    foundry_skeptic_agent_name = os.environ["FOUNDRY_SKEPTIC_AGENT_NAME"]

    with open(os.environ["GITHUB_EVENT_PATH"], encoding="utf-8") as event_file:
        event = json.load(event_file)
    pr_number = event["pull_request"]["number"]

    github = Github(github_token)
    repo = github.get_repo(repo_full_name)
    pr = repo.get_pull(pr_number)

    trigger_result = fetch_pr_diff(pr)
    logger.info(
        "PR #%d (%s): fetched %d touched file(s)",
        pr.number,
        pr.head.sha,
        len(trigger_result.touched_files),
    )

    triage_result = triage_files(trigger_result.files)
    logger.info(
        "PR #%d (%s): triage kept %d/%d touched file(s)",
        pr.number,
        pr.head.sha,
        len(triage_result.files),
        len(trigger_result.touched_files),
    )

    credential = DefaultAzureCredential()
    project_client = AIProjectClient(endpoint=foundry_endpoint, credential=credential, allow_preview=True)
    review_client = project_client.get_openai_client(
        agent_name=foundry_agent_name, timeout=FOUNDRY_CLIENT_TIMEOUT_SECONDS
    )
    skeptic_client = project_client.get_openai_client(
        agent_name=foundry_skeptic_agent_name, timeout=FOUNDRY_CLIENT_TIMEOUT_SECONDS
    )

    run_review(pr, review_client, skeptic_client, triage_result.files, repo)


if __name__ == "__main__":
    main()
