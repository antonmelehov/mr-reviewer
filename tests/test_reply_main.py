import json

import src.reply_main as reply_main_module


class FakePullRequest:
    number = 42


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


def test_reply_main_fetches_the_pr_and_wires_the_skeptic_client(tmp_path, monkeypatch):
    comment_event = {"id": 7, "body": "explain", "in_reply_to_id": 3, "author_association": "COLLABORATOR"}
    event_path = tmp_path / "event.json"
    event_path.write_text(json.dumps({"pull_request": {"number": 42}, "comment": comment_event}))

    monkeypatch.setenv("GITHUB_TOKEN", "tok")
    monkeypatch.setenv("GITHUB_REPOSITORY", "owner/repo")
    monkeypatch.setenv("FOUNDRY_PROJECT_ENDPOINT", "https://example")
    monkeypatch.setenv("FOUNDRY_SKEPTIC_AGENT_NAME", "skeptic-agent")
    monkeypatch.setenv("GITHUB_EVENT_PATH", str(event_path))

    pr = FakePullRequest()
    repo = FakeRepo(pr)
    monkeypatch.setattr(reply_main_module, "Github", lambda token: FakeGithubClient(repo))
    monkeypatch.setattr(reply_main_module, "DefaultAzureCredential", lambda: object())
    monkeypatch.setattr(reply_main_module, "AIProjectClient", FakeProjectClient)

    received = {}

    def fake_handle_reply(handled_pr, handled_comment_event, handled_skeptic_client, handled_repo):
        received["pr"] = handled_pr
        received["comment_event"] = handled_comment_event
        received["skeptic_client"] = handled_skeptic_client
        received["repo"] = handled_repo

    monkeypatch.setattr(reply_main_module, "handle_reply", fake_handle_reply)

    reply_main_module.main()

    assert repo.get_pull_calls == [42]
    assert received["pr"] is pr
    assert received["comment_event"] == comment_event
    assert received["skeptic_client"] == "openai-client-for-skeptic-agent"
    assert received["repo"] is repo
