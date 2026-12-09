"""Shared RepositoryLike fakes, reused across tests that need a fake GitHub repository
(src/repo_tools.py, src/diff_review.py's tool loop, src/skeptic.py). Not a pytest fixture module —
plain classes, imported explicitly by name, matching this repo's hand-rolled-fakes convention
(see AGENTS.md: no unittest.mock)."""

from github import GithubException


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
    """A RepositoryLike fake backed by explicit file contents and a file tree.

    Each `tree` entry is either a plain path string (defaults to type "blob") or a
    (path, type) tuple, so tests that need to distinguish blobs from directories
    (e.g. list_repo_files's blob-only filtering) can.
    """

    def __init__(self, contents=None, tree=(), missing_paths=()):
        self._contents = contents or {}
        self._tree_elements = [
            FakeGitTreeElement(*entry) if isinstance(entry, tuple) else FakeGitTreeElement(entry, "blob")
            for entry in tree
        ]
        self._missing_paths = set(missing_paths)

    def get_contents(self, path, ref):
        if path in self._missing_paths:
            raise GithubException(404, message=f"{path} not found")
        return self._contents[path]

    def get_git_tree(self, sha, recursive=False):
        return FakeGitTree(self._tree_elements)


class NeverCalledRepository:
    """A RepositoryLike fake that fails loudly if the code under test touches the repo at all —
    for tests where no repo access is expected."""

    def get_contents(self, path, ref):
        raise AssertionError("not expected to be called in these tests")

    def get_git_tree(self, sha, recursive=False):
        raise AssertionError("not expected to be called in these tests")
