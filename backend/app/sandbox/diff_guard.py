"""Static patch guardrails before any test execution.

A patch is only accepted when:
- it applies cleanly with ``git apply --check``
- it changes at most 5 files
- every changed ``.py`` file parses with Python's ``ast.parse``
- no path escapes the repository, touches ``.git``, or introduces symlinks
"""

from __future__ import annotations

import ast
import logging
import os
import shutil
import subprocess
import tempfile
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from app.config import Settings

logger = logging.getLogger(__name__)

_SENSITIVE_PATH_TOKENS = (
    "auth",
    "oauth",
    "login",
    "session",
    "security",
    "password",
    "passwd",
    "secret",
    "migration",
    "alembic",
)


class DiffGuardError(RuntimeError):
    """Raised when a patch is unsafe or cannot be applied."""


@dataclass(frozen=True)
class DiffValidation:
    passed: bool
    files_changed: tuple[str, ...] = ()
    additions: int = 0
    deletions: int = 0
    errors: tuple[str, ...] = ()


def touches_sensitive_files(files_changed: Sequence[str]) -> bool:
    """Auth and migration changes force a Draft PR regardless of confidence."""
    for filename in files_changed:
        parts = filename.replace("\\", "/").lower().split("/")
        if any(token in part for token in _SENSITIVE_PATH_TOKENS for part in parts):
            return True
    return False


class DiffGuard:
    def __init__(self, settings: Settings) -> None:
        self._settings = settings

    def validate(self, repo_dir: str | Path, patch_diff: str) -> DiffValidation:
        repo = Path(repo_dir).resolve()
        if not patch_diff or not patch_diff.strip():
            return DiffValidation(passed=False, errors=("Patch is empty",))
        if len(patch_diff.encode("utf-8")) > self._settings.max_patch_bytes:
            return DiffValidation(
                passed=False,
                errors=(
                    f"Patch exceeds the {self._settings.max_patch_bytes} byte limit",
                ),
            )
        if not repo.is_dir() or not (repo / ".git").exists():
            return DiffValidation(
                passed=False,
                errors=(f"Repository directory is not a git checkout: {repo}",),
            )
        try:
            return self._validate(repo, patch_diff)
        except DiffGuardError as exc:
            return DiffValidation(passed=False, errors=(str(exc),))

    def apply(self, repo_dir: str | Path, patch_diff: str) -> None:
        repo = Path(repo_dir).resolve()
        check = self._git(["apply", "--check", "--whitespace=nowarn", "-"], repo, patch_diff)
        if check.returncode != 0:
            raise DiffGuardError(f"git apply --check failed: {check.stderr.strip()}")
        applied = self._git(["apply", "--whitespace=nowarn", "-"], repo, patch_diff)
        if applied.returncode != 0:
            raise DiffGuardError(f"git apply failed: {applied.stderr.strip()}")

    def _validate(self, repo: Path, patch_diff: str) -> DiffValidation:
        check = self._git(
            ["apply", "--check", "--whitespace=nowarn", "-"], repo, patch_diff
        )
        if check.returncode != 0:
            return DiffValidation(
                passed=False,
                errors=(f"git apply --check failed: {check.stderr.strip()}",),
            )

        numstat = self._git(["apply", "--numstat", "-"], repo, patch_diff)
        if numstat.returncode != 0:
            return DiffValidation(
                passed=False,
                errors=(f"Could not stat patch: {numstat.stderr.strip()}",),
            )

        entries = [line for line in numstat.stdout.splitlines() if line.strip()]
        if not entries:
            return DiffValidation(passed=False, errors=("Patch changes no files",))
        if len(entries) > self._settings.diff_max_files:
            return DiffValidation(
                passed=False,
                errors=(
                    f"Patch changes {len(entries)} files; limit is "
                    f"{self._settings.diff_max_files}",
                ),
            )

        additions = 0
        deletions = 0
        for entry in entries:
            parts = entry.split("\t")
            if len(parts) < 3:
                return DiffValidation(
                    passed=False,
                    errors=(f"Unsupported numstat entry: {entry}",),
                )
            if parts[0] == "-" or parts[1] == "-":
                return DiffValidation(
                    passed=False,
                    errors=("Binary patches are not allowed",),
                )
            additions += _parse_int(parts[0])
            deletions += _parse_int(parts[1])

        temp_parent = Path(tempfile.mkdtemp(prefix="verifix-diff-"))
        worktree = temp_parent / "wt"
        worktree_added = False
        try:
            added = self._git(
                ["worktree", "add", "--detach", str(worktree), "HEAD"], repo
            )
            if added.returncode != 0:
                return DiffValidation(
                    passed=False,
                    errors=(f"Could not create validation worktree: {added.stderr.strip()}",),
                )
            worktree_added = True

            applied = self._git(
                ["apply", "--index", "--whitespace=nowarn", "-"], worktree, patch_diff
            )
            if applied.returncode != 0:
                return DiffValidation(
                    passed=False,
                    errors=(f"Patch failed in validation worktree: {applied.stderr.strip()}",),
                )

            staged = self._git(
                ["diff", "--cached", "--name-only", "-z", "--"], worktree
            )
            if staged.returncode != 0:
                return DiffValidation(
                    passed=False,
                    errors=(f"Could not list patched files: {staged.stderr.strip()}",),
                )
            files_changed = tuple(path for path in staged.stdout.split("\0") if path)

            errors = _path_errors(files_changed)
            if len(files_changed) > self._settings.diff_max_files:
                errors.append(
                    f"Patch changes {len(files_changed)} files; limit is "
                    f"{self._settings.diff_max_files}"
                )

            summary = self._git(["diff", "--cached", "--summary", "--"], worktree)
            if "120000" in summary.stdout or "160000" in summary.stdout:
                errors.append("Symlink and submodule changes are not allowed")

            for filename in files_changed:
                if not filename.endswith(".py"):
                    continue
                full_path = worktree / filename
                if full_path.is_symlink():
                    errors.append(f"Symlink target is not allowed: {filename}")
                    continue
                if not full_path.is_file():
                    continue
                try:
                    ast.parse(full_path.read_bytes(), filename=filename)
                except (SyntaxError, ValueError, OSError) as exc:
                    errors.append(f"{filename}: {exc}")

            return DiffValidation(
                passed=not errors,
                files_changed=files_changed,
                additions=additions,
                deletions=deletions,
                errors=tuple(errors),
            )
        finally:
            if worktree_added:
                self._git(["worktree", "remove", "--force", str(worktree)], repo)
            shutil.rmtree(temp_parent, ignore_errors=True)
            self._git(["worktree", "prune"], repo)

    def _git(
        self,
        args: list[str],
        cwd: Path,
        input_text: str | None = None,
    ) -> subprocess.CompletedProcess[str]:
        try:
            return subprocess.run(
                ["git", *args],
                cwd=str(cwd),
                input=input_text,
                text=True,
                capture_output=True,
                timeout=self._settings.git_timeout_seconds,
                check=False,
                env={**os.environ, "GIT_TERMINAL_PROMPT": "0"},
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise DiffGuardError(f"git command failed to run: {exc}") from exc


def _parse_int(value: str) -> int:
    try:
        return int(value)
    except ValueError:
        return 0


def _path_errors(files_changed: tuple[str, ...]) -> list[str]:
    errors: list[str] = []
    for filename in files_changed:
        if "\\" in filename:
            errors.append(f"Backslash path is not allowed: {filename}")
            continue
        path = PurePosixPath(filename)
        if path.is_absolute() or ".." in path.parts or not path.parts:
            errors.append(f"Path traversal is not allowed: {filename}")
            continue
        if path.parts[0] == ".git" or ".git" in path.parts:
            errors.append(f"Git metadata cannot be modified: {filename}")
    return errors
