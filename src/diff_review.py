import json
import logging
import re
from concurrent.futures import Executor, ThreadPoolExecutor
from dataclasses import dataclass

from src import foundry_agent
from src.foundry_agent import AgentCallError, FunctionCall, OpenAIClientLike
from src.github_types import RepositoryLike
from src.repo_tools import RepoToolError, execute_tool
from src.trigger import FilePatch

logger = logging.getLogger(__name__)

VALID_CATEGORIES = {"bug", "security", "missing_test", "style"}
VALID_SEVERITIES = {"high", "medium", "low"}
MAX_TOOL_ROUNDS = 4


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
    pool = executor or ThreadPoolExecutor(max_workers=min(len(files), foundry_agent.DEFAULT_MAX_WORKERS) or 1)

    try:
        futures = [pool.submit(_review_one_file, openai_client, file, repo, ref) for file in files]

        findings: list[Finding] = []
        failed_files: list[FileFailure] = []
        for file, future in zip(files, futures, strict=True):
            try:
                findings.extend(future.result())
            except AgentCallError as exc:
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

    def get_response(agent_input: str):
        return foundry_agent.run_tool_loop(
            openai_client,
            file.filename,
            agent_input,
            execute_tool_call=lambda call: _execute_tool_call(call, repo, ref, allowed_path=file.filename),
            max_rounds=MAX_TOOL_ROUNDS,
        )

    findings = foundry_agent.call_with_repair(
        get_response, user_input, parse=lambda text: _parse_findings(text, touched_files), label=file.filename
    )

    logger.info("%s: review complete, %d finding(s)", file.filename, len(findings))
    return findings


def _execute_tool_call(call: FunctionCall, repo: RepositoryLike, ref: str, allowed_path: str) -> dict:
    try:
        arguments = json.loads(call.arguments)
        if call.name == "get_file_content" and arguments.get("path") != allowed_path:
            output = (
                f"error: get_file_content is limited to the file under review ({allowed_path!r}); "
                f"refusing {arguments.get('path')!r}"
            )
        else:
            output = execute_tool(call.name, repo, ref, arguments)
    except RepoToolError as exc:
        output = f"error: {exc}"
    except (json.JSONDecodeError, KeyError) as exc:
        output = f"error: invalid tool call arguments: {exc}"

    return {"type": "function_call_output", "call_id": call.call_id, "output": output}


def _parse_findings(output_text: str, touched_files: list[str]) -> list[Finding]:
    try:
        payload = json.loads(output_text)
    except json.JSONDecodeError as exc:
        raise AgentCallError(f"agent response was not valid JSON: {exc}") from exc

    if not isinstance(payload, dict) or "findings" not in payload:
        raise AgentCallError("agent response missing 'findings' key")

    raw_findings = payload["findings"]
    if not isinstance(raw_findings, list):
        raise AgentCallError("'findings' was not a list")

    findings = [_parse_finding(raw) for raw in raw_findings]

    out_of_scope = [finding for finding in findings if finding.file not in touched_files]
    if out_of_scope:
        for finding in out_of_scope:
            logger.warning("dropping out-of-scope finding for untouched file: %s", finding.file)
        findings = [finding for finding in findings if finding.file in touched_files]

    return findings


def _parse_finding(raw: object) -> Finding:
    if not isinstance(raw, dict):
        raise AgentCallError(f"finding was not an object: {raw!r}")

    required = {"category", "file", "severity", "message"}
    missing = required - raw.keys()
    if missing:
        raise AgentCallError(f"finding missing required field(s): {missing}")

    if raw["category"] not in VALID_CATEGORIES:
        raise AgentCallError(f"unrecognized category: {raw['category']!r}")

    if raw["severity"] not in VALID_SEVERITIES:
        raise AgentCallError(f"unrecognized severity: {raw['severity']!r}")

    line = raw.get("line")
    if line is not None and (isinstance(line, bool) or not isinstance(line, int)):
        raise AgentCallError(f"'line' must be an integer or null, got: {line!r}")

    return Finding(
        category=raw["category"],
        file=raw["file"],
        line=line,
        severity=raw["severity"],
        message=(
            re.sub(r"<!--\s*mr-reviewer:.*?-->", "", raw["message"], flags=re.DOTALL)
            if isinstance(raw["message"], str)
            else raw["message"]
        ),
    )
