import pytest

from src.foundry_agent import AgentCallError, call_with_repair


class FakeResponse:
    def __init__(self, output_text):
        self.output_text = output_text


def test_call_with_repair_returns_parsed_result_on_first_try():
    calls = []

    def get_response(inp):
        calls.append(inp)
        return FakeResponse("good output")

    result = call_with_repair(get_response, "the input", parse=lambda text: text.upper(), label="test")

    assert result == "GOOD OUTPUT"
    assert calls == ["the input"]


def test_call_with_repair_retries_once_after_a_parse_failure():
    calls = []
    outputs = iter(["bad output", "good output"])

    def get_response(inp):
        calls.append(inp)
        return FakeResponse(next(outputs))

    def parse(text):
        if text != "good output":
            raise AgentCallError(f"could not parse: {text!r}")
        return text.upper()

    result = call_with_repair(get_response, "the input", parse=parse, label="test")

    assert result == "GOOD OUTPUT"
    assert len(calls) == 2
    assert "bad output" in calls[1]
    assert "the input" in calls[1]


def test_call_with_repair_raises_if_repair_also_fails_to_parse():
    def get_response(inp):
        return FakeResponse("still bad")

    def parse(text):
        raise AgentCallError(f"could not parse: {text!r}")

    with pytest.raises(AgentCallError):
        call_with_repair(get_response, "the input", parse=parse, label="test")
