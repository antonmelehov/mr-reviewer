# Spec: file-triage

Capability: given the touched-files list from [mr-trigger](mr-trigger.md), drop files that can't produce a meaningful finding (lockfiles, generated/vendored files, binary files, pure docs) before they reach [diff-review](diff-review.md). Does not classify severity or content of a change — only whether a file is reviewed at all.

Context: [ADR-010](../adrs/adr-010-file-triage.md) (file triage, heuristic-only, binary skip/review decision).

## Requirements
1. Triage runs on the per-file patch data (`files: list[FilePatch]`) produced by mr-trigger, before diff-review runs. It does not change what mr-trigger fetches.
2. Each touched file is classified `skip` or `review` using a fixed, path/extension-based rule set — no model call is made to classify files ([ADR-010](../adrs/adr-010-file-triage.md)).
3. The rule set skips, at minimum: known lockfiles (e.g. `package-lock.json`, `poetry.lock`, `Pipfile.lock`, `yarn.lock`), common generated/build output paths (e.g. `dist/`, `build/`, `node_modules/`), any file with no patch content (binary files, per `trigger.py`'s existing `patch: None` case), and pure docs: `.md`, `.rst`, `.adoc`, and anything under a `docs/` directory. A code file under `docs/` is skipped too — the rule is path-based, not "this file looks like prose."
4. Files classified `skip` are removed from the kept-files list passed to diff-review. Files classified `review` are passed through unchanged, as individual per-file patches — diff-review consumes each file's patch independently ([ADR-011](../adrs/adr-011-fan-out-per-file.md)), not a single joined diff string.
5. Every triage decision is logged: which files were skipped, and why (which rule matched).
6. If every touched file in a PR is classified `skip`, diff-review still runs (with an empty file list) rather than being bypassed entirely — the PR still gets a "no findings"-style confirmation per [comment-posting.md](comment-posting.md) requirement 4.
7. Triage never classifies a file as `skip` based on its content (only path/extension and patch presence) — it does not open or inspect file contents beyond what mr-trigger already fetched.

## Scenarios

**Lockfile is skipped**
- Given a PR touches `package-lock.json` and `src/app.py`
- When file-triage runs
- Then `package-lock.json` is dropped from the kept-files list; `src/app.py` passes through unchanged as its own per-file patch

**Binary file is skipped**
- Given a PR touches a binary file with no patch (e.g. `assets/logo.png`)
- When file-triage runs
- Then the file is classified `skip` and dropped, consistent with it having no reviewable diff content

**All touched files are skipped**
- Given a PR touches only `package-lock.json` and `yarn.lock`
- When file-triage runs
- Then both are dropped, and diff-review still runs with an empty touched-files list, producing a "no findings" result rather than no run at all

**Docs file is skipped**
- Given a PR touches `README.md` and `docs/guide.md` and `docs/example.py`
- When file-triage runs
- Then all three are classified `skip` with reason `pure docs`

**Ordinary code file is untouched by triage**
- Given a PR touches `src/app.py` with a normal code change
- When file-triage runs
- Then the file is classified `review` and passed to diff-review with its diff content unchanged

## Definition of Done
- [x] A PR touching a known lockfile and a normal code file results in the lockfile being dropped and the code file passed through unchanged
- [x] A binary file with no patch is classified `skip`
- [x] A PR where every touched file is skipped still produces a diff-review run (empty file list, not a bypassed run) — `triage_files` returns an empty `TriageResult` rather than raising, and `main.py` always calls `run_review` with whatever triage returns
- [x] Every skip decision is logged with the matching rule/reason
- [x] No model/Foundry call is made as part of triage
