import json

import src.orchestrator as orchestrator_module
from src.diff_review import Finding
from src.orchestrator import run_review
from src.skeptic import VerifiedFinding
from src.trigger import FilePatch
from tests.fakes import NeverCalledRepository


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


def _file(filename):
    return FilePatch(filename=filename, patch="@@ -1 +1 @@\n-old\n+new")


def _confirmed(finding, confidence="high"):
    return VerifiedFinding(finding=finding, confirmed=True, confidence=confidence, reasoning="ok")


def _disproved(finding):
    return VerifiedFinding(finding=finding, confirmed=False, confidence=None, reasoning="not real")


def _unverified(finding):
    return VerifiedFinding(finding=finding, confirmed=None, confidence=None, reasoning=None)


def _patch_post_functions(monkeypatch):
    posted = {"verified": None, "failed_files": None, "error_message": None}

    def fake_post_success(pr, verified, failed_files=None):
        posted["verified"] = verified
        posted["failed_files"] = failed_files

    def fake_post_failure(pr, error_message):
        posted["error_message"] = error_message

    monkeypatch.setattr(orchestrator_module, "post_success", fake_post_success)
    monkeypatch.setattr(orchestrator_module, "post_failure", fake_post_failure)
    return posted


def _patch_verify_findings(monkeypatch, result):
    """Stubs verify_findings (tested on its own in test_skeptic.py) so orchestrator tests focus
    purely on sequencing/policy: did it get called with the right findings, and does orchestrator
    correctly drop disproved / keep unverified verdicts."""
    received = {}

    def fake_verify_findings(skeptic_client, findings, repo, ref):
        received["skeptic_client"] = skeptic_client
        received["findings"] = findings
        received["repo"] = repo
        received["ref"] = ref
        return result

    monkeypatch.setattr(orchestrator_module, "verify_findings", fake_verify_findings)
    return received


def test_run_review_posts_confirmed_findings_on_success(monkeypatch):
    posted = _patch_post_functions(monkeypatch)
    review_client = FakeOpenAIClient(
        {"a.py": [{"findings": [{"category": "bug", "file": "a.py", "line": 1, "severity": "high", "message": "x"}]}]}
    )
    finding = Finding(category="bug", file="a.py", line=1, severity="high", message="x")
    verify_calls = _patch_verify_findings(monkeypatch, [_confirmed(finding)])

    run_review(
        pr=FakePullRequest(),
        review_client=review_client,
        skeptic_client="skeptic-client",
        files=[_file("a.py")],
        repo=NeverCalledRepository(),
    )

    assert posted["error_message"] is None
    assert posted["verified"] == [_confirmed(finding)]
    assert posted["failed_files"] == []
    assert verify_calls["findings"] == [finding]
    assert verify_calls["skeptic_client"] == "skeptic-client"


def test_run_review_drops_disproved_findings_before_posting(monkeypatch):
    posted = _patch_post_functions(monkeypatch)
    review_client = FakeOpenAIClient(
        {"a.py": [{"findings": [{"category": "bug", "file": "a.py", "line": 1, "severity": "high", "message": "x"}]}]}
    )
    finding = Finding(category="bug", file="a.py", line=1, severity="high", message="x")
    _patch_verify_findings(monkeypatch, [_disproved(finding)])

    run_review(
        pr=FakePullRequest(),
        review_client=review_client,
        skeptic_client="skeptic-client",
        files=[_file("a.py")],
        repo=NeverCalledRepository(),
    )

    assert posted["error_message"] is None
    assert posted["verified"] == []


def test_run_review_keeps_unverified_findings(monkeypatch):
    posted = _patch_post_functions(monkeypatch)
    review_client = FakeOpenAIClient(
        {"a.py": [{"findings": [{"category": "bug", "file": "a.py", "line": 1, "severity": "high", "message": "x"}]}]}
    )
    finding = Finding(category="bug", file="a.py", line=1, severity="high", message="x")
    _patch_verify_findings(monkeypatch, [_unverified(finding)])

    run_review(
        pr=FakePullRequest(),
        review_client=review_client,
        skeptic_client="skeptic-client",
        files=[_file("a.py")],
        repo=NeverCalledRepository(),
    )

    assert posted["error_message"] is None
    assert posted["verified"] == [_unverified(finding)]


def test_run_review_posts_partial_result_when_some_files_fail(monkeypatch):
    posted = _patch_post_functions(monkeypatch)
    review_client = FakeOpenAIClient(
        {
            "a.py": [{"findings": [{"category": "bug", "file": "a.py", "line": 1, "severity": "high", "message": "x"}]}],
            "b.py": [TimeoutError("boom")],
        }
    )
    finding = Finding(category="bug", file="a.py", line=1, severity="high", message="x")
    _patch_verify_findings(monkeypatch, [_confirmed(finding)])

    run_review(
        pr=FakePullRequest(),
        review_client=review_client,
        skeptic_client="skeptic-client",
        files=[_file("a.py"), _file("b.py")],
        repo=NeverCalledRepository(),
    )

    assert posted["error_message"] is None
    assert posted["verified"] == [_confirmed(finding)]
    assert [f.filename for f in posted["failed_files"]] == ["b.py"]


def test_run_review_posts_error_message_when_all_files_fail(monkeypatch):
    posted = _patch_post_functions(monkeypatch)
    review_client = FakeOpenAIClient({"a.py": [TimeoutError("boom")]})
    verify_calls = _patch_verify_findings(monkeypatch, [])

    run_review(
        pr=FakePullRequest(),
        review_client=review_client,
        skeptic_client="skeptic-client",
        files=[_file("a.py")],
        repo=NeverCalledRepository(),
    )

    assert posted["verified"] is None
    assert posted["error_message"] is not None
    assert verify_calls == {}


def test_run_review_clean_diff_no_findings(monkeypatch):
    posted = _patch_post_functions(monkeypatch)
    review_client = FakeOpenAIClient({"a.py": [{"findings": []}]})
    _patch_verify_findings(monkeypatch, [])

    run_review(
        pr=FakePullRequest(),
        review_client=review_client,
        skeptic_client="skeptic-client",
        files=[_file("a.py")],
        repo=NeverCalledRepository(),
    )

    assert posted["error_message"] is None
    assert posted["verified"] == []
    assert posted["failed_files"] == []


def test_run_review_with_no_files_posts_an_empty_success(monkeypatch):
    posted = _patch_post_functions(monkeypatch)
    verify_calls = _patch_verify_findings(monkeypatch, [])

    run_review(
        pr=FakePullRequest(),
        review_client=FakeOpenAIClient({}),
        skeptic_client="skeptic-client",
        files=[],
        repo=NeverCalledRepository(),
    )

    assert posted["error_message"] is None
    assert posted["verified"] == []
    assert posted["failed_files"] == []
    assert verify_calls == {}
