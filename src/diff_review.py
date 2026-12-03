import json
import logging
from concurrent.futures import Executor, ThreadPoolExecutor
from dataclasses import dataclass
from typing import Protocol

from src.github_types import RepositoryLike
from src.repo_tools import RepoToolError, execute_tool
from src.trigger import FilePatch

logger = logging.getLogger(__name__)

VALID_CATEGORIES = {"bug", "security", "missing_test", "style"}
VALID_SEVERITIES = {"high", "medium", "low"}
MAX_WORKERS = 8
MAX_TOOL_ROUNDS = 4
HARD_FAILURE_STATUSES = {"failed", "cancelled", "incomplete"}


class _FunctionCall(Protocol):
    type: str
    call_id: str
    name: str
    arguments: str


class _Response(Protocol):
    id: str
    status: str | None
    output: list[_FunctionCall]
    output_text: str


class _Responses(Protocol):
    def create(
        self, input: str | list[dict], previous_response_id: str | None = None
    ) -> _Response: ...


class OpenAIClientLike(Protocol):
    responses: _Responses


class DiffReviewError(Exception):
    pass


@dataclass
class Finding:
    category: str
    file: str
    line: int | None
    severity: str
    message: str


@dataclass
class FileFailure:
    filename: str
    error: str


@dataclass
class FanOutResult:
    findings: list[Finding]
    failed_files: list[FileFailure]


def review_files(
    openai_client: OpenAIClientLike,
    files: list[FilePatch],
    repo: RepositoryLike,
    ref: str,
    executor: Executor | None = None,
) -> FanOutResult:
    logger.info("reviewing %d file(s) in parallel", len(files))

    owns_executor = executor is None
    pool = executor or ThreadPoolExecutor(max_workers=min(len(files), MAX_WORKERS) or 1)

    try:
        futures = [pool.submit(_review_one_file, openai_client, file, repo, ref) for file in files]

        findings: list[Finding] = []
        failed_files: list[FileFailure] = []
        for file, future in zip(files, futures, strict=True):
            try:
                findings.extend(future.result())
            except DiffReviewError as exc:
                logger.error("review failed for %s: %s", file.filename, exc)
                failed_files.append(FileFailure(filename=file.filename, error=str(exc)))
    finally:
        if owns_executor:
            pool.shutdown()

    logger.info(
        "fan-out complete: %d finding(s), %d file(s) failed out of %d",
        len(findings),
        len(failed_files),
        len(files),
    )
    return FanOutResult(findings=findings, failed_files=failed_files)


def _review_one_file(
    openai_client: OpenAIClientLike, file: FilePatch, repo: RepositoryLike, ref: str
) -> list[Finding]:
    touched_files = [file.filename]
    diff_text = f"--- a/{file.filename}\n+++ b/{file.filename}\n{file.patch}" if file.patch else ""

    logger.info("reviewing %s: %d chars of diff text", file.filename, len(diff_text))

    user_input = f"Touched files: {json.dumps(touched_files)}\n\nDiff:\n{diff_text}"
    response = _run_tool_loop(openai_client, file.filename, user_input, repo, ref)

    try:
        findings = _parse_findings(response.output_text, touched_files)
    except DiffReviewError as exc:
        logger.warning("%s: response failed to parse, attempting repair: %s", file.filename, exc)
        repair_input = _build_repair_input(user_input, response.output_text, exc)
        repair_response = _run_tool_loop(openai_client, file.filename, repair_input, repo, ref)
        try:
            findings = _parse_findings(repair_response.output_text, touched_files)
        except DiffReviewError:
            logger.error("%s: repair attempt also failed to parse, giving up", file.filename)
            raise
        logger.info("%s: repair attempt succeeded", file.filename)

    logger.info("%s: review complete, %d finding(s)", file.filename, len(findings))
    return findings


def _run_tool_loop(
    openai_client: OpenAIClientLike, filename: str, user_input: str, repo: RepositoryLike, ref: str
) -> _Response:
    response = _call_agent(openai_client, user_input)

    for round_number in range(1, MAX_TOOL_ROUNDS + 1):
        if response.status in HARD_FAILURE_STATUSES:
            raise DiffReviewError(f"Foundry agent response had status {response.status!r}")

        tool_calls = [item for item in response.output if item.type == "function_call"]
        if not tool_calls:
            return response

        logger.info(
            "%s: round %d, executing %d tool call(s)", filename, round_number, len(tool_calls)
        )
        tool_outputs = [_execute_tool_call(call, repo, ref) for call in tool_calls]
        response = _call_agent(openai_client, tool_outputs, previous_response_id=response.id)

    raise DiffReviewError(f"exceeded {MAX_TOOL_ROUNDS} tool-call round(s) without a final response")


def _execute_tool_call(call: _FunctionCall, repo: RepositoryLike, ref: str) -> dict:
    try:
        arguments = json.loads(call.arguments)
        output = execute_tool(call.name, repo, ref, arguments)
    except RepoToolError as exc:
        output = f"error: {exc}"
    except (json.JSONDecodeError, KeyError) as exc:
        output = f"error: invalid tool call arguments: {exc}"

    return {"type": "function_call_output", "call_id": call.call_id, "output": output}


def _call_agent(
    openai_client: OpenAIClientLike, agent_input: str | list[dict], previous_response_id: str | None = None
) -> _Response:
    kwargs = {"input": agent_input}
    if previous_response_id is not None:
        kwargs["previous_response_id"] = previous_response_id

    try:
        return openai_client.responses.create(**kwargs)
    except Exception as exc:
        logger.error("Foundry agent call failed: %s", exc)
        raise DiffReviewError(f"Foundry agent call failed: {exc}") from exc


def _build_repair_input(original_input: str, bad_output: str, parse_error: DiffReviewError) -> str:
    return (
        f"{original_input}\n\n"
        f"Your previous response could not be parsed:\n{bad_output}\n\n"
        f"Parse error: {parse_error}\n\n"
        "Please return corrected JSON matching the required schema."
    )


def _parse_findings(output_text: str, touched_files: list[str]) -> list[Finding]:
    try:
        payload = json.loads(output_text)
    except json.JSONDecodeError as exc:
        raise DiffReviewError(f"agent response was not valid JSON: {exc}") from exc

    if not isinstance(payload, dict) or "findings" not in payload:
        raise DiffReviewError("agent response missing 'findings' key")

    raw_findings = payload["findings"]
    if not isinstance(raw_findings, list):
        raise DiffReviewError("'findings' was not a list")

    findings = [_parse_finding(raw) for raw in raw_findings]

    out_of_scope = [finding for finding in findings if finding.file not in touched_files]
    if out_of_scope:
        for finding in out_of_scope:
            logger.warning("dropping out-of-scope finding for untouched file: %s", finding.file)
        findings = [finding for finding in findings if finding.file in touched_files]

    return findings


def _parse_finding(raw: object) -> Finding:
    if not isinstance(raw, dict):
        raise DiffReviewError(f"finding was not an object: {raw!r}")

    required = {"category", "file", "severity", "message"}
    missing = required - raw.keys()
    if missing:
        raise DiffReviewError(f"finding missing required field(s): {missing}")

    if raw["category"] not in VALID_CATEGORIES:
        raise DiffReviewError(f"unrecognized category: {raw['category']!r}")

    if raw["severity"] not in VALID_SEVERITIES:
        raise DiffReviewError(f"unrecognized severity: {raw['severity']!r}")

    line = raw.get("line")
    if line is not None and (isinstance(line, bool) or not isinstance(line, int)):
        raise DiffReviewError(f"'line' must be an integer or null, got: {line!r}")

    return Finding(
        category=raw["category"],
        file=raw["file"],
        line=line,
        severity=raw["severity"],
        message=raw["message"],
    )
