from dataclasses import dataclass

from src.github_types import PullRequestLike


@dataclass
class FilePatch:
    filename: str
    patch: str | None


@dataclass
class TriggerResult:
    files: list[FilePatch]

    @property
    def touched_files(self) -> list[str]:
        return [file.filename for file in self.files]


def fetch_pr_diff(pr: PullRequestLike) -> TriggerResult:
    files = [FilePatch(filename=file.filename, patch=file.patch) for file in pr.get_files()]
    return TriggerResult(files=files)
