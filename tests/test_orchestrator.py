import json

import src.orchestrator as orchestrator_module
from src.diff_review import Finding
from src.orchestrator import run_review
from src.pr_memory import ContinuityVerdict, TrackedFinding
from src.skeptic import VerificationResult, VerifiedFinding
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


def _finding(filename="a.py", category="bug", line=1, severity="high", message="x"):
    return Finding(category=category, file=filename, line=line, severity=severity, message=message)


def _confirmed(finding, confidence="high"):
    return VerifiedFinding(finding=finding, confirmed=True, confidence=confidence, reasoning="ok")


def _disproved(finding):
    return VerifiedFinding(finding=finding, confirmed=False, confidence=None, reasoning="not real")


def _unverified(finding):
    return VerifiedFinding(finding=finding, confirmed=None, confidence=None, reasoning=None)


def _tracked(id="t1", filename="a.py", category="bug", dismissed=False):
    return TrackedFinding(
        id=id, file=filename, category=category, severity="high", message="old", line=1, confidence="high",
        dismissed=dismissed,
    )


def _patch_post_functions(monkeypatch):
    posted = {"tracked": None, "unverified": None, "failed_files": None, "error_message": None}

    def fake_post_success(pr, tracked, unverified, failed_files=None):
        posted["tracked"] = tracked
        posted["unverified"] = unverified
        posted["failed_files"] = failed_files

    def fake_post_failure(pr, error_message):
        posted["error_message"] = error_message

    monkeypatch.setattr(orchestrator_module, "post_success", fake_post_success)
    monkeypatch.setattr(orchestrator_module, "post_failure", fake_post_failure)
    return posted


def _patch_prior_state(monkeypatch, prior, *, readable=True):
    monkeypatch.setattr(orchestrator_module, "load_prior_state", lambda pr: (prior, readable))


def _patch_review_and_remember(monkeypatch, result):
    """Stubs review_and_remember (tested on its own in test_skeptic.py) so orchestrator tests
    focus purely on sequencing/policy. `merge_findings` itself is NOT stubbed - it's pure and
    already covered standalone in test_pr_memory.py, so letting it run for real here also checks
    the actual wiring between orchestrator and it."""
    received = {}

    def fake_review_and_remember(skeptic_client, new_findings, prior_findings, repo, ref, dismissed_findings=None):
        received["skeptic_client"] = skeptic_client
        received["new_findings"] = new_findings
        received["prior_findings"] = prior_findings
        received["repo"] = repo
        received["ref"] = ref
        received["dismissed_findings"] = dismissed_findings
        return result

    monkeypatch.setattr(orchestrator_module, "review_and_remember", fake_review_and_remember)
    return received


def test_run_review_posts_tracked_findings_on_success(monkeypatch):
    posted = _patch_post_functions(monkeypatch)
    _patch_prior_state(monkeypatch, [])
    review_client = FakeOpenAIClient(
        {"a.py": [{"findings": [{"category": "bug", "file": "a.py", "line": 1, "severity": "high", "message": "x"}]}]}
    )
    finding = _finding()
    review_calls = _patch_review_and_remember(
        monkeypatch, VerificationResult(new_verdicts=[_confirmed(finding)], continuity_verdicts=[])
    )

    run_review(
        pr=FakePullRequest(),
        review_client=review_client,
        skeptic_client="skeptic-client",
        files=[_file("a.py")],
        repo=NeverCalledRepository(),
    )

    assert posted["error_message"] is None
    assert posted["unverified"] == []
    assert posted["failed_files"] == []
    assert len(posted["tracked"]) == 1
    assert posted["tracked"][0].file == "a.py"
    assert posted["tracked"][0].category == "bug"
    assert review_calls["new_findings"] == [finding]
    assert review_calls["prior_findings"] == []
    assert review_calls["skeptic_client"] == "skeptic-client"


def test_run_review_drops_disproved_findings_before_posting(monkeypatch):
    posted = _patch_post_functions(monkeypatch)
    _patch_prior_state(monkeypatch, [])
    review_client = FakeOpenAIClient(
        {"a.py": [{"findings": [{"category": "bug", "file": "a.py", "line": 1, "severity": "high", "message": "x"}]}]}
    )
    finding = _finding()
    _patch_review_and_remember(
        monkeypatch, VerificationResult(new_verdicts=[_disproved(finding)], continuity_verdicts=[])
    )

    run_review(
        pr=FakePullRequest(),
        review_client=review_client,
        skeptic_client="skeptic-client",
        files=[_file("a.py")],
        repo=NeverCalledRepository(),
    )

    assert posted["error_message"] is None
    assert posted["tracked"] == []
    assert posted["unverified"] == []


def test_run_review_puts_unverified_new_findings_in_unverified_not_tracked(monkeypatch):
    posted = _patch_post_functions(monkeypatch)
    _patch_prior_state(monkeypatch, [])
    review_client = FakeOpenAIClient(
        {"a.py": [{"findings": [{"category": "bug", "file": "a.py", "line": 1, "severity": "high", "message": "x"}]}]}
    )
    finding = _finding()
    _patch_review_and_remember(
        monkeypatch, VerificationResult(new_verdicts=[_unverified(finding)], continuity_verdicts=[])
    )

    run_review(
        pr=FakePullRequest(),
        review_client=review_client,
        skeptic_client="skeptic-client",
        files=[_file("a.py")],
        repo=NeverCalledRepository(),
    )

    assert posted["error_message"] is None
    assert posted["tracked"] == []
    assert posted["unverified"] == [finding]


def test_run_review_filters_prior_state_to_currently_touched_files(monkeypatch):
    posted = _patch_post_functions(monkeypatch)
    touched_prior = _tracked(id="t-touched", filename="a.py")
    untouched_prior = _tracked(id="t-gone", filename="z.py")
    _patch_prior_state(monkeypatch, [touched_prior, untouched_prior])
    review_client = FakeOpenAIClient({"a.py": [{"findings": []}]})
    review_calls = _patch_review_and_remember(
        monkeypatch, VerificationResult(new_verdicts=[], continuity_verdicts=[])
    )

    run_review(
        pr=FakePullRequest(),
        review_client=review_client,
        skeptic_client="skeptic-client",
        files=[_file("a.py")],
        repo=NeverCalledRepository(),
    )

    assert posted["error_message"] is None
    assert review_calls["prior_findings"] == [touched_prior]


def test_run_review_splits_dismissed_findings_from_active_prior_findings(monkeypatch):
    posted = _patch_post_functions(monkeypatch)
    active_prior = _tracked(id="t-active", filename="a.py")
    dismissed_prior = _tracked(id="t-dismissed", filename="a.py", dismissed=True)
    _patch_prior_state(monkeypatch, [active_prior, dismissed_prior])
    review_client = FakeOpenAIClient({"a.py": [{"findings": []}]})
    review_calls = _patch_review_and_remember(
        monkeypatch, VerificationResult(new_verdicts=[], continuity_verdicts=[])
    )

    run_review(
        pr=FakePullRequest(),
        review_client=review_client,
        skeptic_client="skeptic-client",
        files=[_file("a.py")],
        repo=NeverCalledRepository(),
    )

    assert posted["error_message"] is None
    assert review_calls["prior_findings"] == [active_prior]
    assert review_calls["dismissed_findings"] == [dismissed_prior]
    assert posted["tracked"] == [dismissed_prior]


def test_run_review_carries_forward_a_continuing_tracked_finding(monkeypatch):
    posted = _patch_post_functions(monkeypatch)
    prior = _tracked(id="t1")
    _patch_prior_state(monkeypatch, [prior])
    review_client = FakeOpenAIClient({"a.py": [{"findings": []}]})
    continuity = ContinuityVerdict(persisted=prior, still_present=True, confidence="medium", line=3, reasoning="still here")
    _patch_review_and_remember(monkeypatch, VerificationResult(new_verdicts=[], continuity_verdicts=[continuity]))

    run_review(
        pr=FakePullRequest(),
        review_client=review_client,
        skeptic_client="skeptic-client",
        files=[_file("a.py")],
        repo=NeverCalledRepository(),
    )

    assert posted["error_message"] is None
    assert len(posted["tracked"]) == 1
    assert posted["tracked"][0].id == "t1"
    assert posted["tracked"][0].line == 3
    assert posted["tracked"][0].confidence == "medium"


def test_run_review_posts_partial_result_when_some_files_fail(monkeypatch):
    posted = _patch_post_functions(monkeypatch)
    _patch_prior_state(monkeypatch, [])
    review_client = FakeOpenAIClient(
        {
            "a.py": [{"findings": [{"category": "bug", "file": "a.py", "line": 1, "severity": "high", "message": "x"}]}],
            "b.py": [TimeoutError("boom")],
        }
    )
    finding = _finding()
    _patch_review_and_remember(monkeypatch, VerificationResult(new_verdicts=[_confirmed(finding)], continuity_verdicts=[]))

    run_review(
        pr=FakePullRequest(),
        review_client=review_client,
        skeptic_client="skeptic-client",
        files=[_file("a.py"), _file("b.py")],
        repo=NeverCalledRepository(),
    )

    assert posted["error_message"] is None
    assert len(posted["tracked"]) == 1
    assert [f.filename for f in posted["failed_files"]] == ["b.py"]


def test_run_review_posts_error_message_when_all_files_fail(monkeypatch):
    posted = _patch_post_functions(monkeypatch)
    prior_state_calls = []
    monkeypatch.setattr(
        orchestrator_module, "load_prior_state", lambda pr: prior_state_calls.append(pr) or ([], True)
    )
    review_calls = _patch_review_and_remember(monkeypatch, VerificationResult(new_verdicts=[], continuity_verdicts=[]))
    review_client = FakeOpenAIClient({"a.py": [TimeoutError("boom")]})

    run_review(
        pr=FakePullRequest(),
        review_client=review_client,
        skeptic_client="skeptic-client",
        files=[_file("a.py")],
        repo=NeverCalledRepository(),
    )

    assert posted["tracked"] is None
    assert posted["error_message"] is not None
    assert len(prior_state_calls) == 1
    assert review_calls == {}


def test_run_review_clean_diff_no_findings(monkeypatch):
    posted = _patch_post_functions(monkeypatch)
    _patch_prior_state(monkeypatch, [])
    review_client = FakeOpenAIClient({"a.py": [{"findings": []}]})
    _patch_review_and_remember(monkeypatch, VerificationResult(new_verdicts=[], continuity_verdicts=[]))

    run_review(
        pr=FakePullRequest(),
        review_client=review_client,
        skeptic_client="skeptic-client",
        files=[_file("a.py")],
        repo=NeverCalledRepository(),
    )

    assert posted["error_message"] is None
    assert posted["tracked"] == []
    assert posted["unverified"] == []
    assert posted["failed_files"] == []


def test_run_review_with_no_files_posts_an_empty_success(monkeypatch):
    posted = _patch_post_functions(monkeypatch)
    prior_state_calls = []
    monkeypatch.setattr(
        orchestrator_module, "load_prior_state", lambda pr: prior_state_calls.append(pr) or ([], True)
    )
    review_calls = _patch_review_and_remember(monkeypatch, VerificationResult(new_verdicts=[], continuity_verdicts=[]))

    run_review(
        pr=FakePullRequest(),
        review_client=FakeOpenAIClient({}),
        skeptic_client="skeptic-client",
        files=[],
        repo=NeverCalledRepository(),
    )

    assert posted["error_message"] is None
    assert posted["tracked"] == []
    assert posted["unverified"] == []
    assert posted["failed_files"] == []
    assert len(prior_state_calls) == 1
    assert review_calls == {}


def test_run_review_keeps_dismissed_finding_whose_file_left_the_diff(monkeypatch):
    posted = _patch_post_functions(monkeypatch)
    dismissed_gone = _tracked(id="t-gone", filename="z.py", dismissed=True)
    active_gone = _tracked(id="t-active-gone", filename="z.py")
    _patch_prior_state(monkeypatch, [dismissed_gone, active_gone])
    review_client = FakeOpenAIClient({"a.py": [{"findings": []}]})
    review_calls = _patch_review_and_remember(
        monkeypatch, VerificationResult(new_verdicts=[], continuity_verdicts=[])
    )

    run_review(
        pr=FakePullRequest(),
        review_client=review_client,
        skeptic_client="skeptic-client",
        files=[_file("a.py")],
        repo=NeverCalledRepository(),
    )

    assert review_calls["prior_findings"] == []
    assert review_calls["dismissed_findings"] == []
    assert posted["tracked"] == [dismissed_gone]


def test_run_review_with_no_files_keeps_dismissed_findings(monkeypatch):
    posted = _patch_post_functions(monkeypatch)
    dismissed = _tracked(id="t-dismissed", filename="a.py", dismissed=True)
    active = _tracked(id="t-active", filename="a.py")
    _patch_prior_state(monkeypatch, [dismissed, active])
    review_calls = _patch_review_and_remember(monkeypatch, VerificationResult(new_verdicts=[], continuity_verdicts=[]))

    run_review(
        pr=FakePullRequest(),
        review_client=FakeOpenAIClient({}),
        skeptic_client="skeptic-client",
        files=[],
        repo=NeverCalledRepository(),
    )

    assert posted["tracked"] == [dismissed]
    assert posted["unverified"] == []
    assert review_calls == {}


def test_run_review_unreadable_prior_state_does_not_post_or_delete(monkeypatch):
    posted = _patch_post_functions(monkeypatch)
    _patch_prior_state(monkeypatch, [], readable=False)
    review_calls = _patch_review_and_remember(monkeypatch, VerificationResult(new_verdicts=[], continuity_verdicts=[]))

    run_review(
        pr=FakePullRequest(),
        review_client=FakeOpenAIClient({}),
        skeptic_client="skeptic-client",
        files=[_file("a.py")],
        repo=NeverCalledRepository(),
    )

    assert posted["tracked"] is None
    assert posted["error_message"] is None
    assert review_calls == {}
