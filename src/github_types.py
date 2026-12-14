from collections.abc import Iterable
from typing import Protocol


class UserLike(Protocol):
    login: str


class FileLike(Protocol):
    filename: str
    patch: str | None


class IssueCommentLike(Protocol):
    body: str
    user: UserLike

    def edit(self, body: str) -> None: ...
    def delete(self) -> None: ...


class ReviewCommentLike(Protocol):
    id: int
    path: str
    line: int | None
    body: str
    user: UserLike

    def edit(self, body: str) -> None: ...
    def delete(self) -> None: ...


class HeadLike(Protocol):
    sha: str


class PullRequestLike(Protocol):
    number: int
    head: HeadLike

    def get_files(self) -> Iterable[FileLike]: ...
    def get_issue_comments(self) -> Iterable[IssueCommentLike]: ...
    def create_issue_comment(self, body: str) -> IssueCommentLike: ...
    def get_review_comments(self) -> Iterable[ReviewCommentLike]: ...
    def create_review_comment(
        self, body: str, commit: str, path: str, line: int | None = None, in_reply_to: int | None = None
    ) -> ReviewCommentLike: ...
    def get_review_comment(self, id: int) -> ReviewCommentLike: ...


class ContentFileLike(Protocol):
    decoded_content: bytes


class GitTreeElementLike(Protocol):
    path: str
    type: str


class GitTreeLike(Protocol):
    tree: Iterable[GitTreeElementLike]


class RepositoryLike(Protocol):
    def get_contents(self, path: str, ref: str) -> ContentFileLike | list[ContentFileLike]: ...
    def get_git_tree(self, sha: str, recursive: bool = False) -> GitTreeLike: ...
