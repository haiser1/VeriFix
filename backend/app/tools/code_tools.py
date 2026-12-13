"""Read-only, repository-confined code inspection tools."""

from __future__ import annotations

import ast
import re
from pathlib import Path, PurePosixPath
from typing import Any

from app.config import Settings
from app.ingestion.scrubber import scrub_text
from app.tools.git_ops import BlameLine, GitError, GitOps

_EXCLUDED_DIRS = frozenset(
    {
        ".git",
        ".venv",
        "venv",
        "node_modules",
        "__pycache__",
        ".pytest_cache",
        ".mypy_cache",
        ".ruff_cache",
        ".next",
        "dist",
        "build",
    }
)
_MAX_FILE_BYTES = 512_000
_MAX_FILES_SCANNED = 500
_CODE_EXTENSIONS = frozenset(
    {".py", ".ts", ".tsx", ".mts", ".cts", ".js", ".jsx", ".mjs", ".cjs", ".vue"}
)


class CodeToolError(RuntimeError):
    """Raised when a code tool request is unsafe or invalid."""


class CodeTools:
    def __init__(self, repo_dir: str | Path, settings: Settings) -> None:
        self._repo = Path(repo_dir).resolve()
        if not self._repo.is_dir():
            raise CodeToolError(f"Repository is not a directory: {self._repo}")
        self._settings = settings
        self._git = GitOps(settings)

    def read_code_slice(
        self,
        file_path: str,
        start_line: int = 1,
        end_line: int = 120,
    ) -> str:
        relative = self._safe_path(file_path)
        full_path = (self._repo / relative).resolve()
        if not full_path.is_relative_to(self._repo):
            raise CodeToolError("File path escapes the repository")
        if not full_path.is_file() or full_path.is_symlink():
            raise CodeToolError(f"File is not readable: {file_path}")
        if full_path.stat().st_size > _MAX_FILE_BYTES:
            raise CodeToolError(f"File is too large to inspect: {file_path}")
        if start_line < 1 or end_line < start_line or end_line - start_line > 400:
            raise CodeToolError("Invalid code line range")

        lines = full_path.read_text(encoding="utf-8", errors="replace").splitlines()
        selected = lines[start_line - 1 : end_line]
        prefix = "" if start_line == 1 else "    ...\n"
        suffix = "" if end_line >= len(lines) else "    ...\n"
        numbered = "\n".join(
            f"{start_line + offset:>5}: {line}" for offset, line in enumerate(selected)
        )
        return scrub_text(prefix + numbered + suffix)[: self._settings.agent_max_tool_chars]

    async def git_blame(
        self,
        file_path: str,
        start_line: int,
        end_line: int,
    ) -> str:
        relative = self._safe_path(file_path)
        try:
            lines = await self._git.blame(self._repo, relative, start_line, end_line)
        except GitError as exc:
            raise CodeToolError(str(exc)) from exc
        return scrub_text(_format_blame(lines))[: self._settings.agent_max_tool_chars]

    def search_symbol_refs(self, symbol: str, max_results: int = 20) -> str:
        token = symbol.strip()
        if not token or len(token) > 128 or "\n" in token:
            raise CodeToolError("Invalid symbol name")
        try:
            pattern = re.compile(re.escape(token))
        except re.error as exc:
            raise CodeToolError(f"Invalid symbol pattern: {exc}") from exc
        limit = max(1, min(max_results, 50))
        results: list[str] = []
        scanned = 0
        for path in sorted(self._repo.rglob("*")):
            if scanned >= _MAX_FILES_SCANNED:
                break
            if path.suffix.lower() not in _CODE_EXTENSIONS:
                continue
            relative_parts = path.relative_to(self._repo).parts
            if any(part in _EXCLUDED_DIRS for part in relative_parts):
                continue
            if path.is_symlink() or not path.is_file():
                continue
            try:
                if path.stat().st_size > _MAX_FILE_BYTES:
                    continue
                text = path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            scanned += 1
            for lineno, line in enumerate(text.splitlines(), start=1):
                if pattern.search(line):
                    relative = path.relative_to(self._repo).as_posix()
                    results.append(f"{relative}:{lineno}: {line.strip()[:300]}")
                    if len(results) >= limit:
                        return scrub_text("\n".join(results))
        return scrub_text("\n".join(results)) or f"No references found for {token}"

    def related_files(self, file_path: str, max_files: int = 4) -> list[str]:
        """Return repository-local Python modules imported by a file (one level)."""
        relative = self._safe_path(file_path)
        source = self._repo / relative
        if not source.is_file() or source.is_symlink():
            return []
        try:
            tree = ast.parse(source.read_text(encoding="utf-8", errors="replace"))
        except (SyntaxError, OSError, ValueError):
            return []
        candidates: list[str] = []
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.level == 0:
                base = (node.module or "").replace(".", "/")
                candidates.append(f"{base}.py" if base else "")
                candidates.extend(
                    f"{base}/{alias.name}.py" if base else f"{alias.name}.py"
                    for alias in node.names
                )
            elif isinstance(node, ast.Import):
                candidates.extend(f"{alias.name.replace('.', '/')}.py" for alias in node.names)
        related: list[str] = []
        for candidate in candidates:
            if not candidate:
                continue
            try:
                safe = self._safe_path(candidate)
            except CodeToolError:
                continue
            if safe == relative or safe in related:
                continue
            path = (self._repo / safe).resolve()
            if not path.is_relative_to(self._repo) or path.is_symlink() or not path.is_file():
                continue
            related.append(safe)
            if len(related) >= max_files:
                break
        return related

    def evidence_for_frames(
        self,
        frames: list[dict[str, Any]],
        max_files: int = 3,
    ) -> str:
        """Return bounded code slices around the innermost in-app frames."""
        chunks: list[str] = []
        seen: set[str] = set()
        for frame in reversed(frames):
            filename = str(frame.get("filename") or "")
            if not filename or filename in seen:
                continue
            seen.add(filename)
            lineno = frame.get("lineno")
            line = lineno if isinstance(lineno, int) and lineno > 0 else 1
            try:
                chunk = self.read_code_slice(
                    filename,
                    start_line=max(1, line - 20),
                    end_line=line + 25,
                )
            except CodeToolError:
                continue
            chunks.append(f"### {filename}\n{chunk}")
            if len(chunks) >= max_files:
                break
        return "\n\n".join(chunks) or "No repository source evidence available."

    def _safe_path(self, value: str) -> str:
        path = PurePosixPath(value.replace("\\", "/"))
        if path.is_absolute() or ".." in path.parts or not path.parts:
            raise CodeToolError(f"Path is not allowed: {value!r}")
        if any(part in _EXCLUDED_DIRS for part in path.parts):
            raise CodeToolError(f"Path is excluded from inspection: {value!r}")
        return path.as_posix()


def _format_blame(lines: list[BlameLine]) -> str:
    return "\n".join(
        f"{line.line_number}: {line.commit[:12]} {line.author}: {line.content}" for line in lines
    )
