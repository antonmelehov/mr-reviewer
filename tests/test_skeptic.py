import json
import threading
from concurrent.futures import ThreadPoolExecutor

from src.diff_review import Finding
from src.skeptic import VerifiedFinding, verify_findings
from tests.fakes import FakeContentFile, FakeRepository


class FakeResponse:
    def __init__(self, output_text):
        self.output_text = output_text


class FakeResponses:
    """Dispatches responses/errors per call, keyed by which file's content appears in the input
    (every skeptic call is scoped to one file, tagged "File: {filename}").

    `scripts` maps a filename to a list of outputs-or-exceptions consumed in order. Each entry is
    either a dict payload (-> json-encoded output_text), a raw string (-> output_text verbatim),
    or an Exception (raised).
    """

    def __init__(self, scripts):
        self._scripts = {name: list(script) for name, script in scripts.items()}
        self.inputs = []

    def create(self, input, previous_response_id=None):
        self.inputs.append(input)
        for filename, script in self._scripts.items():
            if f"File: {filename}" in input:
                entry = script.pop(0)
                if isinstance(entry, Exception):
                    raise entry
                if isinstance(entry, dict):
                    return FakeResponse(json.dumps(entry))
                return FakeResponse(entry)
        raise AssertionError(f"no script matched input: {input!r}")


class FakeOpenAIClient:
    def __init__(self, scripts):
        self.responses = FakeResponses(scripts)


def _finding(filename="a.py", category="bug", line=1, severity="high", message="x"):
    return Finding(category=category, file=filename, line=line, severity=severity, message=message)


def _verdict_payload(verdicts):
    return {"verdicts": verdicts}


def test_verify_findings_confirms_a_single_finding():
    finding = _finding()
    client = FakeOpenAIClient(
        {"a.py": [_verdict_payload([{"index": 0, "confirmed": True, "confidence": "high", "reasoning": "yep"}])]}
    )
    repo = FakeRepository(contents={"a.py": FakeContentFile(b"full content")}, tree=["a.py"])

    result = verify_findings(client, [finding], repo, ref="headsha")

    assert result == [VerifiedFinding(finding=finding, confirmed=True, confidence="high", reasoning="yep")]


def test_verify_findings_batches_multiple_findings_in_one_file_into_one_call():
    f1 = _finding(line=1, message="first")
    f2 = _finding(line=5, message="second")
    client = FakeOpenAIClient(
        {
            "a.py": [
                _verdict_payload(
                    [
                        {"index": 1, "confirmed": True, "confidence": "medium", "reasoning": "second ok"},
                        {"index": 0, "confirmed": False, "confidence": None, "reasoning": "first wrong"},
                    ]
                )
            ]
        }
    )
    repo = FakeRepository(contents={"a.py": FakeContentFile(b"full content")}, tree=["a.py"])

    result = verify_findings(client, [f1, f2], repo, ref="headsha")

    assert len(client.responses.inputs) == 1
    assert result == [
        VerifiedFinding(finding=f1, confirmed=False, confidence=None, reasoning="first wrong"),
        VerifiedFinding(finding=f2, confirmed=True, confidence="medium", reasoning="second ok"),
    ]


def test_verify_findings_reports_a_disproved_finding_without_dropping_it():
    finding = _finding()
    client = FakeOpenAIClient(
        {"a.py": [_verdict_payload([{"index": 0, "confirmed": False, "confidence": None, "reasoning": "nope"}])]}
    )
    repo = FakeRepository(contents={"a.py": FakeContentFile(b"content")}, tree=["a.py"])

    result = verify_findings(client, [finding], repo, ref="headsha")

    assert result == [VerifiedFinding(finding=finding, confirmed=False, confidence=None, reasoning="nope")]


def test_verify_findings_prompt_includes_the_repo_file_listing():
    finding = _finding()
    client = FakeOpenAIClient(
        {"a.py": [_verdict_payload([{"index": 0, "confirmed": True, "confidence": "high", "reasoning": "ok"}])]}
    )
    repo = FakeRepository(contents={"a.py": FakeContentFile(b"content")}, tree=["a.py", "tests/test_a.py"])

    verify_findings(client, [finding], repo, ref="headsha")

    assert "tests/test_a.py" in client.responses.inputs[0]


def test_verify_findings_agent_error_marks_the_files_findings_unverified():
    finding = _finding()
    client = FakeOpenAIClient({"a.py": [TimeoutError("boom")]})
    repo = FakeRepository(contents={"a.py": FakeContentFile(b"content")}, tree=["a.py"])

    result = verify_findings(client, [finding], repo, ref="headsha")

    assert result == [VerifiedFinding(finding=finding, confirmed=None, confidence=None, reasoning=None)]


def test_verify_findings_content_fetch_error_marks_the_files_findings_unverified():
    finding = _finding()
    client = FakeOpenAIClient({"a.py": []})
    repo = FakeRepository(missing_paths={"a.py"})

    result = verify_findings(client, [finding], repo, ref="headsha")

    assert result == [VerifiedFinding(finding=finding, confirmed=None, confidence=None, reasoning=None)]


def test_verify_findings_repairs_malformed_verdict_response():
    finding = _finding()
    good_payload = _verdict_payload([{"index": 0, "confirmed": True, "confidence": "high", "reasoning": "ok"}])
    client = FakeOpenAIClient({"a.py": ["not json", good_payload]})
    repo = FakeRepository(contents={"a.py": FakeContentFile(b"content")}, tree=["a.py"])

    result = verify_findings(client, [finding], repo, ref="headsha")

    assert result == [VerifiedFinding(finding=finding, confirmed=True, confidence="high", reasoning="ok")]
    assert len(client.responses.inputs) == 2
    assert "not json" in client.responses.inputs[1]


def test_verify_findings_index_mismatch_is_treated_as_malformed_and_repaired():
    finding = _finding()
    bad_payload = _verdict_payload(
        [{"index": 1, "confirmed": True, "confidence": "high", "reasoning": "wrong index"}]
    )
    good_payload = _verdict_payload([{"index": 0, "confirmed": True, "confidence": "high", "reasoning": "ok"}])
    client = FakeOpenAIClient({"a.py": [bad_payload, good_payload]})
    repo = FakeRepository(contents={"a.py": FakeContentFile(b"content")}, tree=["a.py"])

    result = verify_findings(client, [finding], repo, ref="headsha")

    assert result == [VerifiedFinding(finding=finding, confirmed=True, confidence="high", reasoning="ok")]
    assert len(client.responses.inputs) == 2


def test_verify_findings_unverified_after_repair_still_fails():
    finding = _finding()
    client = FakeOpenAIClient({"a.py": ["not json", "still not json"]})
    repo = FakeRepository(contents={"a.py": FakeContentFile(b"content")}, tree=["a.py"])

    result = verify_findings(client, [finding], repo, ref="headsha")

    assert result == [VerifiedFinding(finding=finding, confirmed=None, confidence=None, reasoning=None)]


def test_verify_findings_preserves_original_order_across_files():
    f_a = _finding(filename="a.py")
    f_b = _finding(filename="b.py")
    client = FakeOpenAIClient(
        {
            "a.py": [_verdict_payload([{"index": 0, "confirmed": True, "confidence": "high", "reasoning": "a ok"}])],
            "b.py": [_verdict_payload([{"index": 0, "confirmed": True, "confidence": "low", "reasoning": "b ok"}])],
        }
    )
    repo = FakeRepository(
        contents={"a.py": FakeContentFile(b"a content"), "b.py": FakeContentFile(b"b content")},
        tree=["a.py", "b.py"],
    )

    result = verify_findings(client, [f_a, f_b], repo, ref="headsha")

    assert [vf.finding.file for vf in result] == ["a.py", "b.py"]


def test_verify_findings_runs_files_concurrently_with_a_real_thread_pool():
    """Both files' calls must rendezvous at the barrier, proving they run in overlapping threads."""

    call_started = threading.Barrier(2, timeout=5)

    class BlockingResponses:
        def create(self, input, previous_response_id=None):
            call_started.wait(timeout=5)
            return FakeResponse(
                json.dumps(
                    _verdict_payload([{"index": 0, "confirmed": True, "confidence": "high", "reasoning": "ok"}])
                )
            )

    class BlockingClient:
        def __init__(self):
            self.responses = BlockingResponses()

    client = BlockingClient()
    f_a = _finding(filename="a.py")
    f_b = _finding(filename="b.py")
    repo = FakeRepository(
        contents={"a.py": FakeContentFile(b"a content"), "b.py": FakeContentFile(b"b content")},
        tree=["a.py", "b.py"],
    )

    with ThreadPoolExecutor(max_workers=2) as executor:
        result = verify_findings(client, [f_a, f_b], repo, ref="headsha", executor=executor)

    assert len(result) == 2
    assert all(vf.confirmed is True for vf in result)
