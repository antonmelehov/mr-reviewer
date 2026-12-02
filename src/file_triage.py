import logging
import re
from dataclasses import dataclass

from src.trigger import FilePatch

logger = logging.getLogger(__name__)

_LOCKFILE_NAMES = {
    "package-lock.json",
    "yarn.lock",
    "pnpm-lock.yaml",
    "poetry.lock",
    "pipfile.lock",
    "composer.lock",
    "gemfile.lock",
    "cargo.lock",
    "go.sum",
}

_GENERATED_PATH_RE = re.compile(r"(^|/)(dist|build|node_modules|vendor|\.venv|__pycache__)/")


@dataclass
class TriageResult:
    touched_files: list[str]
    diff_text: str


def _skip_reason(file: FilePatch) -> str | None:
    if not file.patch:
        return "no patch content (binary file)"
    if file.filename.rsplit("/", 1)[-1].lower() in _LOCKFILE_NAMES:
        return "known lockfile"
    if _GENERATED_PATH_RE.search(file.filename):
        return "generated/vendored path"
    return None


def triage_files(files: list[FilePatch]) -> TriageResult:
    kept: list[FilePatch] = []

    for file in files:
        reason = _skip_reason(file)
        if reason is None:
            kept.append(file)
        else:
            logger.info("triage: skipping %s (%s)", file.filename, reason)

    diff_text = "\n".join(
        f"--- a/{file.filename}\n+++ b/{file.filename}\n{file.patch}" for file in kept if file.patch
    )

    logger.info("triage complete: %d kept, %d skipped", len(kept), len(files) - len(kept))
    return TriageResult(touched_files=[file.filename for file in kept], diff_text=diff_text)
