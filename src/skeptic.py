import json
import logging
from concurrent.futures import Executor, ThreadPoolExecutor
from dataclasses import dataclass

from src import foundry_agent
from src.diff_review import Finding
from src.foundry_agent import AgentCallError, OpenAIClientLike
from src.github_types import RepositoryLike
from src.pr_memory import ContinuityVerdict, TrackedFinding
from src.repo_tools import RepoToolError, get_file_content, list_repo_files

logger = logging.getLogger(__name__)

VALID_CONFIDENCES = {"high", "medium", "low"}
MAX_SKEPTIC_FILE_CHARS = 100_000
MAX_SKEPTIC_LISTING_PATHS = 2_000


@dataclass
class VerifiedFinding:
    finding: Finding
    confirmed: bool | None
    confidence: str | None
    reasoning: str | None


@dataclass
class VerificationResult:
    new_verdicts: list[VerifiedFinding]
    continuity_verdicts: list[ContinuityVerdict]


@dataclass
class _Verdict:
    index: int
    confirmed: bool
    confidence: str | None
    reasoning: str


@dataclass
class _ContinuityRaw:
    id: str
    still_present: bool
    confidence: str | None
    line: int | None
    reasoning: str


def review_and_remember(
    skeptic_client: OpenAIClientLike,
    new_findings: list[Finding],
    prior_findings: list[TrackedFinding],
    repo: RepositoryLike,
    ref: str,
    dismissed_findings: list[TrackedFinding] | None = None,
    executor: Executor | None = None,
) -> VerificationResult:
    if not new_findings and not prior_findings:
        return VerificationResult(new_verdicts=[], continuity_verdicts=[])

    new_by_file: dict[str, list[Finding]] = {}
    for finding in new_findings:
        new_by_file.setdefault(finding.file, []).append(finding)

    prior_by_file: dict[str, list[TrackedFinding]] = {}
    for tracked in prior_findings:
        prior_by_file.setdefault(tracked.file, []).append(tracked)

    dismissed_by_file: dict[str, list[TrackedFinding]] = {}
    for tracked in dismissed_findings or []:
        dismissed_by_file.setdefault(tracked.file, []).append(tracked)

    files = list(dict.fromkeys([*new_by_file, *prior_by_file]))
    logger.info(
        "reviewing %d file(s): %d new finding(s), %d prior tracked finding(s)",
        len(files),
        len(new_findings),
        len(prior_findings),
    )

    owns_executor = executor is None
    pool = executor or ThreadPoolExecutor(max_workers=min(len(files), foundry_agent.DEFAULT_MAX_WORKERS) or 1)

    try:
        futures = {
            filename: pool.submit(
                _verify_one_file,
                skeptic_client,
                filename,
                new_by_file.get(filename, []),
                prior_by_file.get(filename, []),
                dismissed_by_file.get(filename, []),
                repo,
                ref,
            )
            for filename in files
        }
        results_by_file = {filename: future.result() for filename, future in futures.items()}
    finally:
        if owns_executor:
            pool.shutdown()

    new_verdicts = _flatten_in_original_order(new_findings, {f: r[0] for f, r in results_by_file.items()})
    continuity_verdicts = _flatten_in_original_order(
        prior_findings, {f: r[1] for f, r in results_by_file.items()}, key=lambda t: t.file
    )

    confirmed = sum(1 for v in new_verdicts if v.confirmed is True)
    disproved = sum(1 for v in new_verdicts if v.confirmed is False)
    unverified = sum(1 for v in new_verdicts if v.confirmed is None)
    still_present = sum(1 for c in continuity_verdicts if c.still_present is True)
    resolved = sum(1 for c in continuity_verdicts if c.still_present is False)
    unknown = sum(1 for c in continuity_verdicts if c.still_present is None)
    logger.info(
        "review complete: new: %d confirmed, %d disproved, %d unverified | "
        "continuity: %d still present, %d resolved, %d unknown",
        confirmed,
        disproved,
        unverified,
        still_present,
        resolved,
        unknown,
    )
    return VerificationResult(new_verdicts=new_verdicts, continuity_verdicts=continuity_verdicts)


def _flatten_in_original_order(items, results_by_file, key=lambda item: item.file):
    cursors = dict.fromkeys(results_by_file, 0)
    flattened = []
    for item in items:
        filename = key(item)
        cursor = cursors[filename]
        flattened.append(results_by_file[filename][cursor])
        cursors[filename] = cursor + 1
    return flattened


def _verify_one_file(
    skeptic_client: OpenAIClientLike,
    filename: str,
    new_findings: list[Finding],
    prior_findings: list[TrackedFinding],
    dismissed_findings: list[TrackedFinding],
    repo: RepositoryLike,
    ref: str,
) -> tuple[list[VerifiedFinding], list[ContinuityVerdict]]:
    try:
        full_content = get_file_content(repo, filename, ref)
        repo_files = list_repo_files(repo, ref)
        _check_prompt_bounds(filename, full_content, repo_files)
        user_input = _build_skeptic_prompt(
            filename, full_content, new_findings, prior_findings, dismissed_findings, repo_files
        )
        expected_ids = {tracked.id for tracked in prior_findings}

        def get_response(agent_input: str):
            return foundry_agent.call_agent(skeptic_client, agent_input)

        verdicts_by_index, continuity_by_id = foundry_agent.call_with_repair(
            get_response,
            user_input,
            parse=lambda text: _parse_skeptic_response(text, len(new_findings), expected_ids),
            label=filename,
        )
    except (RepoToolError, AgentCallError) as exc:
        logger.error("review failed for %s: %s", filename, exc)
        unverified = [VerifiedFinding(finding=f, confirmed=None, confidence=None, reasoning=None) for f in new_findings]
        unknown = [
            ContinuityVerdict(persisted=t, still_present=None, confidence=None, line=None, reasoning=None)
            for t in prior_findings
        ]
        return unverified, unknown

    new_verdicts = [
        VerifiedFinding(
            finding=finding,
            confirmed=verdicts_by_index[i].confirmed,
            confidence=verdicts_by_index[i].confidence,
            reasoning=verdicts_by_index[i].reasoning,
        )
        for i, finding in enumerate(new_findings)
    ]
    continuity_verdicts = [
        ContinuityVerdict(
            persisted=tracked,
            still_present=continuity_by_id[tracked.id].still_present,
            confidence=continuity_by_id[tracked.id].confidence,
            line=continuity_by_id[tracked.id].line,
            reasoning=continuity_by_id[tracked.id].reasoning,
        )
        for tracked in prior_findings
    ]
    return new_verdicts, continuity_verdicts


def answer_question(
    skeptic_client: OpenAIClientLike,
    finding: TrackedFinding,
    question: str,
    repo: RepositoryLike,
    ref: str,
) -> str | None:
    """Answers a developer's free-form reply to one of the bot's own reported findings. A
    one-shot call, independent of review_and_remember's per-push fan-out - this is triggered
    directly from a reply, not from a regular review run. Returns None (never raises) on
    failure, so the caller can fall back to the finding's own stored reasoning."""
    try:
        full_content = get_file_content(repo, finding.file, ref)
        _check_prompt_bounds(finding.file, full_content)
        user_input = _build_question_prompt(finding, full_content, question)

        def get_response(agent_input: str):
            return foundry_agent.call_agent(skeptic_client, agent_input)

        return foundry_agent.call_with_repair(
            get_response, user_input, parse=_parse_reply_response, label=finding.id
        )
    except (RepoToolError, AgentCallError) as exc:
        logger.error("could not answer developer question about finding %s: %s", finding.id, exc)
        return None


def _check_prompt_bounds(filename: str, full_content: str, repo_files: list[str] | None = None) -> None:
    if len(full_content) > MAX_SKEPTIC_FILE_CHARS:
        raise RepoToolError(
            f"{filename} is {len(full_content)} characters, over the {MAX_SKEPTIC_FILE_CHARS} character cap"
        )
    if repo_files is not None and len(repo_files) > MAX_SKEPTIC_LISTING_PATHS:
        raise RepoToolError(
            f"repo listing has {len(repo_files)} paths, over the {MAX_SKEPTIC_LISTING_PATHS} path cap"
        )


def _build_question_prompt(finding: TrackedFinding, full_content: str, question: str) -> str:
    return "\n\n".join(
        [
            f"File: {finding.file}",
            f"Finding being discussed: {json.dumps({'category': finding.category, 'severity': finding.severity, 'message': finding.message, 'line': finding.line, 'original_reasoning': finding.reasoning})}",
            f"Full file content:\n{full_content}",
            f"Developer's reply to this finding:\n{question}",
        ]
    )


def _parse_reply_response(output_text: str) -> str:
    try:
        payload = json.loads(output_text)
    except json.JSONDecodeError as exc:
        raise AgentCallError(f"reply response was not valid JSON: {exc}") from exc

    if not isinstance(payload, dict) or "reply" not in payload:
        raise AgentCallError("reply response missing 'reply' key")

    reply = payload["reply"]
    if not isinstance(reply, str) or not reply:
        raise AgentCallError(f"'reply' must be a non-empty string, got: {reply!r}")

    return reply


def _build_skeptic_prompt(
    filename: str,
    full_content: str,
    new_findings: list[Finding],
    prior_findings: list[TrackedFinding],
    dismissed_findings: list[TrackedFinding],
    repo_files: list[str],
) -> str:
    sections = [f"File: {filename}", "", f"Full file content:\n{full_content}"]

    if new_findings:
        tagged = [
            {"index": i, "category": f.category, "line": f.line, "severity": f.severity, "message": f.message}
            for i, f in enumerate(new_findings)
        ]
        sections.append(f"Candidate findings to evaluate:\n{json.dumps(tagged)}")

    if prior_findings:
        tagged_prior = [
            {
                "id": t.id,
                "category": t.category,
                "line": t.line,
                "severity": t.severity,
                "message": t.message,
                "confidence": t.confidence,
            }
            for t in prior_findings
        ]
        sections.append(f"Previously-reported findings to re-check:\n{json.dumps(tagged_prior)}")

    if dismissed_findings:
        tagged_dismissed = [
            {"category": t.category, "message": t.message}
            for t in dismissed_findings
        ]
        sections.append(
            f"Findings a human has already dismissed as false positives for this file "
            f"(do not confirm a new candidate that is the same underlying issue):\n{json.dumps(tagged_dismissed)}"
        )

    sections.append(f"Repo file listing:\n{json.dumps(repo_files)}")
    return "\n\n".join(sections)


def _parse_skeptic_response(
    output_text: str, expected_new_count: int, expected_ids: set[str]
) -> tuple[dict[int, _Verdict], dict[str, _ContinuityRaw]]:
    try:
        payload = json.loads(output_text)
    except json.JSONDecodeError as exc:
        raise AgentCallError(f"skeptic response was not valid JSON: {exc}") from exc

    if not isinstance(payload, dict):
        raise AgentCallError("skeptic response was not a JSON object")

    return (
        _parse_verdicts_section(payload, expected_new_count),
        _parse_continuity_section(payload, expected_ids),
    )


def _parse_verdicts_section(payload: dict, expected_count: int) -> dict[int, _Verdict]:
    if "verdicts" not in payload:
        raise AgentCallError("skeptic response missing 'verdicts' key")

    raw_verdicts = payload["verdicts"]
    if not isinstance(raw_verdicts, list):
        raise AgentCallError("'verdicts' was not a list")

    verdicts = [_parse_verdict(raw) for raw in raw_verdicts]

    indices = sorted(verdict.index for verdict in verdicts)
    if indices != list(range(expected_count)):
        raise AgentCallError(
            f"expected exactly one verdict per index 0..{expected_count - 1}, got indices {indices}"
        )

    return {verdict.index: verdict for verdict in verdicts}


def _parse_continuity_section(payload: dict, expected_ids: set[str]) -> dict[str, _ContinuityRaw]:
    if "continuity" not in payload:
        raise AgentCallError("skeptic response missing 'continuity' key")

    raw_continuity = payload["continuity"]
    if not isinstance(raw_continuity, list):
        raise AgentCallError("'continuity' was not a list")

    continuity = [_parse_continuity(raw) for raw in raw_continuity]

    ids = sorted(c.id for c in continuity)
    if ids != sorted(expected_ids):
        raise AgentCallError(
            f"expected exactly one continuity verdict per id {sorted(expected_ids)}, got {ids}"
        )

    return {c.id: c for c in continuity}


def _parse_verdict(raw: object) -> _Verdict:
    if not isinstance(raw, dict):
        raise AgentCallError(f"verdict was not an object: {raw!r}")

    required = {"index", "confirmed", "confidence", "reasoning"}
    missing = required - raw.keys()
    if missing:
        raise AgentCallError(f"verdict missing required field(s): {missing}")

    index = raw["index"]
    if isinstance(index, bool) or not isinstance(index, int):
        raise AgentCallError(f"'index' must be an integer, got: {index!r}")

    confirmed = raw["confirmed"]
    if not isinstance(confirmed, bool):
        raise AgentCallError(f"'confirmed' must be a boolean, got: {confirmed!r}")

    confidence = raw["confidence"]
    if confirmed and confidence not in VALID_CONFIDENCES:
        raise AgentCallError(f"unrecognized confidence for a confirmed finding: {confidence!r}")

    reasoning = raw["reasoning"]
    if not isinstance(reasoning, str):
        raise AgentCallError(f"'reasoning' must be a string, got: {reasoning!r}")

    return _Verdict(index=index, confirmed=confirmed, confidence=confidence if confirmed else None, reasoning=reasoning)


def _parse_continuity(raw: object) -> _ContinuityRaw:
    if not isinstance(raw, dict):
        raise AgentCallError(f"continuity verdict was not an object: {raw!r}")

    required = {"id", "still_present", "confidence", "line", "reasoning"}
    missing = required - raw.keys()
    if missing:
        raise AgentCallError(f"continuity verdict missing required field(s): {missing}")

    id_ = raw["id"]
    if not isinstance(id_, str) or not id_:
        raise AgentCallError(f"'id' must be a non-empty string, got: {id_!r}")

    still_present = raw["still_present"]
    if not isinstance(still_present, bool):
        raise AgentCallError(f"'still_present' must be a boolean, got: {still_present!r}")

    confidence = raw["confidence"]
    if still_present and confidence not in VALID_CONFIDENCES:
        raise AgentCallError(f"unrecognized confidence for a still-present finding: {confidence!r}")

    line = raw["line"]
    if line is not None and (isinstance(line, bool) or not isinstance(line, int)):
        raise AgentCallError(f"'line' must be an integer or null, got: {line!r}")

    reasoning = raw["reasoning"]
    if not isinstance(reasoning, str):
        raise AgentCallError(f"'reasoning' must be a string, got: {reasoning!r}")

    return _ContinuityRaw(
        id=id_,
        still_present=still_present,
        confidence=confidence if still_present else None,
        line=line if still_present else None,
        reasoning=reasoning,
    )
