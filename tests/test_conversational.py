from github import GithubException

import src.conversational as conversational_module
from src.comment_posting import BOT_LOGIN
from src.conversational import handle_reply
from src.pr_memory import TrackedFinding, encode_state
from tests.fakes import NeverCalledRepository


class FakeUser:
    def __init__(self, login):
        self.login = login


class FakeReviewComment:
    _next_id = 1000

    def __init__(self, path, line, body, user_login=BOT_LOGIN, id=None):
        if id is None:
            id = FakeReviewComment._next_id
            FakeReviewComment._next_id += 1
        self.id = id
        self.path = path
        self.line = line
        self.body = body
        self.user = FakeUser(user_login)
        self.deleted = False

    def edit(self, body):
        self.body = body

    def delete(self):
        self.deleted = True


class FakeIssueComment:
    def __init__(self, body, user_login=BOT_LOGIN):
        self.body = body
        self.user = FakeUser(user_login)
        self.edited_with = None

    def edit(self, body):
        self.body = body
        self.edited_with = body

    def delete(self):
        pass


class FakeHead:
    def __init__(self, sha):
        self.sha = sha


class FakePullRequest:
    def __init__(self, issue_comments=None, review_comments=None, head_sha="headsha"):
        self._issue_comments = list(issue_comments or [])
        self._review_comments = list(review_comments or [])
        self.head = FakeHead(head_sha)
        self.created_review_comments = []

    def get_issue_comments(self):
        return list(self._issue_comments)

    def create_issue_comment(self, body):
        comment = FakeIssueComment(body)
        self._issue_comments.append(comment)
        return comment

    def get_review_comments(self):
        return list(self._review_comments)

    def get_review_comment(self, id):
        for comment in self._review_comments:
            if comment.id == id:
                return comment
        raise AssertionError(f"no fake review comment with id {id}")

    def create_review_comment(self, body, commit, path, line=None, in_reply_to=None):
        if in_reply_to is not None:
            parent = next((c for c in self._review_comments if c.id == in_reply_to), None)
            if parent is None or parent.deleted:
                # Mirrors GitHub's real behavior: replying to an already-deleted comment is
                # rejected (422 in_reply_to invalid) - this is what caught the real ordering bug.
                raise GithubException(422, message={"message": "Validation Failed", "errors": [{"field": "in_reply_to"}]})
        comment = FakeReviewComment(path, line, body)
        self._review_comments.append(comment)
        self.created_review_comments.append(comment)
        return comment


def _inline_marker(category, finding_id):
    return f"<!-- mr-reviewer:inline:{category}:{finding_id} -->"


def _tracked(id="t1", filename="a.py", category="bug", line=2, message="msg", confidence="high", reasoning=None, dismissed=False):
    return TrackedFinding(
        id=id, file=filename, category=category, severity="high", message=message, line=line, confidence=confidence,
        reasoning=reasoning, dismissed=dismissed,
    )


def _summary_comment(tracked):
    return FakeIssueComment(f"### mr-reviewer\n\nFound {len(tracked)} issue(s).\n\n<!-- mr-reviewer:summary -->\n{encode_state(tracked)}")


def _reply_event(body, in_reply_to_id, author_association="COLLABORATOR", user_login="a-developer"):
    return {
        "body": body,
        "in_reply_to_id": in_reply_to_id,
        "author_association": author_association,
        "user": {"login": user_login},
    }


def _setup(finding):
    parent = FakeReviewComment("a.py", 2, f"{finding.message}\n\n{_inline_marker(finding.category, finding.id)}")
    summary = _summary_comment([finding])
    pr = FakePullRequest(issue_comments=[summary], review_comments=[parent])
    return pr, parent, summary, finding


def _handle(pr, comment_event, skeptic_client="unused-skeptic-client", repo=None):
    handle_reply(pr, comment_event, skeptic_client, repo or NeverCalledRepository())


def test_question_path_calls_answer_question_and_replies_with_its_result(monkeypatch):
    pr, parent, summary, finding = _setup(_tracked(reasoning="stored reasoning, not used here"))
    received = {}

    def fake_answer_question(skeptic_client, finding_arg, question, repo, ref):
        received["skeptic_client"] = skeptic_client
        received["finding"] = finding_arg
        received["question"] = question
        received["ref"] = ref
        return "the real divide-by-zero happens on line 2 because x can be 0 here"

    monkeypatch.setattr(conversational_module, "answer_question", fake_answer_question)

    handle_reply(pr, _reply_event("why is this actually a problem?", parent.id), "the-skeptic-client", "the-repo")

    assert received["finding"] == finding
    assert received["question"] == "why is this actually a problem?"
    assert received["skeptic_client"] == "the-skeptic-client"
    assert received["ref"] == "headsha"
    reply = pr.created_review_comments[0]
    assert "divide-by-zero happens on line 2" in reply.body
    assert reply.path == "a.py"
    assert reply.line == 2


def test_question_path_falls_back_to_stored_reasoning_on_failure(monkeypatch):
    pr, parent, summary, finding = _setup(_tracked(reasoning="this genuinely divides by zero"))
    monkeypatch.setattr(conversational_module, "answer_question", lambda *a, **kw: None)

    _handle(pr, _reply_event("I don't buy this", parent.id))

    reply = pr.created_review_comments[0]
    assert "this genuinely divides by zero" in reply.body


def test_question_path_with_no_stored_reasoning_and_failure_gives_generic_fallback(monkeypatch):
    pr, parent, summary, finding = _setup(_tracked(reasoning=None))
    monkeypatch.setattr(conversational_module, "answer_question", lambda *a, **kw: None)

    _handle(pr, _reply_event("why though?", parent.id))

    reply = pr.created_review_comments[0]
    assert "don't have a recorded explanation" in reply.body


def test_question_path_never_called_for_a_dismissal(monkeypatch):
    pr, parent, summary, finding = _setup(_tracked(id="t1", line=2))

    def fail_if_called(*a, **kw):
        raise AssertionError("answer_question should not be called on the dismiss path")

    monkeypatch.setattr(conversational_module, "answer_question", fail_if_called)

    _handle(pr, _reply_event("false positive", parent.id, author_association="COLLABORATOR"))

    assert "marked as a false positive" in pr.created_review_comments[0].body


def test_negated_false_positive_is_a_question(monkeypatch):
    pr, parent, summary, finding = _setup(_tracked(id="t1", line=2))
    called = {}

    def record(*a, **kw):
        called["yes"] = True
        return "still a real bug"

    monkeypatch.setattr(conversational_module, "answer_question", record)

    _handle(pr, _reply_event("this is not a false positive", parent.id, author_association="COLLABORATOR"))

    assert called == {"yes": True}
    assert parent.deleted is False
    assert summary.edited_with is None


def test_question_containing_false_positive_is_not_a_dismissal(monkeypatch):
    pr, parent, summary, finding = _setup(_tracked(id="t1", line=2))
    called = {}

    def record(*a, **kw):
        called["yes"] = True
        return "reply with exactly that phrase to dismiss it"

    monkeypatch.setattr(conversational_module, "answer_question", record)

    _handle(pr, _reply_event("is this a false positive?", parent.id, author_association="OWNER"))

    assert called == {"yes": True}
    assert parent.deleted is False


def test_authorized_dismissal_marks_state_removes_inline_and_acks():
    pr, parent, summary, finding = _setup(_tracked(id="t1", line=2))

    _handle(pr, _reply_event("false positive", parent.id, author_association="COLLABORATOR"))

    assert parent.deleted is True
    assert summary.edited_with is not None
    assert len(pr.created_review_comments) == 1
    assert "marked as a false positive" in pr.created_review_comments[0].body

    from src.comment_posting import get_prior_state
    tracked = get_prior_state(pr)
    assert tracked[0].dismissed is True


def test_dismissal_that_does_not_change_state_leaves_the_inline_comment():
    pr, parent, summary, finding = _setup(_tracked(id="t1", line=2, dismissed=True))

    _handle(pr, _reply_event("false positive", parent.id, author_association="COLLABORATOR"))

    assert parent.deleted is False
    assert "couldn't save" in pr.created_review_comments[0].body
    assert summary.edited_with is None


def test_unauthorized_dismissal_declines_without_mutation():
    pr, parent, summary, finding = _setup(_tracked(id="t1", line=2))

    _handle(pr, _reply_event("false positive", parent.id, author_association="NONE"))

    assert parent.deleted is False
    assert summary.edited_with is None
    assert len(pr.created_review_comments) == 1
    assert "Only repository collaborators" in pr.created_review_comments[0].body


def test_reply_to_non_reply_comment_is_a_no_op():
    pr, parent, summary, finding = _setup(_tracked())

    _handle(pr, {"body": "explain", "author_association": "COLLABORATOR", "user": {"login": "a-developer"}})

    assert pr.created_review_comments == []


def test_reply_to_a_foreign_parent_comment_is_a_no_op():
    foreign_parent = FakeReviewComment("a.py", 2, f"some human comment {_inline_marker('bug', 't1')}", user_login="a-human")
    pr = FakePullRequest(review_comments=[foreign_parent])

    _handle(pr, _reply_event("explain", foreign_parent.id))

    assert pr.created_review_comments == []


def test_reply_to_an_unmarked_bot_comment_is_a_no_op():
    unmarked_parent = FakeReviewComment("a.py", 2, "just a bot comment, no marker")
    pr = FakePullRequest(review_comments=[unmarked_parent])

    _handle(pr, _reply_event("explain", unmarked_parent.id))

    assert pr.created_review_comments == []


def test_bot_own_reply_never_retriggers():
    pr, parent, summary, finding = _setup(_tracked())

    _handle(pr, _reply_event("why?", parent.id, user_login=BOT_LOGIN))

    assert pr.created_review_comments == []


def test_stale_finding_id_replies_gracefully_without_a_foundry_call():
    parent = FakeReviewComment("a.py", 2, f"msg\n\n{_inline_marker('bug', 'gone')}")
    summary = _summary_comment([])
    pr = FakePullRequest(issue_comments=[summary], review_comments=[parent])

    _handle(pr, _reply_event("why?", parent.id))

    assert "no longer find" in pr.created_review_comments[0].body


def test_stale_finding_id_on_dismiss_makes_no_mutation():
    parent = FakeReviewComment("a.py", 2, f"msg\n\n{_inline_marker('bug', 'gone')}")
    summary = _summary_comment([])
    pr = FakePullRequest(issue_comments=[summary], review_comments=[parent])

    _handle(pr, _reply_event("false positive", parent.id, author_association="OWNER"))

    assert summary.edited_with is None
    assert "no longer find" in pr.created_review_comments[0].body
