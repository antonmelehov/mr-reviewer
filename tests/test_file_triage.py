from src.file_triage import triage_files
from src.trigger import FilePatch


def test_triage_skips_known_lockfile():
    files = [
        FilePatch(filename="package-lock.json", patch="@@ -1 +1 @@\n-a\n+b"),
        FilePatch(filename="src/app.py", patch="@@ -1 +1 @@\n-old\n+new"),
    ]

    result = triage_files(files)

    assert result.touched_files == ["src/app.py"]
    assert "package-lock.json" not in result.diff_text
    assert "--- a/src/app.py" in result.diff_text


def test_triage_skips_binary_file_with_no_patch():
    files = [FilePatch(filename="assets/logo.png", patch=None)]

    result = triage_files(files)

    assert result.touched_files == []
    assert result.diff_text == ""


def test_triage_skips_generated_path():
    files = [
        FilePatch(filename="dist/bundle.js", patch="@@ -1 +1 @@\n-a\n+b"),
        FilePatch(filename="src/app.py", patch="@@ -1 +1 @@\n-old\n+new"),
    ]

    result = triage_files(files)

    assert result.touched_files == ["src/app.py"]


def test_triage_keeps_ordinary_code_file_unchanged():
    files = [FilePatch(filename="src/app.py", patch="@@ -1 +1 @@\n-old\n+new")]

    result = triage_files(files)

    assert result.touched_files == ["src/app.py"]
    assert result.diff_text == "--- a/src/app.py\n+++ b/src/app.py\n@@ -1 +1 @@\n-old\n+new"


def test_triage_all_files_skipped_leaves_empty_result():
    files = [
        FilePatch(filename="package-lock.json", patch="@@ -1 +1 @@\n-a\n+b"),
        FilePatch(filename="yarn.lock", patch="@@ -1 +1 @@\n-a\n+b"),
    ]

    result = triage_files(files)

    assert result.touched_files == []
    assert result.diff_text == ""
