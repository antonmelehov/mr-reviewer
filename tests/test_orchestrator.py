import json

import src.orchestrator as orchestrator_module
from src.diff_review import Finding
from src.orchestrator import run_review
from src.trigger import FilePatch


class FakeResponse:
    def __init__(self, output_text):
        self.output_text = output_text
        self.output = []
        self.status = "completed"
        self.id = "resp-1"


class FakeResponses:
    """Dispatches responses keyed by which file's content appears in the input."""

    def __init__(self, scripts):
        self._scripts = {name: list(script) for name, script in scripts.items()}

    def create(self, input, previous_response_id=None):
        for filename, script in self._scripts.items():
            if f'"{filename}"' in input:
                entry = script.pop(0)
                if isinstance(entry, Exception):
                    raise entry
                return FakeResponse(json.dumps(entry))
        raise AssertionError(f"no script matched input: {input!r}")


class FakeOpenAIClient:
    def __init__(self, scripts):
        self.responses = FakeResponses(scripts)


class FakeHead:
    sha = "headsha"


class FakePullRequest:
    head = FakeHead()


class FakeRepository:
    def get_contents(self, path, ref):
        raise AssertionError("not expected to be called in these tests")

    def get_git_tree(self, sha, recursive=False):
        raise AssertionError("not expected to be called in these tests")


def _file(filename):
    return FilePatch(filename=filename, patch="@@ -1 +1 @@\n-old\n+new")


def _patch_post_functions(monkeypatch):
    posted = {"findings": None, "failed_files": None, "error_message": None}

    def fake_post_success(pr, findings, failed_files=None):
        posted["findings"] = findings
        posted["failed_files"] = failed_files

    def fake_post_failure(pr, error_message):
        posted["error_message"] = error_message

    monkeypatch.setattr(orchestrator_module, "post_success", fake_post_success)
    monkeypatch.setattr(orchestrator_module, "post_failure", fake_post_failure)
    return posted


def test_run_review_posts_findings_on_success(monkeypatch):
    posted = _patch_post_functions(monkeypatch)
    client = FakeOpenAIClient(
        {"a.py": [{"findings": [{"category": "bug", "file": "a.py", "line": 1, "severity": "high", "message": "x"}]}]}
    )

    run_review(pr=FakePullRequest(), openai_client=client, files=[_file("a.py")], repo=FakeRepository())

    assert posted["error_message"] is None
    assert posted["findings"] == [Finding(category="bug", file="a.py", line=1, severity="high", message="x")]
    assert posted["failed_files"] == []


def test_run_review_posts_partial_result_when_some_files_fail(monkeypatch):
    posted = _patch_post_functions(monkeypatch)
    client = FakeOpenAIClient(
        {
            "a.py": [{"findings": [{"category": "bug", "file": "a.py", "line": 1, "severity": "high", "message": "x"}]}],
            "b.py": [TimeoutError("boom")],
        }
    )

    run_review(
        pr=FakePullRequest(),
        openai_client=client,
        files=[_file("a.py"), _file("b.py")],
        repo=FakeRepository(),
    )

    assert posted["error_message"] is None
    assert posted["findings"] == [Finding(category="bug", file="a.py", line=1, severity="high", message="x")]
    assert [f.filename for f in posted["failed_files"]] == ["b.py"]


def test_run_review_posts_error_message_when_all_files_fail(monkeypatch):
    posted = _patch_post_functions(monkeypatch)
    client = FakeOpenAIClient({"a.py": [TimeoutError("boom")]})

    run_review(pr=FakePullRequest(), openai_client=client, files=[_file("a.py")], repo=FakeRepository())

    assert posted["findings"] is None
    assert posted["error_message"] is not None


def test_run_review_with_no_files_posts_an_empty_success(monkeypatch):
    posted = _patch_post_functions(monkeypatch)
    client = FakeOpenAIClient({})

    run_review(pr=FakePullRequest(), openai_client=client, files=[], repo=FakeRepository())

    assert posted["error_message"] is None
    assert posted["findings"] == []
    assert posted["failed_files"] == []
