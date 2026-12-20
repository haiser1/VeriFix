"""Convert SEARCH/REPLACE edits into a unified diff.

The patcher LLM can emit edits as exact search/replace blocks instead of a
unified diff. This turns them into a normal unified diff so ``DiffGuard`` keeps
owning validation, protected paths, and application. A block that does not
match exactly once is rejected: a fuzzy or ambiguous match could silently edit
the wrong place.
"""

from __future__ import annotations

import difflib
from collections.abc import Iterable
from pathlib import Path, PurePosixPath
from typing import Protocol


class SearchReplaceError(RuntimeError):
    """Raised when a SEARCH/REPLACE block cannot be applied safely."""


class SearchReplaceEdit(Protocol):
    path: str
    search: str
    replace: str


def search_replace_to_diff(
    repo_dir: str | Path,
    edits: Iterable[SearchReplaceEdit],
) -> str:
    """Apply exact search/replace edits and return the resulting unified diff."""
    repo = Path(repo_dir).resolve()
    grouped: dict[str, list[tuple[str, str]]] = {}
    for edit in edits:
        path = _safe_repo_path(repo, edit.path)
        if not edit.search:
            raise SearchReplaceError(f"{path}: search block is empty")
        grouped.setdefault(path, []).append((edit.search, edit.replace))

    if not grouped:
        raise SearchReplaceError("No search/replace edits were provided")

    chunks: list[str] = []
    for path, replacements in grouped.items():
        target = (repo / path).resolve()
        if not target.is_relative_to(repo) or not target.is_file() or target.is_symlink():
            raise SearchReplaceError(f"{path}: not an editable repository file")
        old_text = target.read_text(encoding="utf-8", errors="replace")
        new_text = old_text
        for search, replace in replacements:
            occurrences = new_text.count(search)
            if occurrences == 0:
                raise SearchReplaceError(f"{path}: search block does not match the file")
            if occurrences > 1:
                raise SearchReplaceError(
                    f"{path}: search block matches {occurrences} places; it must be unique"
                )
            new_text = new_text.replace(search, replace, 1)
        if new_text == old_text:
            continue
        diff = difflib.unified_diff(
            old_text.splitlines(keepends=True),
            new_text.splitlines(keepends=True),
            fromfile=f"a/{path}",
            tofile=f"b/{path}",
        )
        chunks.append(f"diff --git a/{path} b/{path}\n{''.join(diff)}")

    if not chunks:
        raise SearchReplaceError("Search/replace edits produced no changes")
    return "".join(chunks)


def _safe_repo_path(repo: Path, raw: str) -> str:
    posix = PurePosixPath(raw.replace("\\", "/"))
    if posix.is_absolute() or ".." in posix.parts or not posix.parts:
        raise SearchReplaceError(f"Unsafe edit path: {raw}")
    if posix.parts[0] == ".git" or ".git" in posix.parts:
        raise SearchReplaceError(f"Git metadata cannot be edited: {raw}")
    if not (repo / posix).resolve().is_relative_to(repo):
        raise SearchReplaceError(f"Edit path escapes the repository: {raw}")
    return posix.as_posix()
