from collections.abc import Callable
from typing import TypedDict

from github import GithubException

from src.github_types import RepositoryLike


class ToolDefinition(TypedDict):
    name: str
    description: str
    parameters: dict


TOOL_DEFINITIONS: list[ToolDefinition] = [
    {
        "name": "get_file_content",
        "description": "Fetch the full current content of a file at this PR's head commit.",
        "parameters": {
            "type": "object",
            "properties": {"path": {"type": "string", "description": "Repo-relative file path."}},
            "required": ["path"],
        },
    },
    {
        "name": "list_repo_files",
        "description": "List every file path in the repo at this PR's head commit.",
        "parameters": {"type": "object", "properties": {}},
    },
]


class RepoToolError(Exception):
    pass


def get_file_content(repo: RepositoryLike, path: str, ref: str) -> str:
    try:
        content_file = repo.get_contents(path, ref=ref)
    except GithubException as exc:
        raise RepoToolError(f"could not fetch {path!r} at {ref}: {exc}") from exc

    if isinstance(content_file, list):
        raise RepoToolError(f"{path!r} is a directory, not a file")

    try:
        return content_file.decoded_content.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise RepoToolError(f"{path!r} is not a UTF-8 text file: {exc}") from exc


def list_repo_files(repo: RepositoryLike, ref: str) -> list[str]:
    try:
        tree = repo.get_git_tree(ref, recursive=True)
    except GithubException as exc:
        raise RepoToolError(f"could not list files at {ref}: {exc}") from exc

    return [element.path for element in tree.tree if element.type == "blob"]


ToolHandler = Callable[[RepositoryLike, str, dict], str]

_TOOL_HANDLERS: dict[str, ToolHandler] = {
    "get_file_content": lambda repo, ref, arguments: get_file_content(repo, arguments["path"], ref),
    "list_repo_files": lambda repo, ref, arguments: "\n".join(list_repo_files(repo, ref)),
}


def execute_tool(name: str, repo: RepositoryLike, ref: str, arguments: dict) -> str:
    handler = _TOOL_HANDLERS.get(name)
    if handler is None:
        raise RepoToolError(f"unknown tool {name!r}")
    return handler(repo, ref, arguments)
