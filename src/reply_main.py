import json
import logging
import os

from azure.ai.projects import AIProjectClient
from azure.identity import DefaultAzureCredential
from github import Github

from src.conversational import handle_reply
from src.foundry_agent import FOUNDRY_CLIENT_TIMEOUT_SECONDS

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
logger = logging.getLogger(__name__)


def main() -> None:
    github_token = os.environ["GITHUB_TOKEN"]
    repo_full_name = os.environ["GITHUB_REPOSITORY"]
    foundry_endpoint = os.environ["FOUNDRY_PROJECT_ENDPOINT"]
    foundry_skeptic_agent_name = os.environ["FOUNDRY_SKEPTIC_AGENT_NAME"]

    with open(os.environ["GITHUB_EVENT_PATH"], encoding="utf-8") as event_file:
        event = json.load(event_file)
    pr_number = event["pull_request"]["number"]
    comment_event = event["comment"]

    github = Github(github_token)
    repo = github.get_repo(repo_full_name)
    pr = repo.get_pull(pr_number)

    credential = DefaultAzureCredential()
    project_client = AIProjectClient(endpoint=foundry_endpoint, credential=credential, allow_preview=True)
    skeptic_client = project_client.get_openai_client(
        agent_name=foundry_skeptic_agent_name, timeout=FOUNDRY_CLIENT_TIMEOUT_SECONDS
    )

    logger.info("PR #%d: handling reply to comment %s", pr.number, comment_event.get("in_reply_to_id"))
    handle_reply(pr, comment_event, skeptic_client, repo)


if __name__ == "__main__":
    main()
