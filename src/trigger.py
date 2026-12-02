from dataclasses import dataclass

from src.github_types import PullRequestLike


@dataclass
class FilePatch:
    filename: str
    patch: str | None


@dataclass
class TriggerResult:
    touched_files: list[str]
    diff_text: str
    files: list[FilePatch]


def fetch_pr_diff(pr: PullRequestLike) -> TriggerResult:
    files: list[FilePatch] = []
    touched_files: list[str] = []
    patches: list[str] = []

    for file in pr.get_files():
        touched_files.append(file.filename)
        files.append(FilePatch(filename=file.filename, patch=file.patch))
        if file.patch:
            patches.append(f"--- a/{file.filename}\n+++ b/{file.filename}\n{file.patch}")

    return TriggerResult(touched_files=touched_files, diff_text="\n".join(patches), files=files)
