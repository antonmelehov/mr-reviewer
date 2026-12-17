import json

import src.main as main_module
from src.file_triage import TriageResult
from src.trigger import FilePatch, TriggerResult


class FakeHead:
    sha = "abc123"


class FakePullRequest:
    number = 42
    head = FakeHead()


class FakeRepo:
    def __init__(self, pr):
        self._pr = pr
        self.get_pull_calls = []

    def get_pull(self, number):
        self.get_pull_calls.append(number)
        return self._pr


class FakeGithubClient:
    def __init__(self, repo):
        self._repo = repo

    def get_repo(self, full_name):
        return self._repo


class FakeProjectClient:
    def __init__(self, endpoint, credential, allow_preview):
        pass

    def get_openai_client(self, agent_name, **kwargs):
        return f"openai-client-for-{agent_name}"


def test_main_fetches_the_pr_exactly_once_and_passes_it_through(tmp_path, monkeypatch):
    event_path = tmp_path / "event.json"
    event_path.write_text(json.dumps({"pull_request": {"number": 42}}))

    monkeypatch.setenv("GITHUB_TOKEN", "tok")
    monkeypatch.setenv("GITHUB_REPOSITORY", "owner/repo")
    monkeypatch.setenv("FOUNDRY_PROJECT_ENDPOINT", "https://example")
    monkeypatch.setenv("FOUNDRY_AGENT_NAME", "review-agent")
    monkeypatch.setenv("FOUNDRY_SKEPTIC_AGENT_NAME", "skeptic-agent")
    monkeypatch.setenv("GITHUB_EVENT_PATH", str(event_path))

    pr = FakePullRequest()
    repo = FakeRepo(pr)
    monkeypatch.setattr(main_module, "Github", lambda token: FakeGithubClient(repo))
    monkeypatch.setattr(main_module, "DefaultAzureCredential", lambda: object())
    monkeypatch.setattr(main_module, "AIProjectClient", FakeProjectClient)

    received = {}

    kept_file = FilePatch(filename="a.py", patch="diff")

    def fake_fetch_pr_diff(fetched_pr):
        received["fetch_pr_diff_pr"] = fetched_pr
        return TriggerResult(files=[kept_file])

    def fake_triage_files(files):
        received["triage_files"] = files
        return TriageResult(files=[kept_file])

    def fake_run_review(run_pr, review_client, skeptic_client, files, run_repo):
        received["run_review_pr"] = run_pr
        received["review_client"] = review_client
        received["skeptic_client"] = skeptic_client
        received["files"] = files
        received["run_review_repo"] = run_repo

    monkeypatch.setattr(main_module, "fetch_pr_diff", fake_fetch_pr_diff)
    monkeypatch.setattr(main_module, "triage_files", fake_triage_files)
    monkeypatch.setattr(main_module, "run_review", fake_run_review)

    main_module.main()

    assert repo.get_pull_calls == [42]
    assert received["fetch_pr_diff_pr"] is pr
    assert received["triage_files"] == [kept_file]
    assert received["run_review_pr"] is pr
    assert received["files"] == [kept_file]
    assert received["run_review_repo"] is repo
    assert received["review_client"] == "openai-client-for-review-agent"
    assert received["skeptic_client"] == "openai-client-for-skeptic-agent"
