import json
import threading
from concurrent.futures import ThreadPoolExecutor

from src.diff_review import MAX_TOOL_ROUNDS, FileFailure, Finding, review_files
from src.trigger import FilePatch
from tests.fakes import NeverCalledRepository


class FakeFunctionCall:
    def __init__(self, call_id, name, arguments):
        self.type = "function_call"
        self.call_id = call_id
        self.name = name
        self.arguments = json.dumps(arguments)


class FakeResponse:
    def __init__(self, output_text="", output=None, status="completed", id="resp-1"):
        self.output_text = output_text
        self.output = output or []
        self.status = status
        self.id = id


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
    """Dispatches responses/errors per call, keyed by which file's content appears in the input
    (for an initial/repair call) or always from a fixed script (for tool-call follow-ups, where
    `input` is a list of function_call_output items rather than the per-file prompt string).

    `scripts` maps a filename to a list of outputs-or-exceptions consumed in order for calls
    whose `input` is a string containing that filename. Each entry is either a plain string
    (-> FakeResponse(output_text=...)), a dict {"output": [...], "status": ...} (-> a response
    carrying function_call items), an Exception (raised), or a FakeResponse (used directly).

    `follow_ups` is an optional list consumed in order for calls where `input` is a list
    (i.e. tool-call follow-up calls using previous_response_id).
    """

    def __init__(self, scripts, follow_ups=None):
        self._scripts = {name: list(script) for name, script in scripts.items()}
        self._follow_ups = list(follow_ups) if follow_ups is not None else []
        self.inputs = []
        self.previous_response_ids = []

    def create(self, input, previous_response_id=None):
        self.inputs.append(input)
        self.previous_response_ids.append(previous_response_id)

        if isinstance(input, list):
            entry = self._follow_ups.pop(0)
        else:
            entry = None
            for filename, script in self._scripts.items():
                if f'"{filename}"' in input:
                    entry = script.pop(0)
                    break
            if entry is None:
                raise AssertionError(f"no script matched input: {input!r}")

        return _to_response(entry)


def _to_response(entry):
    if isinstance(entry, Exception):
        raise entry
    if isinstance(entry, FakeResponse):
        return entry
    if isinstance(entry, dict):
        return FakeResponse(output=entry.get("output", []), status=entry.get("status", "completed"))
    return FakeResponse(output_text=entry)


def _findings_response(payload):
    return FakeResponse(output_text=json.dumps(payload))


class FakeOpenAIClient:
    def __init__(self, scripts, follow_ups=None):
        self.responses = FakeResponses(scripts, follow_ups=follow_ups)


def _file(filename, patch="@@ -1 +1 @@\n-old\n+new"):
    return FilePatch(filename=filename, patch=patch)


def _review(client, files, repo=None, **kwargs):
    return review_files(
        client, files, repo or NeverCalledRepository(), ref="headsha", executor=FakeExecutor(), **kwargs
    )


def test_review_files_returns_findings_for_a_single_file():
    client = FakeOpenAIClient(
        {
            "a.py": [
                _findings_response(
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
                )
            ]
        }
    )

    result = _review(client, [_file("a.py")])

    assert result.findings == [
        Finding(category="bug", file="a.py", line=2, severity="high", message="boom"),
        Finding(category="missing_test", file="a.py", line=None, severity="medium", message="no tests"),
    ]
    assert result.failed_files == []


def test_review_files_clean_file_returns_no_findings():
    client = FakeOpenAIClient({"a.py": [_findings_response({"findings": []})]})

    result = _review(client, [_file("a.py")])

    assert result.findings == []
    assert result.failed_files == []


def test_review_files_sends_one_call_per_file_with_that_files_own_diff():
    client = FakeOpenAIClient(
        {"a.py": [_findings_response({"findings": []})], "b.py": [_findings_response({"findings": []})]}
    )

    _review(client, [_file("a.py", patch="patch-a"), _file("b.py", patch="patch-b")])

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
            "a.py": [_findings_response({"findings": [{"category": "bug", "file": "a.py", "line": 1, "severity": "high", "message": "a"}]})],
            "b.py": [_findings_response({"findings": [{"category": "style", "file": "b.py", "line": 1, "severity": "low", "message": "b"}]})],
        }
    )

    result = _review(client, [_file("a.py"), _file("b.py")])

    assert [finding.file for finding in result.findings] == ["a.py", "b.py"]


def test_review_files_drops_findings_outside_their_own_file():
    payload = {
        "findings": [
            {"category": "bug", "file": "a.py", "line": 2, "severity": "high", "message": "real finding"},
            {"category": "bug", "file": "b.py", "line": 1, "severity": "high", "message": "out of scope"},
        ]
    }
    client = FakeOpenAIClient({"a.py": [_findings_response(payload)]})

    result = _review(client, [_file("a.py")])

    assert result.findings == [Finding(category="bug", file="a.py", line=2, severity="high", message="real finding")]


def test_review_files_one_file_fails_others_succeed():
    client = FakeOpenAIClient(
        {
            "a.py": [_findings_response({"findings": [{"category": "bug", "file": "a.py", "line": 1, "severity": "high", "message": "ok"}]})],
            "b.py": [TimeoutError("agent timed out")],
        }
    )

    result = _review(client, [_file("a.py"), _file("b.py")])

    assert result.findings == [Finding(category="bug", file="a.py", line=1, severity="high", message="ok")]
    assert result.failed_files == [FileFailure(filename="b.py", error="Foundry agent call failed: agent timed out")]


def test_review_files_all_files_fail():
    client = FakeOpenAIClient({"a.py": [TimeoutError("boom")], "b.py": [TimeoutError("boom")]})

    result = _review(client, [_file("a.py"), _file("b.py")])

    assert result.findings == []
    assert {f.filename for f in result.failed_files} == {"a.py", "b.py"}


def test_review_files_repairs_malformed_first_response():
    good_payload = {"findings": [{"category": "bug", "file": "a.py", "line": 2, "severity": "high", "message": "boom"}]}
    client = FakeOpenAIClient({"a.py": ["not json", _findings_response(good_payload)]})

    result = _review(client, [_file("a.py")])

    assert result.findings == [Finding(category="bug", file="a.py", line=2, severity="high", message="boom")]
    assert result.failed_files == []
    a_inputs = [i for i in client.responses.inputs if '"a.py"' in i]
    assert len(a_inputs) == 2
    assert "not json" in a_inputs[1]


def test_review_files_reports_failure_when_repair_response_also_malformed():
    client = FakeOpenAIClient({"a.py": ["not json", "still not json"]})

    result = _review(client, [_file("a.py")])

    assert result.findings == []
    assert len(result.failed_files) == 1
    assert result.failed_files[0].filename == "a.py"


def test_review_files_runs_calls_concurrently_with_a_real_thread_pool():
    """Both files' calls must rendezvous at the barrier, proving they run in overlapping threads
    rather than one call completing before the next one starts."""

    call_started = threading.Barrier(2, timeout=5)

    class BlockingResponses:
        def create(self, input, previous_response_id=None):
            call_started.wait(timeout=5)
            return FakeResponse(output_text=json.dumps({"findings": []}))

    class BlockingClient:
        def __init__(self):
            self.responses = BlockingResponses()

    client = BlockingClient()
    files = [_file("a.py"), _file("b.py")]

    with ThreadPoolExecutor(max_workers=2) as executor:
        result = review_files(client, files, NeverCalledRepository(), ref="headsha", executor=executor)

    assert result.findings == []
    assert result.failed_files == []


def test_review_files_executes_a_tool_call_and_feeds_the_result_back():
    class ToolRepository:
        def get_contents(self, path, ref):
            assert path == "a.py"
            assert ref == "headsha"
            return type("ContentFile", (), {"decoded_content": b"full file content"})()

        def get_git_tree(self, sha, recursive=False):
            raise AssertionError("not expected in this test")

    tool_call = FakeFunctionCall("call-1", "get_file_content", {"path": "a.py"})
    final_payload = {"findings": [{"category": "bug", "file": "a.py", "line": 1, "severity": "high", "message": "ok"}]}
    client = FakeOpenAIClient(
        {"a.py": [FakeResponse(output=[tool_call], status="completed", id="resp-1")]},
        follow_ups=[_findings_response(final_payload)],
    )

    result = _review(client, [_file("a.py")], repo=ToolRepository())

    assert result.findings == [Finding(category="bug", file="a.py", line=1, severity="high", message="ok")]
    assert result.failed_files == []

    follow_up_input = client.responses.inputs[1]
    assert follow_up_input == [{"type": "function_call_output", "call_id": "call-1", "output": "full file content"}]
    assert client.responses.previous_response_ids[1] == "resp-1"


def test_review_files_tool_call_error_is_reported_to_the_agent_not_raised():
    class MissingPathRepository:
        def get_contents(self, path, ref):
            from github import GithubException

            raise GithubException(404, message="not found")

        def get_git_tree(self, sha, recursive=False):
            raise AssertionError("not expected in this test")

    tool_call = FakeFunctionCall("call-1", "get_file_content", {"path": "a.py"})
    final_payload = {"findings": []}
    client = FakeOpenAIClient(
        {"a.py": [FakeResponse(output=[tool_call], status="completed", id="resp-1")]},
        follow_ups=[_findings_response(final_payload)],
    )

    result = _review(client, [_file("a.py")], repo=MissingPathRepository())

    assert result.findings == []
    assert result.failed_files == []
    follow_up_input = client.responses.inputs[1]
    assert follow_up_input[0]["call_id"] == "call-1"
    assert "error" in follow_up_input[0]["output"]


def test_review_files_get_file_content_rejects_a_path_other_than_the_file_under_review():
    class ExplodingRepository:
        def get_contents(self, path, ref):
            raise AssertionError(f"should not fetch {path}")

        def get_git_tree(self, sha, recursive=False):
            raise AssertionError("not expected in this test")

    tool_call = FakeFunctionCall("call-1", "get_file_content", {"path": "secrets.env"})
    client = FakeOpenAIClient(
        {"a.py": [FakeResponse(output=[tool_call], status="completed", id="resp-1")]},
        follow_ups=[_findings_response({"findings": []})],
    )

    result = _review(client, [_file("a.py")], repo=ExplodingRepository())

    assert result.failed_files == []
    assert result.findings == []
    assert "limited to the file under review" in client.responses.inputs[1][0]["output"]


def test_review_files_exceeding_tool_round_cap_becomes_a_file_failure():
    def always_another_tool_call(index):
        return FakeResponse(
            output=[FakeFunctionCall(f"call-{index}", "list_repo_files", {})],
            status="completed",
            id=f"resp-{index}",
        )

    client = FakeOpenAIClient(
        {"a.py": [always_another_tool_call(0)]},
        follow_ups=[always_another_tool_call(i) for i in range(1, MAX_TOOL_ROUNDS + 1)],
    )

    class EmptyTreeRepository:
        def get_contents(self, path, ref):
            raise AssertionError("not expected in this test")

        def get_git_tree(self, sha, recursive=False):
            return type("Tree", (), {"tree": []})()

    result = _review(client, [_file("a.py")], repo=EmptyTreeRepository())

    assert result.findings == []
    assert len(result.failed_files) == 1
    assert result.failed_files[0].filename == "a.py"


def test_review_files_final_answer_after_exactly_max_tool_rounds_is_kept():
    def tool_call(index):
        return FakeResponse(
            output=[FakeFunctionCall(f"call-{index}", "list_repo_files", {})],
            status="completed",
            id=f"resp-{index}",
        )

    final_payload = {"findings": [{"category": "bug", "file": "a.py", "line": 1, "severity": "high", "message": "ok"}]}
    client = FakeOpenAIClient(
        {"a.py": [tool_call(0)]},
        follow_ups=[tool_call(i) for i in range(1, MAX_TOOL_ROUNDS)] + [_findings_response(final_payload)],
    )

    class EmptyTreeRepository:
        def get_contents(self, path, ref):
            raise AssertionError("not expected in this test")

        def get_git_tree(self, sha, recursive=False):
            return type("Tree", (), {"tree": []})()

    result = _review(client, [_file("a.py")], repo=EmptyTreeRepository())

    assert result.failed_files == []
    assert result.findings == [Finding(category="bug", file="a.py", line=1, severity="high", message="ok")]


def test_review_files_hard_failure_status_becomes_a_file_failure():
    client = FakeOpenAIClient({"a.py": [FakeResponse(status="failed")]})

    result = _review(client, [_file("a.py")])

    assert result.findings == []
    assert len(result.failed_files) == 1
    assert result.failed_files[0].filename == "a.py"
