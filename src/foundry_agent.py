import logging
from collections.abc import Callable
from typing import Protocol, TypeVar

logger = logging.getLogger(__name__)

T = TypeVar("T")

DEFAULT_MAX_WORKERS = 8
FOUNDRY_CLIENT_TIMEOUT_SECONDS = 600
HARD_FAILURE_STATUSES = {"failed", "cancelled", "incomplete"}


class FunctionCall(Protocol):
    type: str
    call_id: str
    name: str
    arguments: str


class Response(Protocol):
    id: str
    status: str | None
    output: list[FunctionCall]
    output_text: str


class Responses(Protocol):
    def create(
        self, input: str | list[dict], previous_response_id: str | None = None
    ) -> Response: ...


class OpenAIClientLike(Protocol):
    responses: Responses


class AgentCallError(Exception):
    pass


def call_agent(
    openai_client: OpenAIClientLike, agent_input: str | list[dict], previous_response_id: str | None = None
) -> Response:
    kwargs = {"input": agent_input}
    if previous_response_id is not None:
        kwargs["previous_response_id"] = previous_response_id

    try:
        return openai_client.responses.create(**kwargs)
    except Exception as exc:
        logger.error("Foundry agent call failed: %s", exc)
        raise AgentCallError(f"Foundry agent call failed: {exc}") from exc


def build_repair_input(original_input: str, bad_output: str, parse_error: Exception) -> str:
    return (
        f"{original_input}\n\n"
        f"Your previous response could not be parsed:\n{bad_output}\n\n"
        f"Parse error: {parse_error}\n\n"
        "Please return corrected JSON matching the required schema."
    )


def call_with_repair(
    get_response: Callable[[str], Response], user_input: str, parse: Callable[[str], T], label: str
) -> T:
    """Call `get_response(user_input)`, parse its output_text with `parse`. If `parse` raises
    AgentCallError, send one repair call (via `get_response` again, with the bad output and the
    parse error appended) and parse once more; a second failure propagates."""
    response = get_response(user_input)

    try:
        return parse(response.output_text)
    except AgentCallError as exc:
        logger.warning("%s: response failed to parse, attempting repair: %s", label, exc)
        repair_input = build_repair_input(user_input, response.output_text, exc)
        repair_response = get_response(repair_input)
        try:
            result = parse(repair_response.output_text)
        except AgentCallError:
            logger.error("%s: repair attempt also failed to parse, giving up", label)
            raise
        logger.info("%s: repair attempt succeeded", label)
        return result


def run_tool_loop(
    openai_client: OpenAIClientLike,
    label: str,
    user_input: str,
    execute_tool_call: Callable[[FunctionCall], dict],
    max_rounds: int,
) -> Response:
    """Like call_agent, but loops while the response contains function_call items: each is
    executed via `execute_tool_call` and the results fed back, until the response has no more
    tool calls or `max_rounds` is exceeded (raising AgentCallError)."""
    response = call_agent(openai_client, user_input)

    for round_number in range(1, max_rounds + 1):
        tool_calls = _tool_calls_or_raise(response)
        if not tool_calls:
            return response

        logger.info("%s: round %d, executing %d tool call(s)", label, round_number, len(tool_calls))
        tool_outputs = [execute_tool_call(call) for call in tool_calls]
        response = call_agent(openai_client, tool_outputs, previous_response_id=response.id)

    # The follow-up from the last allowed tool round is a real response. Fail only
    # when that response is still asking for tools.
    if not _tool_calls_or_raise(response):
        return response

    raise AgentCallError(f"exceeded {max_rounds} tool-call round(s) without a final response")


def _tool_calls_or_raise(response: Response) -> list[FunctionCall]:
    if response.status in HARD_FAILURE_STATUSES:
        raise AgentCallError(f"Foundry agent response had status {response.status!r}")
    return [item for item in response.output if item.type == "function_call"]
