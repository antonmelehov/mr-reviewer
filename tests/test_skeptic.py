import json
import threading
from concurrent.futures import ThreadPoolExecutor

from src.diff_review import Finding
from src.pr_memory import ContinuityVerdict, TrackedFinding
from src.skeptic import VerifiedFinding, review_and_remember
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


def _tracked(id="t1", filename="a.py", category="bug", line=1, severity="high", message="old", confidence="high"):
    return TrackedFinding(
        id=id, file=filename, category=category, severity=severity, message=message, line=line, confidence=confidence
    )


def _payload(verdicts=None, continuity=None):
    return {"verdicts": verdicts or [], "continuity": continuity or []}


def _review(client, new_findings=(), prior_findings=(), repo=None, **kwargs):
    repo = repo or FakeRepository()
    return review_and_remember(client, list(new_findings), list(prior_findings), repo, ref="headsha", **kwargs)


def test_review_confirms_a_single_new_finding():
    finding = _finding()
    client = FakeOpenAIClient(
        {"a.py": [_payload(verdicts=[{"index": 0, "confirmed": True, "confidence": "high", "reasoning": "yep"}])]}
    )
    repo = FakeRepository(contents={"a.py": FakeContentFile(b"full content")}, tree=["a.py"])

    result = _review(client, new_findings=[finding], repo=repo)

    assert result.new_verdicts == [VerifiedFinding(finding=finding, confirmed=True, confidence="high", reasoning="yep")]
    assert result.continuity_verdicts == []


def test_review_batches_multiple_new_findings_in_one_file_into_one_call():
    f1 = _finding(line=1, message="first")
    f2 = _finding(line=5, message="second")
    client = FakeOpenAIClient(
        {
            "a.py": [
                _payload(
                    verdicts=[
                        {"index": 1, "confirmed": True, "confidence": "medium", "reasoning": "second ok"},
                        {"index": 0, "confirmed": False, "confidence": None, "reasoning": "first wrong"},
                    ]
                )
            ]
        }
    )
    repo = FakeRepository(contents={"a.py": FakeContentFile(b"full content")}, tree=["a.py"])

    result = _review(client, new_findings=[f1, f2], repo=repo)

    assert len(client.responses.inputs) == 1
    assert result.new_verdicts == [
        VerifiedFinding(finding=f1, confirmed=False, confidence=None, reasoning="first wrong"),
        VerifiedFinding(finding=f2, confirmed=True, confidence="medium", reasoning="second ok"),
    ]


def test_review_reports_a_disproved_finding_without_dropping_it():
    finding = _finding()
    client = FakeOpenAIClient(
        {"a.py": [_payload(verdicts=[{"index": 0, "confirmed": False, "confidence": None, "reasoning": "nope"}])]}
    )
    repo = FakeRepository(contents={"a.py": FakeContentFile(b"content")}, tree=["a.py"])

    result = _review(client, new_findings=[finding], repo=repo)

    assert result.new_verdicts == [VerifiedFinding(finding=finding, confirmed=False, confidence=None, reasoning="nope")]


def test_review_prompt_includes_the_repo_file_listing():
    finding = _finding()
    client = FakeOpenAIClient(
        {"a.py": [_payload(verdicts=[{"index": 0, "confirmed": True, "confidence": "high", "reasoning": "ok"}])]}
    )
    repo = FakeRepository(contents={"a.py": FakeContentFile(b"content")}, tree=["a.py", "tests/test_a.py"])

    _review(client, new_findings=[finding], repo=repo)

    assert "tests/test_a.py" in client.responses.inputs[0]


def test_review_agent_error_marks_new_findings_unverified():
    finding = _finding()
    client = FakeOpenAIClient({"a.py": [TimeoutError("boom")]})
    repo = FakeRepository(contents={"a.py": FakeContentFile(b"content")}, tree=["a.py"])

    result = _review(client, new_findings=[finding], repo=repo)

    assert result.new_verdicts == [VerifiedFinding(finding=finding, confirmed=None, confidence=None, reasoning=None)]


def test_review_content_fetch_error_marks_new_findings_unverified():
    finding = _finding()
    client = FakeOpenAIClient({"a.py": []})
    repo = FakeRepository(missing_paths={"a.py"})

    result = _review(client, new_findings=[finding], repo=repo)

    assert result.new_verdicts == [VerifiedFinding(finding=finding, confirmed=None, confidence=None, reasoning=None)]


def test_review_repairs_malformed_response():
    finding = _finding()
    good_payload = _payload(verdicts=[{"index": 0, "confirmed": True, "confidence": "high", "reasoning": "ok"}])
    client = FakeOpenAIClient({"a.py": ["not json", good_payload]})
    repo = FakeRepository(contents={"a.py": FakeContentFile(b"content")}, tree=["a.py"])

    result = _review(client, new_findings=[finding], repo=repo)

    assert result.new_verdicts == [VerifiedFinding(finding=finding, confirmed=True, confidence="high", reasoning="ok")]
    assert len(client.responses.inputs) == 2
    assert "not json" in client.responses.inputs[1]


def test_review_index_mismatch_is_treated_as_malformed_and_repaired():
    finding = _finding()
    bad_payload = _payload(verdicts=[{"index": 1, "confirmed": True, "confidence": "high", "reasoning": "wrong index"}])
    good_payload = _payload(verdicts=[{"index": 0, "confirmed": True, "confidence": "high", "reasoning": "ok"}])
    client = FakeOpenAIClient({"a.py": [bad_payload, good_payload]})
    repo = FakeRepository(contents={"a.py": FakeContentFile(b"content")}, tree=["a.py"])

    result = _review(client, new_findings=[finding], repo=repo)

    assert result.new_verdicts == [VerifiedFinding(finding=finding, confirmed=True, confidence="high", reasoning="ok")]
    assert len(client.responses.inputs) == 2


def test_review_unverified_after_repair_still_fails():
    finding = _finding()
    client = FakeOpenAIClient({"a.py": ["not json", "still not json"]})
    repo = FakeRepository(contents={"a.py": FakeContentFile(b"content")}, tree=["a.py"])

    result = _review(client, new_findings=[finding], repo=repo)

    assert result.new_verdicts == [VerifiedFinding(finding=finding, confirmed=None, confidence=None, reasoning=None)]


def test_review_preserves_original_order_across_files():
    f_a = _finding(filename="a.py")
    f_b = _finding(filename="b.py")
    client = FakeOpenAIClient(
        {
            "a.py": [_payload(verdicts=[{"index": 0, "confirmed": True, "confidence": "high", "reasoning": "a ok"}])],
            "b.py": [_payload(verdicts=[{"index": 0, "confirmed": True, "confidence": "low", "reasoning": "b ok"}])],
        }
    )
    repo = FakeRepository(
        contents={"a.py": FakeContentFile(b"a content"), "b.py": FakeContentFile(b"b content")},
        tree=["a.py", "b.py"],
    )

    result = _review(client, new_findings=[f_a, f_b], repo=repo)

    assert [v.finding.file for v in result.new_verdicts] == ["a.py", "b.py"]


def test_review_runs_files_concurrently_with_a_real_thread_pool():
    """Both files' calls must rendezvous at the barrier, proving they run in overlapping threads."""

    call_started = threading.Barrier(2, timeout=5)

    class BlockingResponses:
        def create(self, input, previous_response_id=None):
            call_started.wait(timeout=5)
            return FakeResponse(
                json.dumps(_payload(verdicts=[{"index": 0, "confirmed": True, "confidence": "high", "reasoning": "ok"}]))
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
        result = review_and_remember(client, [f_a, f_b], [], repo, ref="headsha", executor=executor)

    assert len(result.new_verdicts) == 2
    assert all(v.confirmed is True for v in result.new_verdicts)


# --- continuity (memory) tests ---


def test_review_checks_continuity_of_a_prior_finding_with_no_new_candidates():
    tracked = _tracked(id="t1", filename="a.py")
    client = FakeOpenAIClient(
        {"a.py": [_payload(continuity=[{"id": "t1", "still_present": True, "confidence": "medium", "line": 7, "reasoning": "still here"}])]}
    )
    repo = FakeRepository(contents={"a.py": FakeContentFile(b"content")}, tree=["a.py"])

    result = _review(client, prior_findings=[tracked], repo=repo)

    assert result.new_verdicts == []
    assert len(result.continuity_verdicts) == 1
    verdict = result.continuity_verdicts[0]
    assert verdict.persisted == tracked
    assert verdict.still_present is True
    assert verdict.confidence == "medium"
    assert verdict.line == 7


def test_review_combines_new_candidates_and_continuity_in_one_call_per_file():
    finding = _finding(filename="a.py", line=10, message="new bug")
    tracked = _tracked(id="t1", filename="a.py", line=1)
    client = FakeOpenAIClient(
        {
            "a.py": [
                _payload(
                    verdicts=[{"index": 0, "confirmed": True, "confidence": "high", "reasoning": "new one real"}],
                    continuity=[{"id": "t1", "still_present": False, "confidence": None, "line": None, "reasoning": "fixed"}],
                )
            ]
        }
    )
    repo = FakeRepository(contents={"a.py": FakeContentFile(b"content")}, tree=["a.py"])

    result = _review(client, new_findings=[finding], prior_findings=[tracked], repo=repo)

    assert len(client.responses.inputs) == 1
    assert result.new_verdicts == [VerifiedFinding(finding=finding, confirmed=True, confidence="high", reasoning="new one real")]
    assert result.continuity_verdicts[0].still_present is False


def test_review_continuity_resolved_finding():
    tracked = _tracked(id="t1")
    client = FakeOpenAIClient(
        {"a.py": [_payload(continuity=[{"id": "t1", "still_present": False, "confidence": None, "line": None, "reasoning": "fixed"}])]}
    )
    repo = FakeRepository(contents={"a.py": FakeContentFile(b"content")}, tree=["a.py"])

    result = _review(client, prior_findings=[tracked], repo=repo)

    assert result.continuity_verdicts[0].still_present is False
    assert result.continuity_verdicts[0].confidence is None


def test_review_continuity_matched_by_id_not_position():
    t1 = _tracked(id="t1", line=1)
    t2 = _tracked(id="t2", line=2)
    client = FakeOpenAIClient(
        {
            "a.py": [
                _payload(
                    continuity=[
                        {"id": "t2", "still_present": True, "confidence": "low", "line": 20, "reasoning": "second"},
                        {"id": "t1", "still_present": False, "confidence": None, "line": None, "reasoning": "first gone"},
                    ]
                )
            ]
        }
    )
    repo = FakeRepository(contents={"a.py": FakeContentFile(b"content")}, tree=["a.py"])

    result = _review(client, prior_findings=[t1, t2], repo=repo)

    by_id = {v.persisted.id: v for v in result.continuity_verdicts}
    assert by_id["t1"].still_present is False
    assert by_id["t2"].still_present is True
    assert by_id["t2"].line == 20


def test_review_continuity_id_mismatch_is_treated_as_malformed_and_repaired():
    tracked = _tracked(id="t1")
    bad_payload = _payload(continuity=[{"id": "wrong-id", "still_present": True, "confidence": "high", "line": 1, "reasoning": "x"}])
    good_payload = _payload(continuity=[{"id": "t1", "still_present": True, "confidence": "high", "line": 1, "reasoning": "ok"}])
    client = FakeOpenAIClient({"a.py": [bad_payload, good_payload]})
    repo = FakeRepository(contents={"a.py": FakeContentFile(b"content")}, tree=["a.py"])

    result = _review(client, prior_findings=[tracked], repo=repo)

    assert result.continuity_verdicts[0].still_present is True
    assert len(client.responses.inputs) == 2


def test_review_continuity_check_failure_marks_still_present_as_unknown():
    tracked = _tracked(id="t1")
    client = FakeOpenAIClient({"a.py": [TimeoutError("boom")]})
    repo = FakeRepository(contents={"a.py": FakeContentFile(b"content")}, tree=["a.py"])

    result = _review(client, prior_findings=[tracked], repo=repo)

    assert result.continuity_verdicts == [
        ContinuityVerdict(persisted=tracked, still_present=None, confidence=None, line=None, reasoning=None)
    ]


def test_review_with_nothing_at_all_makes_no_calls():
    client = FakeOpenAIClient({})
    repo = FakeRepository()

    result = _review(client, repo=repo)

    assert result.new_verdicts == []
    assert result.continuity_verdicts == []
    assert client.responses.inputs == []
