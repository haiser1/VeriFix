from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from app.config import Settings
from app.sandbox.diff_guard import DiffGuard, DiffGuardError, touches_sensitive_files

NEW_FILE_PATCH = """diff --git a/tests/test_smoke.py b/tests/test_smoke.py
new file mode 100644
--- /dev/null
+++ b/tests/test_smoke.py
@@ -0,0 +1,3 @@
+def test_smoke() -> None:
+    assert 1 + 1 == 2
+
"""

RECOUNT_PATCH = """diff --git a/app/main.py b/app/main.py
--- a/app/main.py
+++ b/app/main.py
@@ -1,7 +1,8 @@
 def add(a, b):
-    return a + b
+    return a + b
+
+
+def subtract(a, b):
+    return a - b
"""

MULTI_FILE_PATCH = """--- a/app/main.py
+++ b/app/main.py
@@ -1,2 +1,4 @@
 def add(a, b):
-    return a + b
+    return a + b
+
+
+def subtract(a, b):
+    return a - b
--- a/app/billing.py
+++ b/app/billing.py
@@ -1,2 +1,2 @@
 def total(value):
-    return value
+    return value * 2
"""

TRAVERSAL_PATCH = """diff --git a/../evil.py b/../evil.py
new file mode 100644
--- /dev/null
+++ b/../evil.py
@@ -0,0 +1 @@
+print("evil")
"""


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=repo,
        check=True,
        capture_output=True,
        text=True,
    )


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "Test User")
    files = {
        "app/main.py": "def add(a, b):\n    return a + b\n",
        "app/billing.py": "def total(value):\n    return value\n",
        "app/orders.py": "def total():\n    a = 1\n    b = 2\n    return a + b\nVALUE = 1\n",
    }
    for index in range(1, 7):
        files[f"f{index}.py"] = f"value_{index} = {index}\n"
    for name, content in files.items():
        path = repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "initial")
    return repo


@pytest.fixture
def guard() -> DiffGuard:
    return DiffGuard(Settings(workspace_root="/tmp/verifix-tests", diff_max_files=5))


def _diff_for(repo: Path, changes: dict[str, str]) -> str:
    for name, content in changes.items():
        (repo / name).write_text(content, encoding="utf-8")
    diff = _git(repo, "diff", "--").stdout
    _git(repo, "checkout", "--", ".")
    return diff


def test_scrubbed_context_is_restored_from_repository(repo: Path, guard: DiffGuard) -> None:
    main = repo / "app" / "main.py"
    main.write_text(
        'def add(a, b):\n    return a + b\n\nCONTACT = "public@example.com"\n',
        encoding="utf-8",
    )
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "email fixture")
    patch = (
        "--- a/app/main.py\n"
        "+++ b/app/main.py\n"
        "@@ -1,4 +1,4 @@\n"
        " def add(a, b):\n"
        "-    return a + b\n"
        "+    return a + b + 1\n"
        " \n"
        ' CONTACT = "[REDACTED_EMAIL]"\n'
    )

    validation = guard.validate(repo, patch)

    assert validation.passed is True, validation.errors
    guard.apply(repo, patch)
    text = main.read_text(encoding="utf-8")
    assert "return a + b + 1" in text
    assert "public@example.com" in text


def test_valid_patch_passes(repo: Path, guard: DiffGuard) -> None:
    patch = _diff_for(
        repo,
        {
            "app/main.py": (
                "def add(a, b):\n    return a + b\n\n\ndef subtract(a, b):\n    return a - b\n"
            )
        },
    )

    validation = guard.validate(repo, patch)

    assert validation.passed is True
    assert validation.files_changed == ("app/main.py",)
    assert validation.additions == 4
    assert validation.deletions == 0
    assert validation.errors == ()


def test_hunk_counts_and_final_newline_are_normalized(repo: Path, guard: DiffGuard) -> None:
    patch = RECOUNT_PATCH.rstrip("\n")
    validation = guard.validate(repo, patch)

    assert validation.passed is True, validation.errors
    assert validation.files_changed == ("app/main.py",)

    guard.apply(repo, patch)
    assert "def subtract" in (repo / "app/main.py").read_text(encoding="utf-8")


def test_hunk_without_trailing_context_applies(repo: Path, guard: DiffGuard) -> None:
    patch = (
        "--- a/app/orders.py\n"
        "+++ b/app/orders.py\n"
        "@@ -2,3 +2,3 @@\n"
        "     a = 1\n"
        "     b = 2\n"
        "-    return a + b\n"
        "+    return a + b + 1\n"
    )

    validation = guard.validate(repo, patch)

    assert validation.passed is True, validation.errors
    guard.apply(repo, patch)
    assert "return a + b + 1" in (repo / "app" / "orders.py").read_text(encoding="utf-8")


def test_multi_file_patch_without_git_headers_is_normalized(repo: Path, guard: DiffGuard) -> None:
    validation = guard.validate(repo, MULTI_FILE_PATCH)

    assert validation.passed is True, validation.errors
    assert set(validation.files_changed) == {"app/main.py", "app/billing.py"}

    guard.apply(repo, MULTI_FILE_PATCH)
    assert "def subtract" in (repo / "app/main.py").read_text(encoding="utf-8")
    assert "value * 2" in (repo / "app/billing.py").read_text(encoding="utf-8")


def test_apply_writes_valid_patch(repo: Path, guard: DiffGuard) -> None:
    patch = _diff_for(
        repo,
        {"app/main.py": "def add(a, b):\n    return a + b\n\n\ndef double(a):\n    return a * 2\n"},
    )
    assert guard.validate(repo, patch).passed

    guard.apply(repo, patch)

    content = (repo / "app/main.py").read_text(encoding="utf-8")
    assert "def double(a):" in content


def test_syntax_error_is_rejected(repo: Path, guard: DiffGuard) -> None:
    patch = _diff_for(repo, {"app/main.py": "def add(a, b):\n    return a +\n"})

    validation = guard.validate(repo, patch)

    assert validation.passed is False
    assert any("app/main.py" in error for error in validation.errors)


def test_more_than_five_files_is_rejected(repo: Path, guard: DiffGuard) -> None:
    changes = {f"f{index}.py": f"value_{index} = {index}\n# changed\n" for index in range(1, 7)}
    patch = _diff_for(repo, changes)

    validation = guard.validate(repo, patch)

    assert validation.passed is False
    assert any("limit is 5" in error for error in validation.errors)


def test_new_file_patch_passes_and_applies(repo: Path, guard: DiffGuard) -> None:
    validation = guard.validate(repo, NEW_FILE_PATCH)

    assert validation.passed is True, validation.errors
    assert validation.files_changed == ("tests/test_smoke.py",)
    assert validation.additions == 3

    guard.apply(repo, NEW_FILE_PATCH)
    assert "assert 1 + 1 == 2" in (repo / "tests/test_smoke.py").read_text(encoding="utf-8")


def test_path_traversal_is_rejected(repo: Path, guard: DiffGuard) -> None:
    validation = guard.validate(repo, TRAVERSAL_PATCH)
    assert validation.passed is False


def test_apply_rejects_unchecked_patch(repo: Path, guard: DiffGuard) -> None:
    with pytest.raises(DiffGuardError, match="git apply"):
        guard.apply(repo, "not a patch")


def test_empty_and_oversized_patches_are_rejected(repo: Path) -> None:
    guard = DiffGuard(Settings(workspace_root="/tmp/verifix-tests", max_patch_bytes=10))
    assert guard.validate(repo, "   ").passed is False
    assert guard.validate(repo, "x" * 11).passed is False


def test_requires_git_checkout(tmp_path: Path, guard: DiffGuard) -> None:
    validation = guard.validate(tmp_path, NEW_FILE_PATCH)
    assert validation.passed is False
    assert "not a git checkout" in validation.errors[0]


def test_sensitive_file_detection() -> None:
    assert touches_sensitive_files(["app/auth/service.py"])
    assert touches_sensitive_files(["services/oauth/callback.py"])
    assert touches_sensitive_files(["migrations/0001_init.py"])
    assert touches_sensitive_files(["app/session_store.py"])
    assert touches_sensitive_files(["src/Auth/Login.py"])
    assert not touches_sensitive_files(["app/billing.py", "tests/test_billing.py"])
