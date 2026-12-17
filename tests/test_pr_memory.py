from src.diff_review import Finding
from src.pr_memory import (
    ContinuityVerdict,
    TrackedFinding,
    decode_state,
    encode_state,
    merge_findings,
    read_state,
)
from src.skeptic import VerifiedFinding


def _tracked(
    id="t1", filename="a.py", category="bug", line=1, severity="high", message="msg", confidence="high",
    reasoning=None, dismissed=False,
):
    return TrackedFinding(
        id=id, file=filename, category=category, severity=severity, message=message, line=line, confidence=confidence,
        reasoning=reasoning, dismissed=dismissed,
    )


def _verified(finding, confirmed=True, confidence="high", reasoning="ok"):
    return VerifiedFinding(finding=finding, confirmed=confirmed, confidence=confidence, reasoning=reasoning)


def test_encode_decode_round_trip():
    tracked = [_tracked(id="t1"), _tracked(id="t2", filename="b.py", category="style", confidence="low")]

    body = f"### mr-reviewer\n\nsome text\n\n<!-- mr-reviewer:summary -->\n{encode_state(tracked)}"
    decoded = decode_state(body)

    assert decoded == tracked


def test_encode_decode_round_trip_with_arrow_in_message():
    tracked = [_tracked(id="t1", message="this breaks if x --> y happens")]

    body = f"<!-- mr-reviewer:summary -->\n{encode_state(tracked)}"
    decoded = decode_state(body)

    assert decoded == tracked
    assert decoded[0].message == "this breaks if x --> y happens"


def test_decode_returns_empty_list_when_no_state_block_present():
    body = "### mr-reviewer\n\nNo issues found.\n\n<!-- mr-reviewer:summary -->"
    assert decode_state(body) == []
    assert read_state(body) == ([], True)


def test_decode_returns_empty_list_for_corrupted_base64():
    # "QQQ" passes the state block's regex (valid base64 alphabet) but has invalid padding,
    # so this exercises the base64-decode failure itself, not just a regex non-match.
    assert decode_state("<!-- mr-reviewer:state:QQQ -->") == []
    assert read_state("<!-- mr-reviewer:state:QQQ -->") == ([], False)


def test_decode_returns_empty_list_for_invalid_json():
    import base64

    bad_b64 = base64.b64encode(b"not json at all").decode("ascii")
    assert decode_state(f"<!-- mr-reviewer:state:{bad_b64} -->") == []
    assert read_state(f"<!-- mr-reviewer:state:{bad_b64} -->")[1] is False


def test_decode_returns_empty_list_for_unexpected_shape():
    import base64
    import json

    bad_b64 = base64.b64encode(json.dumps({"findings": [{"id": "t1"}]}).encode()).decode("ascii")
    assert decode_state(f"<!-- mr-reviewer:state:{bad_b64} -->") == []
    assert read_state(f"<!-- mr-reviewer:state:{bad_b64} -->")[1] is False


def test_merge_drops_a_resolved_continuity_finding():
    tracked = _tracked(id="t1")
    verdict = ContinuityVerdict(persisted=tracked, still_present=False, confidence=None, line=None, reasoning="fixed")

    result = merge_findings([], [verdict])

    assert result == []


def test_merge_carries_forward_a_still_present_finding_with_updates():
    tracked = _tracked(id="t1", line=10, confidence="medium")
    verdict = ContinuityVerdict(persisted=tracked, still_present=True, confidence="high", line=15, reasoning="still here")

    result = merge_findings([], [verdict])

    assert result == [
        TrackedFinding(
            id="t1", file="a.py", category="bug", severity="high", message="msg", line=15, confidence="high",
            reasoning="still here",
        )
    ]


def test_merge_carries_forward_unchanged_when_continuity_unknown():
    tracked = _tracked(id="t1", line=10, confidence="medium")
    verdict = ContinuityVerdict(persisted=tracked, still_present=None, confidence=None, line=None, reasoning=None)

    result = merge_findings([], [verdict])

    assert result == [tracked]


def test_merge_assigns_a_fresh_id_to_a_new_confirmed_finding():
    finding = Finding(category="bug", file="a.py", line=1, severity="high", message="new bug")
    verdict = _verified(finding)

    result = merge_findings([verdict], [])

    assert len(result) == 1
    assert result[0].id
    assert result[0].file == "a.py"
    assert result[0].category == "bug"
    assert result[0].confidence == "high"


def test_merge_drops_disproved_and_unverified_new_findings():
    disproved = _verified(Finding(category="bug", file="a.py", line=1, severity="high", message="x"), confirmed=False, confidence=None)
    unverified = _verified(Finding(category="style", file="b.py", line=2, severity="low", message="y"), confirmed=None, confidence=None)

    result = merge_findings([disproved, unverified], [])

    assert result == []


def test_merge_drops_a_new_finding_colliding_with_a_continuing_one():
    tracked = _tracked(id="t1", filename="a.py", category="bug")
    continuity = ContinuityVerdict(persisted=tracked, still_present=True, confidence="high", line=1, reasoning="still here")
    new_duplicate = _verified(Finding(category="bug", file="a.py", line=5, severity="high", message="rediscovered"))

    result = merge_findings([new_duplicate], [continuity])

    assert len(result) == 1
    assert result[0].id == "t1"


def test_merge_keeps_a_new_finding_in_a_different_category_from_a_continuing_one():
    tracked = _tracked(id="t1", filename="a.py", category="bug")
    continuity = ContinuityVerdict(persisted=tracked, still_present=True, confidence="high", line=1, reasoning="still here")
    new_different = _verified(Finding(category="style", file="a.py", line=5, severity="low", message="different issue"))

    result = merge_findings([new_different], [continuity])

    assert len(result) == 2
    assert {f.category for f in result} == {"bug", "style"}


def test_reasoning_and_dismissed_round_trip():
    tracked = [_tracked(id="t1", reasoning="this is a real null deref", dismissed=True)]

    body = f"<!-- mr-reviewer:summary -->\n{encode_state(tracked)}"
    decoded = decode_state(body)

    assert decoded == tracked
    assert decoded[0].reasoning == "this is a real null deref"
    assert decoded[0].dismissed is True


def test_old_format_state_without_reasoning_or_dismissed_decodes_with_defaults():
    import base64
    import json

    old_shape = {
        "findings": [
            {"id": "t1", "file": "a.py", "category": "bug", "severity": "high", "message": "msg", "line": 1, "confidence": "high"}
        ]
    }
    b64 = base64.b64encode(json.dumps(old_shape).encode()).decode("ascii")

    decoded = decode_state(f"<!-- mr-reviewer:state:{b64} -->")

    assert decoded == [_tracked(id="t1")]
    assert decoded[0].reasoning is None
    assert decoded[0].dismissed is False


def test_merge_assigns_fresh_id_and_carries_reasoning_for_a_new_confirmed_finding():
    finding = Finding(category="bug", file="a.py", line=1, severity="high", message="new bug")
    verdict = _verified(finding, reasoning="genuinely divides by zero")

    result = merge_findings([verdict], [])

    assert len(result) == 1
    assert result[0].reasoning == "genuinely divides by zero"
    assert result[0].dismissed is False


def test_merge_passes_dismissed_findings_through_unchanged():
    dismissed = _tracked(id="t-dismissed", dismissed=True, reasoning="human said false positive")

    result = merge_findings([], [], dismissed=[dismissed])

    assert result == [dismissed]
