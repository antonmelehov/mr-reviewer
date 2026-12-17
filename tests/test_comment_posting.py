from github import GithubException

from src.comment_posting import (
    get_prior_state,
    post_failure,
    post_success,
    update_tracked_state,
)
from src.diff_review import FileFailure, Finding
from src.pr_memory import TrackedFinding, encode_state


class FakeUser:
    def __init__(self, login):
        self.login = login


class FakeIssueComment:
    def __init__(self, body, user_login="github-actions[bot]"):
        self.body = body
        self.user = FakeUser(user_login)
        self.edited_with = None
        self.deleted = False

    def edit(self, body):
        self.body = body
        self.edited_with = body

    def delete(self):
        self.deleted = True


class FakeReviewComment:
    def __init__(self, path, line, body, user_login="github-actions[bot]"):
        self.path = path
        self.line = line
        self.body = body
        self.user = FakeUser(user_login)
        self.edited_with = None
        self.deleted = False

    def edit(self, body):
        self.body = body
        self.edited_with = body

    def delete(self):
        self.deleted = True


class FakeHead:
    def __init__(self, sha):
        self.sha = sha


class FakePullRequest:
    def __init__(self, issue_comments=None, review_comments=None, head_sha="headsha"):
        self._issue_comments = list(issue_comments or [])
        self._review_comments = list(review_comments or [])
        self.head = FakeHead(head_sha)
        self.created_issue_comments = []
        self.created_review_comments = []

    def get_issue_comments(self):
        return list(self._issue_comments)

    def create_issue_comment(self, body):
        comment = FakeIssueComment(body)
        self._issue_comments.append(comment)
        self.created_issue_comments.append(comment)
        return comment

    def get_review_comments(self):
        return list(self._review_comments)

    def create_review_comment(self, body, commit, path, line=None):
        if path in getattr(self, "failing_paths", ()):
            raise GithubException(422, message=f"line {line} is not part of the diff")
        comment = FakeReviewComment(path, line, body)
        self._review_comments.append(comment)
        self.created_review_comments.append(comment)
        return comment


def _tracked(
    id="t1", filename="a.py", category="bug", severity="high", message="msg", line=1, confidence="high",
    dismissed=False,
):
    return TrackedFinding(
        id=id, file=filename, category=category, severity=severity, message=message, line=line, confidence=confidence,
        dismissed=dismissed,
    )


def _inline_marker(category, finding_id):
    return f"<!-- mr-reviewer:inline:{category}:{finding_id} -->"


def test_first_run_creates_summary_and_inline_for_high_confidence_only():
    pr = FakePullRequest()
    tracked = [
        _tracked(id="t1", category="bug", line=2, confidence="high", message="zero div"),
        _tracked(id="t2", category="style", line=5, confidence="low", message="naming"),
    ]

    post_success(pr, tracked, unverified=[])

    assert len(pr.created_issue_comments) == 1
    assert "<!-- mr-reviewer:summary -->" in pr.created_issue_comments[0].body

    assert len(pr.created_review_comments) == 1
    assert pr.created_review_comments[0].path == "a.py"
    assert pr.created_review_comments[0].line == 2


def test_high_confidence_finding_without_line_gets_no_inline_comment():
    pr = FakePullRequest()
    tracked = [_tracked(id="t1", category="missing_test", line=None, confidence="high", message="no tests")]

    post_success(pr, tracked, unverified=[])

    assert pr.created_review_comments == []
    assert "no tests" in pr.created_issue_comments[0].body
    assert "Not posted inline" in pr.created_issue_comments[0].body


def test_unverified_finding_is_summary_only_never_inline():
    pr = FakePullRequest()
    unverified = [Finding(category="bug", file="a.py", line=2, severity="high", message="zero div")]

    post_success(pr, tracked=[], unverified=unverified)

    assert "Found 1 issue(s)" in pr.created_issue_comments[0].body
    assert pr.created_review_comments == []


def test_confirmed_but_low_confidence_finding_is_summary_only():
    pr = FakePullRequest()
    tracked = [_tracked(id="t1", confidence="medium", message="zero div")]

    post_success(pr, tracked, unverified=[])

    assert "Found 1 issue(s)" in pr.created_issue_comments[0].body
    assert pr.created_review_comments == []


def test_repush_unchanged_findings_updates_summary_and_does_not_duplicate_inline():
    existing_summary = FakeIssueComment("old summary\n\n<!-- mr-reviewer:summary -->")
    body = f"zero div\n\n{_inline_marker('bug', 't1')}"
    existing_inline = FakeReviewComment("a.py", 2, body)
    pr = FakePullRequest(issue_comments=[existing_summary], review_comments=[existing_inline])

    tracked = [_tracked(id="t1", line=2, message="zero div")]

    post_success(pr, tracked, unverified=[])

    assert pr.created_issue_comments == []
    assert existing_summary.edited_with is not None

    assert pr.created_review_comments == []
    assert existing_inline.deleted is False
    assert existing_inline.edited_with is None


def test_continuing_finding_at_unchanged_line_updates_body_in_place():
    old_body = f"old wording\n\n{_inline_marker('bug', 't1')}"
    existing_inline = FakeReviewComment("a.py", 2, old_body)
    pr = FakePullRequest(review_comments=[existing_inline])

    tracked = [_tracked(id="t1", line=2, message="new wording")]

    post_success(pr, tracked, unverified=[])

    assert pr.created_review_comments == []
    assert existing_inline.deleted is False
    assert existing_inline.edited_with is not None
    assert "new wording" in existing_inline.body


def test_continuing_finding_with_shifted_line_deletes_old_and_creates_new_with_same_id():
    old_body = f"zero div\n\n{_inline_marker('bug', 't1')}"
    existing_inline = FakeReviewComment("a.py", 2, old_body)
    pr = FakePullRequest(review_comments=[existing_inline])

    tracked = [_tracked(id="t1", line=10, message="zero div")]

    post_success(pr, tracked, unverified=[])

    assert existing_inline.deleted is True
    assert len(pr.created_review_comments) == 1
    new_comment = pr.created_review_comments[0]
    assert new_comment.line == 10
    assert _inline_marker("bug", "t1") in new_comment.body


def test_shifted_line_create_failure_leaves_the_old_inline_comment():
    old_body = f"zero div\n\n{_inline_marker('bug', 't1')}"
    existing_inline = FakeReviewComment("a.py", 2, old_body)
    pr = FakePullRequest(review_comments=[existing_inline])
    pr.failing_paths = {"a.py"}

    post_success(pr, [_tracked(id="t1", line=10, message="zero div")], unverified=[])

    assert existing_inline.deleted is False
    assert pr.created_review_comments == []


def test_unreadable_state_leaves_summary_and_inline_untouched():
    from src.orchestrator import run_review

    summary = FakeIssueComment(
        "### mr-reviewer\n\nFound 1 issue(s).\n\n<!-- mr-reviewer:summary -->\n<!-- mr-reviewer:state:QQQ -->"
    )
    inline = FakeReviewComment("a.py", 2, f"zero div\n\n{_inline_marker('bug', 't1')}")
    pr = FakePullRequest(issue_comments=[summary], review_comments=[inline])

    run_review(pr, review_client=None, skeptic_client=None, files=[], repo=None)

    assert summary.edited_with is None
    assert inline.deleted is False
    assert pr.created_issue_comments == []


def test_fixed_finding_deletes_stale_inline_comment():
    body = f"zero div\n\n{_inline_marker('bug', 't1')}"
    stale_inline = FakeReviewComment("a.py", 2, body)
    pr = FakePullRequest(review_comments=[stale_inline])

    post_success(pr, tracked=[], unverified=[])

    assert stale_inline.deleted is True


def test_clean_diff_produces_no_issues_summary():
    pr = FakePullRequest()

    post_success(pr, tracked=[], unverified=[])

    assert len(pr.created_issue_comments) == 1
    assert "No issues found" in pr.created_issue_comments[0].body


def test_failure_produces_failure_summary_and_leaves_inline_untouched():
    body = f"zero div\n\n{_inline_marker('bug', 't1')}"
    existing_inline = FakeReviewComment("a.py", 2, body)
    pr = FakePullRequest(review_comments=[existing_inline])

    post_failure(pr, "Foundry agent call failed: timeout")

    assert len(pr.created_issue_comments) == 1
    assert "could not complete" in pr.created_issue_comments[0].body

    assert existing_inline.deleted is False
    assert pr.created_review_comments == []


def test_failure_preserves_existing_tracked_state():
    tracked = [_tracked(id="t1")]
    existing_summary_body = f"### mr-reviewer\n\nFound 1 issue(s).\n\n<!-- mr-reviewer:summary -->\n{encode_state(tracked)}"
    existing_summary = FakeIssueComment(existing_summary_body)
    pr = FakePullRequest(issue_comments=[existing_summary])

    post_failure(pr, "Foundry agent call failed: timeout")

    assert get_prior_state(pr) == tracked


def test_foreign_comment_without_marker_is_never_edited():
    foreign = FakeIssueComment("just a regular comment from a human")
    pr = FakePullRequest(issue_comments=[foreign])

    post_success(pr, tracked=[], unverified=[])

    assert foreign.edited_with is None
    assert len(pr.created_issue_comments) == 1


def test_foreign_comment_containing_the_marker_is_never_edited():
    foreign = FakeIssueComment(
        "look, I can type <!-- mr-reviewer:summary --> too", user_login="some-human"
    )
    pr = FakePullRequest(issue_comments=[foreign])

    post_success(pr, tracked=[], unverified=[])

    assert foreign.edited_with is None
    assert len(pr.created_issue_comments) == 1


def test_one_failing_inline_comment_does_not_block_the_rest():
    body = f"old finding\n\n{_inline_marker('style', 'tstale')}"
    stale_inline = FakeReviewComment("c.py", 9, body)
    pr = FakePullRequest(review_comments=[stale_inline])
    pr.failing_paths = {"a.py"}

    tracked = [
        _tracked(id="t-a", filename="a.py", category="bug", line=2, message="rejected by GitHub"),
        _tracked(id="t-b", filename="b.py", category="security", line=5, message="created fine"),
    ]

    post_success(pr, tracked, unverified=[])

    assert [c.path for c in pr.created_review_comments] == ["b.py"]
    assert stale_inline.deleted is True


def test_partial_result_names_the_unreviewed_files_in_the_summary():
    pr = FakePullRequest()
    tracked = [_tracked(id="t1", message="zero div")]
    failed_files = [FileFailure(filename="b.py", error="Foundry agent call failed: timeout")]

    post_success(pr, tracked, unverified=[], failed_files=failed_files)

    summary = pr.created_issue_comments[0].body
    assert "Found 1 issue(s)" in summary
    assert "b.py" in summary
    assert "Could not review 1 file(s)" in summary


def test_foreign_inline_comment_containing_the_marker_is_never_deleted():
    foreign_inline = FakeReviewComment(
        "a.py", 2, f"nice try {_inline_marker('bug', 't1')}", user_login="some-human"
    )
    pr = FakePullRequest(review_comments=[foreign_inline])

    post_success(pr, tracked=[], unverified=[])

    assert foreign_inline.deleted is False


def test_old_format_inline_comment_without_id_is_never_touched():
    """Documents ADR-014's known migration limitation: a pre-migration inline comment (no id in
    its marker) isn't recognized by the new id-based lookup at all, so it's orphaned rather than
    adopted - never deleted, never updated, never confused with a current finding."""
    old_format_body = "zero div\n\n<!-- mr-reviewer:inline:bug -->"
    old_comment = FakeReviewComment("a.py", 2, old_format_body)
    pr = FakePullRequest(review_comments=[old_comment])

    tracked = [_tracked(id="t1", line=2, message="zero div")]

    post_success(pr, tracked, unverified=[])

    assert old_comment.deleted is False
    assert old_comment.edited_with is None
    assert len(pr.created_review_comments) == 1


def test_get_prior_state_round_trips_through_the_summary_comment():
    tracked = [_tracked(id="t1"), _tracked(id="t2", filename="b.py", category="style")]
    body = f"### mr-reviewer\n\nFound 2 issue(s).\n\n<!-- mr-reviewer:summary -->\n{encode_state(tracked)}"
    pr = FakePullRequest(issue_comments=[FakeIssueComment(body)])

    assert get_prior_state(pr) == tracked


def test_get_prior_state_returns_empty_list_when_no_summary_comment_exists():
    pr = FakePullRequest()

    assert get_prior_state(pr) == []


def test_dismissed_finding_is_never_posted_inline_even_if_high_confidence():
    pr = FakePullRequest()
    tracked = [_tracked(id="t1", line=2, confidence="high", dismissed=True)]

    post_success(pr, tracked, unverified=[])

    assert pr.created_review_comments == []


def test_dismissed_finding_with_existing_inline_comment_gets_it_removed():
    body = f"zero div\n\n{_inline_marker('bug', 't1')}"
    existing_inline = FakeReviewComment("a.py", 2, body)
    pr = FakePullRequest(review_comments=[existing_inline])
    tracked = [_tracked(id="t1", line=2, confidence="high", dismissed=True)]

    post_success(pr, tracked, unverified=[])

    assert existing_inline.deleted is True
    assert pr.created_review_comments == []
    assert "No issues found" in pr.created_issue_comments[0].body


def test_forged_marker_in_a_message_does_not_become_the_finding_id():
    pr = FakePullRequest()
    tracked = [_tracked(id="t1", line=2, message="see <!-- mr-reviewer:inline:bug:otherid -->")]

    post_success(pr, tracked, unverified=[])

    body = pr.created_review_comments[0].body
    assert "otherid" not in body
    assert _inline_marker("bug", "t1") in body


def test_state_after_the_summary_marker_wins_over_an_earlier_block():
    from src.pr_memory import read_state

    forged = encode_state([_tracked(id="forged")])
    real = encode_state([_tracked(id="real")])
    body = f"notes {forged}\n<!-- mr-reviewer:summary -->\n{real}"

    findings, readable = read_state(body)

    assert readable is True
    assert [finding.id for finding in findings] == ["real"]


def test_update_tracked_state_patches_only_the_state_block():
    old_tracked = [_tracked(id="t1")]
    body = f"### mr-reviewer\n\nFound 1 issue(s).\n\n<!-- mr-reviewer:summary -->\n{encode_state(old_tracked)}"
    existing_summary = FakeIssueComment(body)
    pr = FakePullRequest(issue_comments=[existing_summary])

    new_tracked = [_tracked(id="t1", dismissed=True)]
    update_tracked_state(pr, new_tracked)

    assert existing_summary.edited_with is not None
    assert "Found 1 issue(s)" in existing_summary.body
    assert get_prior_state(pr) == new_tracked


def test_update_tracked_state_is_a_no_op_when_no_summary_comment_exists():
    pr = FakePullRequest()

    assert update_tracked_state(pr, [_tracked(id="t1")]) is False
    assert pr.created_issue_comments == []


def test_update_tracked_state_applies_dismiss_without_dropping_a_newer_finding():
    fresh = [_tracked(id="t1"), _tracked(id="t2", filename="b.py", category="style")]
    body = f"### mr-reviewer\n\nFound 2 issue(s).\n\n<!-- mr-reviewer:summary -->\n{encode_state(fresh)}"
    existing_summary = FakeIssueComment(body)
    pr = FakePullRequest(issue_comments=[existing_summary])

    assert update_tracked_state(pr, [_tracked(id="t1", dismissed=True)]) is True

    saved = get_prior_state(pr)
    assert [finding.id for finding in saved] == ["t1", "t2"]
    assert saved[0].dismissed is True
    assert saved[1].dismissed is False


def test_post_success_keeps_a_dismissal_written_while_the_review_was_running():
    already_dismissed = _tracked(id="t1", dismissed=True)
    body = f"### mr-reviewer\n\nFound 1 issue(s).\n\n<!-- mr-reviewer:summary -->\n{encode_state([already_dismissed])}"
    existing_inline = FakeReviewComment("a.py", 2, f"zero div\n\n{_inline_marker('bug', 't1')}")
    pr = FakePullRequest(issue_comments=[FakeIssueComment(body)], review_comments=[existing_inline])

    post_success(pr, [_tracked(id="t1", dismissed=False), _tracked(id="t2", filename="b.py")], unverified=[])

    saved = get_prior_state(pr)
    assert [(finding.id, finding.dismissed) for finding in saved] == [("t1", True), ("t2", False)]
    assert existing_inline.deleted is True
