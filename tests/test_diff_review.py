import json
import threading
from concurrent.futures import ThreadPoolExecutor

from src.diff_review import FileFailure, Finding, review_files
from src.trigger import FilePatch


class FakeResponse:
    def __init__(self, output_text):
        self.output_text = output_text


class FakeFuture:
    """A synchronous stand-in for concurrent.futures.Future, for deterministic tests."""

    def __init__(self, fn, *args):
        try:
            self._result = fn(*args)
            self._exc = None
        except Exception as exc:
            self._result = None
            self._exc = exc

    def result(self):
        if self._exc is not None:
            raise self._exc
        return self._result


class FakeExecutor:
    """Runs submitted work immediately and synchronously, in submission order."""

    def submit(self, fn, *args):
        return FakeFuture(fn, *args)

    def shutdown(self):
        pass


class FakeResponses:
    """Dispatches responses/errors per call, keyed by which file's content appears in the input.

    `scripts` maps a filename to a list of outputs-or-exceptions consumed in order for calls
    whose input contains that filename. Each entry is either a JSON-serializable dict payload
    (producing a FakeResponse), a raw string (used verbatim as output_text), or an Exception
    instance (raised).
    """

    def __init__(self, scripts):
        self._scripts = {name: list(script) for name, script in scripts.items()}
        self.inputs = []

    def create(self, input):
        self.inputs.append(input)
        for filename, script in self._scripts.items():
            if f'"{filename}"' in input:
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


def _file(filename, patch="@@ -1 +1 @@\n-old\n+new"):
    return FilePatch(filename=filename, patch=patch)


def test_review_files_returns_findings_for_a_single_file():
    client = FakeOpenAIClient(
        {
            "a.py": [
                {
                    "findings": [
                        {"category": "bug", "file": "a.py", "line": 2, "severity": "high", "message": "boom"},
                        {
                            "category": "missing_test",
                            "file": "a.py",
                            "line": None,
                            "severity": "medium",
                            "message": "no tests",
                        },
                    ]
                }
            ]
        }
    )

    result = review_files(client, [_file("a.py")], executor=FakeExecutor())

    assert result.findings == [
        Finding(category="bug", file="a.py", line=2, severity="high", message="boom"),
        Finding(category="missing_test", file="a.py", line=None, severity="medium", message="no tests"),
    ]
    assert result.failed_files == []


def test_review_files_clean_file_returns_no_findings():
    client = FakeOpenAIClient({"a.py": [{"findings": []}]})

    result = review_files(client, [_file("a.py")], executor=FakeExecutor())

    assert result.findings == []
    assert result.failed_files == []


def test_review_files_sends_one_call_per_file_with_that_files_own_diff():
    client = FakeOpenAIClient({"a.py": [{"findings": []}], "b.py": [{"findings": []}]})

    review_files(client, [_file("a.py", patch="patch-a"), _file("b.py", patch="patch-b")], executor=FakeExecutor())

    assert len(client.responses.inputs) == 2
    a_input = next(i for i in client.responses.inputs if '"a.py"' in i)
    b_input = next(i for i in client.responses.inputs if '"b.py"' in i)
    assert "patch-a" in a_input
    assert "b.py" not in a_input.split("Diff:")[1]
    assert "patch-b" in b_input
    assert "a.py" not in b_input.split("Diff:")[1]


def test_review_files_merges_results_in_original_file_order():
    client = FakeOpenAIClient(
        {
            "a.py": [{"findings": [{"category": "bug", "file": "a.py", "line": 1, "severity": "high", "message": "a"}]}],
            "b.py": [{"findings": [{"category": "style", "file": "b.py", "line": 1, "severity": "low", "message": "b"}]}],
        }
    )

    result = review_files(client, [_file("a.py"), _file("b.py")], executor=FakeExecutor())

    assert [finding.file for finding in result.findings] == ["a.py", "b.py"]


def test_review_files_drops_findings_outside_their_own_file():
    payload = {
        "findings": [
            {"category": "bug", "file": "a.py", "line": 2, "severity": "high", "message": "real finding"},
            {"category": "bug", "file": "b.py", "line": 1, "severity": "high", "message": "out of scope"},
        ]
    }
    client = FakeOpenAIClient({"a.py": [payload]})

    result = review_files(client, [_file("a.py")], executor=FakeExecutor())

    assert result.findings == [Finding(category="bug", file="a.py", line=2, severity="high", message="real finding")]


def test_review_files_one_file_fails_others_succeed():
    client = FakeOpenAIClient(
        {
            "a.py": [{"findings": [{"category": "bug", "file": "a.py", "line": 1, "severity": "high", "message": "ok"}]}],
            "b.py": [TimeoutError("agent timed out")],
        }
    )

    result = review_files(client, [_file("a.py"), _file("b.py")], executor=FakeExecutor())

    assert result.findings == [Finding(category="bug", file="a.py", line=1, severity="high", message="ok")]
    assert result.failed_files == [FileFailure(filename="b.py", error="Foundry agent call failed: agent timed out")]


def test_review_files_all_files_fail():
    client = FakeOpenAIClient({"a.py": [TimeoutError("boom")], "b.py": [TimeoutError("boom")]})

    result = review_files(client, [_file("a.py"), _file("b.py")], executor=FakeExecutor())

    assert result.findings == []
    assert {f.filename for f in result.failed_files} == {"a.py", "b.py"}


def test_review_files_repairs_malformed_first_response():
    good_payload = {"findings": [{"category": "bug", "file": "a.py", "line": 2, "severity": "high", "message": "boom"}]}
    client = FakeOpenAIClient({"a.py": ["not json", good_payload]})

    result = review_files(client, [_file("a.py")], executor=FakeExecutor())

    assert result.findings == [Finding(category="bug", file="a.py", line=2, severity="high", message="boom")]
    assert result.failed_files == []
    a_inputs = [i for i in client.responses.inputs if '"a.py"' in i]
    assert len(a_inputs) == 2
    assert "not json" in a_inputs[1]


def test_review_files_reports_failure_when_repair_response_also_malformed():
    client = FakeOpenAIClient({"a.py": ["not json", "still not json"]})

    result = review_files(client, [_file("a.py")], executor=FakeExecutor())

    assert result.findings == []
    assert len(result.failed_files) == 1
    assert result.failed_files[0].filename == "a.py"


def test_review_files_runs_calls_concurrently_with_a_real_thread_pool():
    """Both files' calls must rendezvous at the barrier, proving they run in overlapping threads
    rather than one call completing before the next one starts."""

    call_started = threading.Barrier(2, timeout=5)

    class BlockingResponses:
        def create(self, input):
            call_started.wait(timeout=5)
            return FakeResponse(json.dumps({"findings": []}))

    class BlockingClient:
        def __init__(self):
            self.responses = BlockingResponses()

    client = BlockingClient()
    files = [_file("a.py"), _file("b.py")]

    with ThreadPoolExecutor(max_workers=2) as executor:
        result = review_files(client, files, executor=executor)

    assert result.findings == []
    assert result.failed_files == []
