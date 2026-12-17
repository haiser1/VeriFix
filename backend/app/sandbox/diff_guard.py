"""Static patch guardrails before any test execution.

A patch is only accepted when:
- it applies cleanly with ``git apply --check``
- it changes at most 5 files
- every changed ``.py`` file parses with Python's ``ast.parse``
- no path escapes the repository, touches ``.git``, or introduces symlinks
"""

from __future__ import annotations

import ast
import contextlib
import logging
import os
import re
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
                errors=(f"Patch exceeds the {self._settings.max_patch_bytes} byte limit",),
            )
        if not repo.is_dir() or not (repo / ".git").exists():
            return DiffValidation(
                passed=False,
                errors=(f"Repository directory is not a git checkout: {repo}",),
            )
        patch_diff = _repair_scrubbed_context(repo, _normalize_patch(patch_diff))
        try:
            return self._validate(repo, patch_diff)
        except DiffGuardError as exc:
            return DiffValidation(passed=False, errors=(str(exc),))

    def apply(self, repo_dir: str | Path, patch_diff: str) -> None:
        repo = Path(repo_dir).resolve()
        patch_diff = _repair_scrubbed_context(repo, _normalize_patch(patch_diff))
        check = self._git(
            [
                "apply",
                "--check",
                "--recount",
                "--unidiff-zero",
                "--whitespace=nowarn",
                "-",
            ],
            repo,
            patch_diff,
        )
        if check.returncode != 0:
            raise DiffGuardError(f"git apply --check failed: {check.stderr.strip()}")
        applied = self._git(
            ["apply", "--recount", "--unidiff-zero", "--whitespace=nowarn", "-"],
            repo,
            patch_diff,
        )
        if applied.returncode != 0:
            raise DiffGuardError(f"git apply failed: {applied.stderr.strip()}")

    def _validate(self, repo: Path, patch_diff: str) -> DiffValidation:
        check = self._git(
            [
                "apply",
                "--check",
                "--recount",
                "--unidiff-zero",
                "--whitespace=nowarn",
                "-",
            ],
            repo,
            patch_diff,
        )
        if check.returncode != 0:
            return DiffValidation(
                passed=False,
                errors=(f"git apply --check failed: {check.stderr.strip()}",),
            )

        numstat = self._git(["apply", "--numstat", "--recount", "-"], repo, patch_diff)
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
                    f"Patch changes {len(entries)} files; limit is {self._settings.diff_max_files}",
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
            added = self._git(["worktree", "add", "--detach", str(worktree), "HEAD"], repo)
            if added.returncode != 0:
                return DiffValidation(
                    passed=False,
                    errors=(f"Could not create validation worktree: {added.stderr.strip()}",),
                )
            worktree_added = True

            applied = self._git(
                [
                    "apply",
                    "--index",
                    "--recount",
                    "--unidiff-zero",
                    "--whitespace=nowarn",
                    "-",
                ],
                worktree,
                patch_diff,
            )
            if applied.returncode != 0:
                return DiffValidation(
                    passed=False,
                    errors=(f"Patch failed in validation worktree: {applied.stderr.strip()}",),
                )

            staged = self._git(["diff", "--cached", "--name-only", "-z", "--"], worktree)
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


_REDACTION = re.compile(r"\[REDACTED(?:_[A-Z0-9_]+)?\]")
_HUNK = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+")


def _repair_scrubbed_context(repo: Path, patch_diff: str) -> str:
    """Restore scrubbed context/removed lines from the repository before applying."""
    lines = patch_diff.splitlines()
    cache: dict[str, list[str] | None] = {}
    repaired: list[str] = []
    current_path: str | None = None
    old_line = 0
    for line in lines:
        if line.startswith("+++ "):
            target = line[4:].split("\t", 1)[0]
            if target.startswith("b/"):
                target = target[2:]
            current_path = None if target == "/dev/null" else target
            repaired.append(line)
            continue
        if line.startswith("@@ "):
            match = _HUNK.match(line)
            if match:
                old_line = int(match.group(1))
            repaired.append(line)
            continue
        if not current_path or line[:1] not in (" ", "-", "+"):
            repaired.append(line)
            continue
        if _REDACTION.search(line):
            file_lines = _repo_lines(repo, current_path, cache)
            if file_lines:
                actual = _match_scrubbed_line(file_lines, line[1:], old_line)
                if actual is not None:
                    line = f"{line[0]}{actual}"
        repaired.append(line)
        if line[:1] in (" ", "-"):
            old_line += 1
    return "\n".join(repaired) + ("\n" if repaired else "")


def _repo_lines(repo: Path, path: str, cache: dict[str, list[str] | None]) -> list[str] | None:
    if path in cache:
        return cache[path]
    cache[path] = None
    candidate = (repo / path).resolve()
    if candidate.is_relative_to(repo) and candidate.is_file() and not candidate.is_symlink():
        with contextlib.suppress(OSError):
            cache[path] = candidate.read_text(encoding="utf-8", errors="replace").splitlines()
    return cache[path]


def _match_scrubbed_line(file_lines: list[str], content: str, expected_line: int) -> str | None:
    parts = _REDACTION.split(content)
    pattern = "".join(
        re.escape(part) + (".*?" if index < len(parts) - 1 else "")
        for index, part in enumerate(parts)
    )
    matcher = re.compile(f"^{pattern}$")
    matches = [
        (line_number, line)
        for line_number, line in enumerate(file_lines, start=1)
        if matcher.match(line)
    ]
    if not matches:
        return None
    return min(matches, key=lambda item: abs(item[0] - expected_line))[1]


def _normalize_patch(patch_diff: str) -> str:
    lines = patch_diff.splitlines()
    normalized: list[str] = []
    header_pending = False
    for index, line in enumerate(lines):
        if line.startswith("diff --git "):
            header_pending = True
        elif (
            line.startswith("--- ")
            and index + 1 < len(lines)
            and lines[index + 1].startswith("+++ ")
        ):
            if not header_pending:
                old = line[4:].split("\t", 1)[0]
                new = lines[index + 1][4:].split("\t", 1)[0]
                old_path = old[2:] if old.startswith("a/") else old
                new_path = new[2:] if new.startswith("b/") else new
                git_old = f"a/{new_path}" if old_path == "/dev/null" else f"a/{old_path}"
                git_new = f"b/{old_path}" if new_path == "/dev/null" else f"b/{new_path}"
                if git_old.startswith("a/") and git_new.startswith("b/"):
                    normalized.append(f"diff --git {git_old} {git_new}")
            header_pending = False
        normalized.append(line)
    result = "\n".join(normalized)
    return result if result.endswith("\n") else f"{result}\n"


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
