import json
import logging
from concurrent.futures import Executor, ThreadPoolExecutor
from dataclasses import dataclass

from src import foundry_agent
from src.diff_review import Finding
from src.foundry_agent import AgentCallError, OpenAIClientLike
from src.github_types import RepositoryLike
from src.repo_tools import RepoToolError, get_file_content, list_repo_files

logger = logging.getLogger(__name__)

VALID_CONFIDENCES = {"high", "medium", "low"}


@dataclass
class VerifiedFinding:
    finding: Finding
    confirmed: bool | None
    confidence: str | None
    reasoning: str | None


@dataclass
class _Verdict:
    index: int
    confirmed: bool
    confidence: str | None
    reasoning: str


def verify_findings(
    skeptic_client: OpenAIClientLike,
    findings: list[Finding],
    repo: RepositoryLike,
    ref: str,
    executor: Executor | None = None,
) -> list[VerifiedFinding]:
    if not findings:
        return []

    by_file: dict[str, list[Finding]] = {}
    for finding in findings:
        by_file.setdefault(finding.file, []).append(finding)

    logger.info("verifying %d finding(s) across %d file(s)", len(findings), len(by_file))

    owns_executor = executor is None
    pool = executor or ThreadPoolExecutor(max_workers=min(len(by_file), foundry_agent.DEFAULT_MAX_WORKERS) or 1)

    try:
        futures = {
            filename: pool.submit(_verify_one_file, skeptic_client, filename, file_findings, repo, ref)
            for filename, file_findings in by_file.items()
        }
        results_by_file = {filename: future.result() for filename, future in futures.items()}
    finally:
        if owns_executor:
            pool.shutdown()

    verified = _flatten_in_original_order(findings, results_by_file)

    confirmed_count = sum(1 for vf in verified if vf.confirmed is True)
    disproved_count = sum(1 for vf in verified if vf.confirmed is False)
    unverified_count = sum(1 for vf in verified if vf.confirmed is None)
    logger.info(
        "verification complete: %d confirmed, %d disproved, %d unverified",
        confirmed_count,
        disproved_count,
        unverified_count,
    )
    return verified


def _flatten_in_original_order(
    findings: list[Finding], results_by_file: dict[str, list["VerifiedFinding"]]
) -> list[VerifiedFinding]:
    cursors = dict.fromkeys(results_by_file, 0)
    verified: list[VerifiedFinding] = []
    for finding in findings:
        cursor = cursors[finding.file]
        verified.append(results_by_file[finding.file][cursor])
        cursors[finding.file] = cursor + 1
    return verified


def _verify_one_file(
    skeptic_client: OpenAIClientLike, filename: str, findings: list[Finding], repo: RepositoryLike, ref: str
) -> list[VerifiedFinding]:
    try:
        full_content = get_file_content(repo, filename, ref)
        repo_files = list_repo_files(repo, ref)
        user_input = _build_skeptic_prompt(filename, full_content, findings, repo_files)

        def get_response(agent_input: str):
            return foundry_agent.call_agent(skeptic_client, agent_input)

        verdicts = foundry_agent.call_with_repair(
            get_response, user_input, parse=lambda text: _parse_verdicts(text, len(findings)), label=filename
        )
    except (RepoToolError, AgentCallError) as exc:
        logger.error("verification failed for %s: %s", filename, exc)
        return [VerifiedFinding(finding=f, confirmed=None, confidence=None, reasoning=None) for f in findings]

    return [
        VerifiedFinding(finding=f, confirmed=v.confirmed, confidence=v.confidence, reasoning=v.reasoning)
        for f, v in zip(findings, verdicts, strict=True)
    ]


def _build_skeptic_prompt(filename: str, full_content: str, findings: list[Finding], repo_files: list[str]) -> str:
    tagged = [
        {"index": i, "category": f.category, "line": f.line, "severity": f.severity, "message": f.message}
        for i, f in enumerate(findings)
    ]
    return (
        f"File: {filename}\n\n"
        f"Full file content:\n{full_content}\n\n"
        f"Candidate findings to evaluate:\n{json.dumps(tagged)}\n\n"
        f"Repo file listing:\n{json.dumps(repo_files)}"
    )


def _parse_verdicts(output_text: str, expected_count: int) -> list[_Verdict]:
    try:
        payload = json.loads(output_text)
    except json.JSONDecodeError as exc:
        raise AgentCallError(f"skeptic response was not valid JSON: {exc}") from exc

    if not isinstance(payload, dict) or "verdicts" not in payload:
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

    verdicts_by_index = {verdict.index: verdict for verdict in verdicts}
    return [verdicts_by_index[i] for i in range(expected_count)]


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
