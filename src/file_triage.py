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
_DOCS_EXTENSIONS = {".md", ".rst", ".adoc"}
_DOCS_PREFIX_RE = re.compile(r"(^|/)docs/")


@dataclass
class TriageResult:
    files: list[FilePatch]

    @property
    def touched_files(self) -> list[str]:
        return [file.filename for file in self.files]


def _skip_reason(file: FilePatch) -> str | None:
    if not file.patch:
        return "no patch content (binary file)"
    if file.filename.rsplit("/", 1)[-1].lower() in _LOCKFILE_NAMES:
        return "known lockfile"
    if _GENERATED_PATH_RE.search(file.filename):
        return "generated/vendored path"
    lowered = file.filename.lower()
    if lowered.endswith(tuple(_DOCS_EXTENSIONS)) or _DOCS_PREFIX_RE.search(file.filename):
        return "pure docs"
    return None


def triage_files(files: list[FilePatch]) -> TriageResult:
    kept: list[FilePatch] = []

    for file in files:
        reason = _skip_reason(file)
        if reason is None:
            kept.append(file)
        else:
            logger.info("triage: skipping %s (%s)", file.filename, reason)

    logger.info("triage complete: %d kept, %d skipped", len(kept), len(files) - len(kept))
    return TriageResult(files=kept)
