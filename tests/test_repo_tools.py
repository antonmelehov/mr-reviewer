import pytest
from github import GithubException

from src.repo_tools import (
    TOOL_DEFINITIONS,
    RepoToolError,
    execute_tool,
    get_file_content,
    list_repo_files,
)


class FakeContentFile:
    def __init__(self, decoded_content: bytes):
        self.decoded_content = decoded_content


class FakeGitTreeElement:
    def __init__(self, path: str, type: str):
        self.path = path
        self.type = type


class FakeGitTree:
    def __init__(self, elements):
        self.tree = elements


class FakeRepository:
    def __init__(self, contents=None, tree=None, missing_paths=()):
        self._contents = contents or {}
        self._tree = tree
        self._missing_paths = set(missing_paths)

    def get_contents(self, path, ref):
        if path in self._missing_paths:
            raise GithubException(404, message=f"{path} not found")
        return self._contents[path]

    def get_git_tree(self, sha, recursive=False):
        return self._tree


def test_get_file_content_returns_decoded_text():
    repo = FakeRepository(contents={"a.py": FakeContentFile(b"print('hi')")})

    content = get_file_content(repo, "a.py", ref="sha123")

    assert content == "print('hi')"


def test_get_file_content_raises_repo_tool_error_for_missing_path():
    repo = FakeRepository(missing_paths={"missing.py"})

    with pytest.raises(RepoToolError, match="missing.py"):
        get_file_content(repo, "missing.py", ref="sha123")


def test_get_file_content_raises_for_a_directory_path():
    repo = FakeRepository(contents={"src": [FakeContentFile(b"a"), FakeContentFile(b"b")]})

    with pytest.raises(RepoToolError, match="directory"):
        get_file_content(repo, "src", ref="sha123")


def test_list_repo_files_returns_only_blob_paths():
    tree = FakeGitTree(
        [
            FakeGitTreeElement("src", "tree"),
            FakeGitTreeElement("src/app.py", "blob"),
            FakeGitTreeElement("tests/test_app.py", "blob"),
        ]
    )
    repo = FakeRepository(tree=tree)

    paths = list_repo_files(repo, ref="sha123")

    assert paths == ["src/app.py", "tests/test_app.py"]


def test_every_tool_definition_has_a_working_handler():
    """Every name advertised in TOOL_DEFINITIONS (what the Foundry agent is told exists) must be
    executable via execute_tool, so the two can never silently drift apart."""
    repo = FakeRepository(contents={"a.py": FakeContentFile(b"content")}, tree=FakeGitTree([]))

    for definition in TOOL_DEFINITIONS:
        execute_tool(definition["name"], repo, ref="sha123", arguments={"path": "a.py"})


def test_execute_tool_raises_for_an_unknown_tool_name():
    repo = FakeRepository()

    with pytest.raises(RepoToolError, match="unknown tool"):
        execute_tool("delete_repo", repo, ref="sha123", arguments={})
