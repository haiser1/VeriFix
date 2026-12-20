"""Static patch guardrails before any test execution.

A patch is only accepted when:
- it applies cleanly with ``git apply --check``
- it changes at most 5 files
- every changed ``.py`` file parses with Python's ``ast.parse``
- no path escapes the repository, touches ``.git``, or introduces symlinks
- it does not touch a protected path (the active reproduction test)
"""

from __future__ import annotations

import ast
import contextlib
import difflib
import logging
import os
import re
import shutil
import subprocess
import tempfile
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any

from app.config import Settings

logger = logging.getLogger(__name__)

# A reanchored hunk may only move this far from the line the patch claimed.
_MAX_REANCHOR_LINE_DELTA = 100
# A hunk must keep this many surrounding context lines matching at its new
# position. One line is too generic (it matches almost anywhere), so the
# default is two; a hunk that removes two or more lines is anchored by the
# removed lines themselves and needs only one context line.
_MIN_REANCHOR_CONTEXT_LINES = 2
_MIN_REANCHOR_CONTEXT_LINES_WITH_REMOVAL = 1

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
    reanchored: bool = False
    reanchor_details: tuple[dict[str, Any], ...] = ()
    applied_diff: str = ""


def touches_sensitive_files(files_changed: Sequence[str]) -> bool:
    """Auth and migration changes force a Draft PR regardless of confidence."""
    for filename in files_changed:
        parts = filename.replace("\\", "/").lower().split("/")
        if any(token in part for token in _SENSITIVE_PATH_TOKENS for part in parts):
            return True
    return False


class DiffGuard:
    def __init__(self, settings: Settings, protected_paths: Sequence[str] = ()) -> None:
        self._settings = settings
        self._protected_paths = frozenset(
            _normalize_repo_path(path) for path in protected_paths if path
        )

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
        protected_error = self._protected_path_error(patch_diff)
        if protected_error is not None:
            return DiffValidation(passed=False, errors=(protected_error,))
        prepared, reanchor = self._prepare_patch(repo, patch_diff)
        try:
            validation = self._validate(repo, prepared)
        except DiffGuardError as exc:
            return DiffValidation(passed=False, errors=(str(exc),))
        if not validation.passed:
            return validation
        return DiffValidation(
            passed=True,
            files_changed=validation.files_changed,
            additions=validation.additions,
            deletions=validation.deletions,
            errors=(),
            reanchored=reanchor["reanchored"],
            reanchor_details=reanchor["hunks"],
            applied_diff=prepared,
        )

    def apply(self, repo_dir: str | Path, patch_diff: str) -> None:
        repo = Path(repo_dir).resolve()
        protected_error = self._protected_path_error(patch_diff)
        if protected_error is not None:
            raise DiffGuardError(protected_error)
        prepared, _ = self._prepare_patch(repo, patch_diff)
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
            prepared,
        )
        if check.returncode != 0:
            raise DiffGuardError(f"git apply --check failed: {check.stderr.strip()}")
        applied = self._git(
            ["apply", "--recount", "--unidiff-zero", "--whitespace=nowarn", "-"],
            repo,
            prepared,
        )
        if applied.returncode != 0:
            raise DiffGuardError(f"git apply failed: {applied.stderr.strip()}")

    def _protected_path_error(self, patch_diff: str) -> str | None:
        if not self._protected_paths:
            return None
        touched = sorted(_patch_target_paths(patch_diff) & self._protected_paths)
        if touched:
            return "Patch must not modify the protected path(s): " + ", ".join(touched)
        return None

    def _prepare_patch(self, repo: Path, patch_diff: str) -> tuple[str, dict[str, Any]]:
        prepared = _repair_scrubbed_context(repo, _normalize_patch(patch_diff))
        check = self._git(
            ["apply", "--check", "--recount", "--unidiff-zero", "--whitespace=nowarn", "-"],
            repo,
            prepared,
        )
        if check.returncode == 0:
            return prepared, {"reanchored": False, "hunks": ()}
        reanchored, details = _reanchor_patch(repo, prepared)
        return reanchored, {"reanchored": bool(details), "hunks": tuple(details)}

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


_HUNK_HEADER = re.compile(r"^@@ -(\d+)(?:,\d+)? \+\d+(?:,\d+)? @@")


@dataclass(frozen=True)
class _HunkBlock:
    old_line: int
    leading: tuple[str, ...]
    removed: tuple[str, ...]
    added: tuple[str, ...]
    trailing: tuple[str, ...]


@dataclass(frozen=True)
class _FileHunk:
    blocks: tuple[_HunkBlock, ...]


@dataclass(frozen=True)
class _FilePatch:
    path: str
    hunks: tuple[_FileHunk, ...]


def _reanchor_patch(repo: Path, patch_diff: str) -> tuple[str, list[dict[str, Any]]]:
    """Re-anchor hunks whose context drifted, all-or-nothing.

    Returns the re-anchored patch and per-hunk audit metadata. When any hunk
    cannot be anchored safely the original patch is returned unchanged with no
    metadata, so a weak or distant match never silently relocates a change.
    """
    files = _parse_patch_files(patch_diff)
    if files is None:
        return patch_diff, []
    sections: list[str] = []
    details: list[dict[str, Any]] = []
    for file_patch in files:
        target = _existing_repo_file(repo, file_patch.path)
        if target is None:
            return patch_diff, []
        try:
            old_text = target.read_text(encoding="utf-8")
        except OSError:
            return patch_diff, []
        if not old_text.endswith("\n"):
            return patch_diff, []
        current = old_text.splitlines()
        delta = 0
        for hunk in file_patch.hunks:
            for block in hunk.blocks:
                expected = max(0, block.old_line - 1 + delta)
                if block.removed:
                    position = _locate_removed(current, block, expected)
                else:
                    position = _locate_insertion(current, block, expected)
                if position is None:
                    return patch_diff, []
                context_matched = _matched_context_lines(current, block, position)
                minimum_context = (
                    _MIN_REANCHOR_CONTEXT_LINES_WITH_REMOVAL
                    if block.removed
                    else _MIN_REANCHOR_CONTEXT_LINES
                )
                line_delta = position - expected
                if abs(line_delta) > _MAX_REANCHOR_LINE_DELTA:
                    return patch_diff, []
                if context_matched < minimum_context:
                    return patch_diff, []
                details.append(
                    {
                        "path": file_patch.path,
                        "expected_line": expected + 1,
                        "anchored_line": position + 1,
                        "line_delta": line_delta,
                        "context_lines_matched": context_matched,
                    }
                )
                if block.removed:
                    current[position : position + len(block.removed)] = list(block.added)
                else:
                    current[position:position] = list(block.added)
                delta += len(block.added) - len(block.removed)
        new_text = "\n".join(current) + "\n"
        if new_text == old_text:
            continue
        diff = difflib.unified_diff(
            old_text.splitlines(keepends=True),
            new_text.splitlines(keepends=True),
            fromfile=f"a/{file_patch.path}",
            tofile=f"b/{file_patch.path}",
        )
        sections.append(f"diff --git a/{file_patch.path} b/{file_patch.path}\n{''.join(diff)}")
    if not sections:
        return patch_diff, []
    return "".join(sections), details


def _matched_context_lines(current: list[str], block: _HunkBlock, position: int) -> int:
    before, after = _context_scores(
        current,
        position,
        block.leading,
        block.trailing,
        len(block.removed),
    )
    return before + after


def _normalize_repo_path(path: str) -> str:
    posix = PurePosixPath(path.replace("\\", "/"))
    parts = [part for part in posix.parts if part not in (".",)]
    return PurePosixPath(*parts).as_posix() if parts else ""


def _patch_target_paths(patch_diff: str) -> set[str]:
    """Paths a patch touches, taken from the ``+++``/``---`` headers."""
    paths: set[str] = set()
    for line in patch_diff.splitlines():
        if not line.startswith(("--- ", "+++ ")):
            continue
        raw = line[4:].split("\t", 1)[0]
        if raw == "/dev/null":
            continue
        if raw.startswith(("a/", "b/")):
            raw = raw[2:]
        paths.add(_normalize_repo_path(raw))
    return paths


def _parse_patch_files(patch_diff: str) -> list[_FilePatch] | None:
    lines = patch_diff.splitlines()
    files: list[_FilePatch] = []
    index = 0
    while index < len(lines):
        if lines[index].startswith("diff --git "):
            index += 1
            continue
        if not (
            lines[index].startswith("--- ")
            and index + 1 < len(lines)
            and lines[index + 1].startswith("+++ ")
        ):
            index += 1
            continue
        old_path = lines[index][4:].split("\t", 1)[0]
        new_path = lines[index + 1][4:].split("\t", 1)[0]
        old_path = old_path[2:] if old_path.startswith("a/") else old_path
        new_path = new_path[2:] if new_path.startswith("b/") else new_path
        if old_path == "/dev/null" or new_path == "/dev/null" or old_path != new_path:
            return None
        hunks: list[_FileHunk] = []
        index += 2
        while index < len(lines):
            line = lines[index]
            if line.startswith("diff --git ") or (
                line.startswith("--- ")
                and index + 1 < len(lines)
                and lines[index + 1].startswith("+++ ")
            ):
                break
            if not line.startswith("@@ "):
                index += 1
                continue
            match = _HUNK_HEADER.match(line)
            if match is None:
                return None
            old_start = int(match.group(1))
            index += 1
            hunk_lines: list[str] = []
            while index < len(lines):
                current = lines[index]
                if (
                    current.startswith("@@ ")
                    or current.startswith("diff --git ")
                    or (
                        current.startswith("--- ")
                        and index + 1 < len(lines)
                        and lines[index + 1].startswith("+++ ")
                    )
                ):
                    break
                hunk_lines.append(current)
                index += 1
            blocks = _parse_hunk_blocks(hunk_lines, old_start)
            if blocks is None:
                return None
            hunks.append(_FileHunk(blocks=blocks))
        if not hunks:
            return None
        files.append(_FilePatch(path=new_path, hunks=tuple(hunks)))
    return files or None


def _parse_hunk_blocks(
    lines: list[str],
    old_start: int,
) -> tuple[_HunkBlock, ...] | None:
    ops: list[tuple[str, str]] = []
    for line in lines:
        if line.startswith("\\"):
            continue
        if line.startswith("+"):
            ops.append(("add", line[1:]))
        elif line.startswith("-"):
            ops.append(("remove", line[1:]))
        elif line.startswith(" "):
            ops.append(("context", line[1:]))
        elif line == "":
            ops.append(("context", ""))
        else:
            return None
    segments: list[tuple[str, list[tuple[str, str]]]] = []
    for op in ops:
        kind = "context" if op[0] == "context" else "change"
        if segments and segments[-1][0] == kind:
            segments[-1][1].append(op)
        else:
            segments.append((kind, [op]))
    blocks: list[_HunkBlock] = []
    old_line = old_start
    for segment_index, (kind, items) in enumerate(segments):
        if kind == "context":
            old_line += len(items)
            continue
        leading = (
            tuple(content for _, content in segments[segment_index - 1][1])
            if segment_index > 0 and segments[segment_index - 1][0] == "context"
            else ()
        )
        trailing = (
            tuple(content for _, content in segments[segment_index + 1][1])
            if segment_index + 1 < len(segments) and segments[segment_index + 1][0] == "context"
            else ()
        )
        removed = tuple(content for op, content in items if op == "remove")
        added = tuple(content for op, content in items if op == "add")
        blocks.append(
            _HunkBlock(
                old_line=old_line,
                leading=leading,
                removed=removed,
                added=added,
                trailing=trailing,
            )
        )
        old_line += len(removed)
    return tuple(blocks)


def _existing_repo_file(repo: Path, path: str) -> Path | None:
    posix = PurePosixPath(path.replace("\\", "/"))
    if posix.is_absolute() or ".." in posix.parts or not posix.parts:
        return None
    if posix.parts[0] == ".git" or ".git" in posix.parts:
        return None
    root = repo.resolve()
    candidate = root / posix
    try:
        resolved = candidate.resolve()
    except OSError:
        return None
    if not resolved.is_relative_to(root) or not resolved.is_file() or candidate.is_symlink():
        return None
    return resolved


def _context_scores(
    current: list[str],
    position: int,
    leading: tuple[str, ...],
    trailing: tuple[str, ...],
    removed_count: int,
) -> tuple[int, int]:
    before = 0
    index = position - 1
    context_index = len(leading) - 1
    while index >= 0 and context_index >= 0 and current[index] == leading[context_index]:
        before += 1
        index -= 1
        context_index -= 1
    after = 0
    index = position + removed_count
    context_index = 0
    while (
        index < len(current)
        and context_index < len(trailing)
        and current[index] == trailing[context_index]
    ):
        after += 1
        index += 1
        context_index += 1
    return before, after


def _locate_removed(current: list[str], block: _HunkBlock, expected: int) -> int | None:
    removed = list(block.removed)
    count = len(removed)
    candidates = [
        position
        for position in range(len(current) - count + 1)
        if current[position : position + count] == removed
    ]
    if not candidates:
        return None

    def score(position: int) -> tuple[int, int]:
        before, after = _context_scores(
            current,
            position,
            block.leading,
            block.trailing,
            count,
        )
        return before + after, -abs(position - expected)

    best = max(candidates, key=score)
    if len(candidates) > 1 and score(best)[0] == 0:
        return None
    return best


def _locate_insertion(current: list[str], block: _HunkBlock, expected: int) -> int | None:
    if not block.leading and not block.trailing:
        return None
    best_position: int | None = None
    best_score: tuple[int, int, int] | None = None
    for position in range(len(current) + 1):
        before, after = _context_scores(
            current,
            position,
            block.leading,
            block.trailing,
            0,
        )
        if before == 0 and after == 0:
            continue
        score = (before + after, -abs(position - expected), -position)
        if best_score is None or score > best_score:
            best_position = position
            best_score = score
    return best_position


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
    mode_seen = False
    for index, line in enumerate(lines):
        if line.startswith("diff --git "):
            header_pending = True
            mode_seen = False
        elif line.startswith(("new file mode ", "deleted file mode ")):
            mode_seen = True
        elif (
            line.startswith("--- ")
            and index + 1 < len(lines)
            and lines[index + 1].startswith("+++ ")
        ):
            old = line[4:].split("\t", 1)[0]
            new = lines[index + 1][4:].split("\t", 1)[0]
            old_path = old[2:] if old.startswith("a/") else old
            new_path = new[2:] if new.startswith("b/") else new
            if not header_pending:
                git_old = f"a/{new_path}" if old_path == "/dev/null" else f"a/{old_path}"
                git_new = f"b/{old_path}" if new_path == "/dev/null" else f"b/{new_path}"
                if git_old.startswith("a/") and git_new.startswith("b/"):
                    normalized.append(f"diff --git {git_old} {git_new}")
            # git only reads /dev/null as a creation/deletion when the mode line
            # says so, otherwise it looks for a file named dev/null
            if not mode_seen:
                if old_path == "/dev/null":
                    normalized.append("new file mode 100644")
                elif new_path == "/dev/null":
                    normalized.append("deleted file mode 100644")
            header_pending = False
            mode_seen = False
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
