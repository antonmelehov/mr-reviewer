import base64
import json
import logging
import re
import secrets
from dataclasses import dataclass
from typing import TYPE_CHECKING

from src.diff_review import VALID_CATEGORIES, VALID_SEVERITIES

if TYPE_CHECKING:
    from src.skeptic import VerifiedFinding

logger = logging.getLogger(__name__)

STATE_RE = re.compile(r"<!-- mr-reviewer:state:(?P<b64>[A-Za-z0-9+/=]+) -->")
SUMMARY_MARKER = "<!-- mr-reviewer:summary -->"
_CONTROL_MARKER_RE = re.compile(r"<!--\s*mr-reviewer:.*?-->", re.DOTALL)
VALID_CONFIDENCES = {"high", "medium", "low"}


def strip_control_markers(text: str) -> str:
    return _CONTROL_MARKER_RE.sub("", text)


def _state_search_start(summary_body: str) -> int:
    marker_at = summary_body.find(SUMMARY_MARKER)
    if marker_at == -1:
        return 0
    return marker_at + len(SUMMARY_MARKER)


def replace_state_block(summary_body: str, replacement: str) -> str:
    start = _state_search_start(summary_body)
    head, tail = summary_body[:start], summary_body[start:]
    return head + STATE_RE.sub(replacement, tail, count=1)


@dataclass
class TrackedFinding:
    id: str
    file: str
    category: str
    severity: str
    message: str
    line: int | None
    confidence: str
    reasoning: str | None = None
    dismissed: bool = False


@dataclass
class ContinuityVerdict:
    persisted: TrackedFinding
    still_present: bool | None
    confidence: str | None
    line: int | None
    reasoning: str | None


def read_state(summary_body: str) -> tuple[list[TrackedFinding], bool]:
    """Returns findings and whether the block was readable.

    A missing block is readable and empty: there is no prior state. A block that
    is present but cannot be parsed is not readable. Callers must not treat that
    as a clean empty review.
    """
    match = STATE_RE.search(summary_body, _state_search_start(summary_body))
    if match is None:
        return [], True

    try:
        raw_json = base64.b64decode(match.group("b64"), validate=True).decode("utf-8")
        payload = json.loads(raw_json)
        return [_parse_tracked_finding(raw) for raw in payload["findings"]], True
    except Exception as exc:
        logger.warning("could not decode prior state: %s", exc)
        return [], False


def decode_state(summary_body: str) -> list[TrackedFinding]:
    findings, _readable = read_state(summary_body)
    return findings


def _parse_tracked_finding(raw: object) -> TrackedFinding:
    if not isinstance(raw, dict):
        raise ValueError(f"tracked finding was not an object: {raw!r}")

    required = {"id", "file", "category", "severity", "message", "line", "confidence"}
    missing = required - raw.keys()
    if missing:
        raise ValueError(f"tracked finding missing required field(s): {missing}")

    if not isinstance(raw["id"], str) or not raw["id"]:
        raise ValueError(f"'id' must be a non-empty string, got: {raw['id']!r}")

    if raw["category"] not in VALID_CATEGORIES:
        raise ValueError(f"unrecognized category: {raw['category']!r}")

    if raw["severity"] not in VALID_SEVERITIES:
        raise ValueError(f"unrecognized severity: {raw['severity']!r}")

    if raw["confidence"] not in VALID_CONFIDENCES:
        raise ValueError(f"unrecognized confidence: {raw['confidence']!r}")

    line = raw["line"]
    if line is not None and (isinstance(line, bool) or not isinstance(line, int)):
        raise ValueError(f"'line' must be an integer or null, got: {line!r}")

    reasoning = raw.get("reasoning")
    if reasoning is not None and not isinstance(reasoning, str):
        raise ValueError(f"'reasoning' must be a string or null, got: {reasoning!r}")

    dismissed = raw.get("dismissed", False)
    if not isinstance(dismissed, bool):
        raise ValueError(f"'dismissed' must be a boolean, got: {dismissed!r}")

    return TrackedFinding(
        id=raw["id"],
        file=raw["file"],
        category=raw["category"],
        severity=raw["severity"],
        message=strip_control_markers(raw["message"]) if isinstance(raw["message"], str) else raw["message"],
        line=line,
        confidence=raw["confidence"],
        reasoning=reasoning,
        dismissed=dismissed,
    )


def encode_state(tracked: list[TrackedFinding]) -> str:
    payload = {
        "findings": [
            {
                "id": finding.id,
                "file": finding.file,
                "category": finding.category,
                "severity": finding.severity,
                "message": finding.message,
                "line": finding.line,
                "confidence": finding.confidence,
                "reasoning": finding.reasoning,
                "dismissed": finding.dismissed,
            }
            for finding in tracked
        ]
    }
    raw_json = json.dumps(payload)
    b64 = base64.b64encode(raw_json.encode("utf-8")).decode("ascii")
    return f"<!-- mr-reviewer:state:{b64} -->"


def merge_findings(
    new_verdicts: list["VerifiedFinding"],
    continuity_verdicts: list[ContinuityVerdict],
    dismissed: list[TrackedFinding] | None = None,
) -> list[TrackedFinding]:
    """Reconciles prior persisted state (embedded in continuity_verdicts' `.persisted`) against
    this run's fresh evidence.

    - A continuity verdict with still_present is False drops that prior finding.
    - A continuity verdict with still_present is None (couldn't check) carries the prior
      finding forward completely unchanged (conservative: never lose track on a transient
      failure).
    - A continuity verdict with still_present is True carries the prior finding's id forward,
      updating its line/confidence/reasoning (and message, kept as-is since the agent isn't
      asked to reword it) from the verdict.
    - A newly-confirmed candidate is assigned a fresh id, UNLESS a continuing finding already
      occupies its (file, category) this run, in which case it's treated as a redundant
      rediscovery of the same issue and dropped (ADR-014's collision dedup rule).
    - `dismissed` findings (ADR-015) are passed through unchanged, forever — they are never
      continuity-checked and never dropped by this function.
    """
    continuing: list[TrackedFinding] = []
    for verdict in continuity_verdicts:
        if verdict.still_present is False:
            continue
        if verdict.still_present is None:
            continuing.append(verdict.persisted)
            continue
        continuing.append(
            TrackedFinding(
                id=verdict.persisted.id,
                file=verdict.persisted.file,
                category=verdict.persisted.category,
                severity=verdict.persisted.severity,
                message=verdict.persisted.message,
                line=verdict.line,
                confidence=verdict.confidence,
                reasoning=verdict.reasoning,
            )
        )

    continuing_keys = {(finding.file, finding.category) for finding in continuing}

    fresh: list[TrackedFinding] = []
    for verdict in new_verdicts:
        if not verdict.confirmed:
            continue
        key = (verdict.finding.file, verdict.finding.category)
        if key in continuing_keys:
            logger.info(
                "dropping newly-confirmed %s finding for %s: collides with a continuing tracked finding",
                verdict.finding.category,
                verdict.finding.file,
            )
            continue
        fresh.append(
            TrackedFinding(
                id=secrets.token_hex(4),
                file=verdict.finding.file,
                category=verdict.finding.category,
                severity=verdict.finding.severity,
                message=verdict.finding.message,
                line=verdict.finding.line,
                confidence=verdict.confidence,
                reasoning=verdict.reasoning,
            )
        )

    return continuing + fresh + (dismissed or [])
