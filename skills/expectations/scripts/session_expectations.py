#!/usr/bin/env python3
"""Discover, read, and mine past or current coding-agent sessions for candidate expectations.

Strictly read-only: never modifies any EXPECTATIONS.md file. Users must explicitly
accept or reject suggested candidates before applying them with initialize_expectations.py.
"""

from __future__ import annotations

import argparse
from collections import deque
import importlib.util
import json
import os
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any


SCRIPT_DIR = Path(__file__).resolve().parent
INIT_SCRIPT_PATH = SCRIPT_DIR / "initialize_expectations.py"

SUPPORTED_TEXT_EXTENSIONS = frozenset({".jsonl", ".json", ".md", ".txt"})
SUBJECT_PATTERN = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
DEFAULT_MAX_SESSION_BYTES = 2 * 1024 * 1024  # 2 MiB streaming cap per session file

SECRET_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (
        re.compile(
            r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z0-9 ]*PRIVATE KEY-----"
        ),
        "[REDACTED_PEM_KEY]",
    ),
    (
        re.compile(r"\bsk-(?:proj-|ant-|live-|test-)?[A-Za-z0-9_-]{16,}\b"),
        "[REDACTED_SECRET]",
    ),
    (
        re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}\b"),
        "[REDACTED_SECRET]",
    ),
    (
        re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}\b"),
        "[REDACTED_SECRET]",
    ),
    (
        re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
        "[REDACTED_SECRET]",
    ),
    (
        re.compile(r"\bxox[bpars]-[A-Za-z0-9-]{10,}\b"),
        "[REDACTED_SECRET]",
    ),
    (
        re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b"),
        "[REDACTED_JWT]",
    ),
    (
        re.compile(r"(?i)\b(Bearer)\s+[A-Za-z0-9._~+/=-]{16,}"),
        r"\1 [REDACTED]",
    ),
    (
        re.compile(
            r"""(?i)\b(password|passwd|secret|api[_-]?key|access[_-]?token|auth[_-]?token|token)(\s*[=:]\s*)(["']?)([^\s"'`,;]{6,})\3"""
        ),
        r"\1\2\3[REDACTED]\3",
    ),
)


def redact_secrets(text: str) -> str:
    """Redact common API keys, tokens, passwords, JWTs, and PEM private keys from text."""
    if not text:
        return text
    redacted = text
    for pattern, replacement in SECRET_PATTERNS:
        redacted = pattern.sub(replacement, redacted)
    return redacted

DIRECTIVE_PATTERN = re.compile(
    r"(?:"
    r"\b(?:always|never|must(?:\s+not)?|do\s+not|don't|dont|avoid|prefer|require|ensure)\b"
    r"|\b(?:from\s+now\s+on|going\s+forward|remember\s+to|make\s+sure(?:\s+to|\s+you)?|"
    r"please\s+(?:always|never|don't|do\s+not|use)|stop\s+(?:doing|using|adding|writing))\b"
    r"|\buse\s+\S.+?\s+instead\s+of\b"
    r"|^(?:rule|expectation|preference|convention)\s*:"
    r")",
    re.IGNORECASE,
)

CONVERSATIONAL_PREFIX_RE = re.compile(
    r"^(?:(?:hey|hi|ok|okay|actually|no|wait|note|fyi|please|remember(?:\s+to)?|"
    r"from\s+now\s+on|going\s+forward|in\s+this\s+(?:repo|project|codebase|folder)|"
    r"for\s+this\s+(?:repo|project|folder|app)|rule|expectation|preference|convention)"
    r"[\s,:-]+)+",
    re.IGNORECASE,
)

ROLE_HEADING_RE = re.compile(
    r"^(?:#{1,4}\s*)?(?:\*\*)?(user|human|assistant|ai|codex|claude|cursor)(?:\*\*)?\s*:?\s*(.*)$",
    re.IGNORECASE,
)

CATEGORY_KEYWORDS: tuple[tuple[str, tuple[str, ...]], ...] = (
    (
        "Testing",
        (
            "pytest",
            "unittest",
            "jest",
            "vitest",
            "playwright",
            "cypress",
            "test",
            "tests",
            "fixture",
            "mock",
            "coverage",
            "tdd",
            "spec",
        ),
    ),
    (
        "Django",
        (
            "django",
            "queryset",
            "select_related",
            "prefetch_related",
            "migration",
            "migrations",
            "manage.py",
            "drf",
            "serializer",
            "serializers",
            "transaction.atomic",
            "orm",
        ),
    ),
    (
        "TypeScript",
        (
            "typescript",
            "tsconfig",
            "interface",
            "interfaces",
            "tsx",
            "type-check",
            "typecheck",
            "strict-types",
        ),
    ),
    (
        "CSS",
        (
            "css",
            "scss",
            "sass",
            "tailwind",
            "stylesheet",
            "styling",
            "styles",
            "classname",
        ),
    ),
    (
        "Security",
        (
            "secret",
            "secrets",
            "token",
            "password",
            "credential",
            "credentials",
            "auth",
            "xss",
            "csrf",
            "sanitize",
            "sql injection",
        ),
    ),
    (
        "API",
        (
            "endpoint",
            "endpoints",
            "graphql",
            "openapi",
            "swagger",
            "payload",
            "http",
            "rest",
            "api",
        ),
    ),
    (
        "Git",
        (
            "git",
            "commit",
            "commits",
            "branch",
            "rebase",
            "squash",
            "force-push",
            "force push",
            "pull request",
        ),
    ),
    (
        "Documentation",
        (
            "comment",
            "comments",
            "docstring",
            "docstrings",
            "readme",
            "markdown",
            "changelog",
            "documentation",
        ),
    ),
    (
        "Tooling",
        (
            "ruff",
            "eslint",
            "prettier",
            "black",
            "mypy",
            "flake8",
            "pylint",
            "uv",
            "pip",
            "npm",
            "pnpm",
            "yarn",
            "bun",
            "cargo",
            "stdlib",
            "python3",
        ),
    ),
)

STOPWORDS = frozenset(
    {
        "a",
        "an",
        "and",
        "all",
        "always",
        "any",
        "are",
        "as",
        "at",
        "be",
        "before",
        "by",
        "can",
        "code",
        "do",
        "does",
        "don",
        "dont",
        "ensure",
        "every",
        "file",
        "files",
        "for",
        "from",
        "going",
        "have",
        "here",
        "i",
        "if",
        "in",
        "instead",
        "into",
        "is",
        "it",
        "its",
        "keep",
        "make",
        "me",
        "must",
        "my",
        "never",
        "no",
        "not",
        "now",
        "of",
        "on",
        "only",
        "or",
        "our",
        "please",
        "prefer",
        "project",
        "remember",
        "repo",
        "repository",
        "require",
        "rule",
        "should",
        "so",
        "stop",
        "sure",
        "that",
        "the",
        "their",
        "them",
        "then",
        "there",
        "these",
        "they",
        "this",
        "to",
        "use",
        "using",
        "we",
        "when",
        "with",
        "without",
        "you",
        "your",
    }
)


def _load_initialize_module() -> Any:
    spec = importlib.util.spec_from_file_location(
        "initialize_expectations", INIT_SCRIPT_PATH
    )
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Unable to load {INIT_SCRIPT_PATH}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def get_home_dir() -> Path:
    """Return the user's home directory, respecting $HOME."""
    env_home = os.environ.get("HOME")
    base = Path(env_home).expanduser() if env_home else Path.home()
    return base.resolve()


def _encode_project_variants(project_path: Path) -> set[str]:
    """Return common harness encodings for a project directory path."""
    raw = str(project_path)
    variants = {
        raw.replace("/", "-"),
        re.sub(r"[^A-Za-z0-9-]", "-", raw),
        re.sub(r"[^A-Za-z0-9-]", "-", raw).lstrip("-"),
        raw.lstrip("/").replace("/", "-"),
    }
    return {v for v in variants if v}


def _paths_match_project(candidate_cwd: str | None, project_root: Path) -> bool:
    """Return True if candidate_cwd is equal to or inside project_root."""
    if not candidate_cwd:
        return False
    try:
        cwd_path = Path(candidate_cwd).expanduser().resolve()
    except OSError:
        return False
    if cwd_path == project_root:
        return True
    try:
        cwd_path.relative_to(project_root)
        return True
    except ValueError:
        return False


def _encoded_dir_matches_project(dir_name: str, project_root: Path) -> bool:
    """Check whether an encoded harness project directory name exactly matches project_root."""
    if not dir_name:
        return False
    variants = _encode_project_variants(project_root)
    lowered_dir = dir_name.lower()
    for variant in variants:
        if lowered_dir == variant.lower():
            return True
    return False


def _dedupe_paths(paths: list[Path]) -> list[Path]:
    seen: set[str] = set()
    result: list[Path] = []
    for path in paths:
        try:
            key = str(path.expanduser().resolve())
        except OSError:
            key = str(path)
        if key not in seen:
            seen.add(key)
            result.append(Path(key))
    return result


def get_claude_roots(extra_dirs: list[str] | None = None) -> list[Path]:
    """Return candidate Claude Code config directories."""
    home = get_home_dir()
    roots: list[Path] = []
    env_dir = os.environ.get("CLAUDE_CONFIG_DIR", "").strip()
    if env_dir:
        roots.append(Path(env_dir))
    roots.append(home / ".claude")
    for item in extra_dirs or []:
        roots.append(Path(item))
    return [p for p in _dedupe_paths(roots) if p.is_dir()]


def get_codex_roots(extra_dirs: list[str] | None = None) -> list[Path]:
    """Return candidate Codex config directories ($CODEX_HOME, ~/.codex, ~/.codex*)."""
    home = get_home_dir()
    roots: list[Path] = []
    codex_home = os.environ.get("CODEX_HOME", "").strip()
    if codex_home:
        roots.append(Path(codex_home))
    roots.append(home / ".codex")
    try:
        for entry in sorted(home.iterdir()):
            if entry.is_dir() and entry.name.startswith(".codex"):
                roots.append(entry)
    except OSError:
        pass
    for item in extra_dirs or []:
        roots.append(Path(item))
    return [p for p in _dedupe_paths(roots) if p.is_dir()]


def get_cursor_roots(extra_dirs: list[str] | None = None) -> list[Path]:
    """Return candidate Cursor config / transcript directories."""
    home = get_home_dir()
    roots: list[Path] = []
    env_dir = os.environ.get("CURSOR_DATA_DIR", "").strip()
    if env_dir:
        roots.append(Path(env_dir))
    roots.append(home / ".cursor")
    mac_ws = home / "Library" / "Application Support" / "Cursor" / "User" / "workspaceStorage"
    linux_ws = home / ".config" / "Cursor" / "User" / "workspaceStorage"
    if mac_ws.is_dir():
        roots.append(mac_ws)
    if linux_ws.is_dir():
        roots.append(linux_ws)
    for item in extra_dirs or []:
        roots.append(Path(item))
    return [p for p in _dedupe_paths(roots) if p.is_dir()]


def _peek_session_cwd(path: Path, max_lines: int = 30) -> str | None:
    """Quickly inspect the start of a JSONL/JSON session file for project cwd metadata."""
    try:
        if path.suffix.lower() == ".jsonl":
            with path.open("r", encoding="utf-8", errors="replace") as handle:
                for idx, raw_line in enumerate(handle):
                    if idx >= max_lines:
                        break
                    line = raw_line.strip()
                    if not line:
                        continue
                    try:
                        obj = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if not isinstance(obj, dict):
                        continue
                    cwd = _extract_cwd_from_record(obj)
                    if cwd:
                        return cwd
        elif path.suffix.lower() == ".json":
            raw = path.read_text(encoding="utf-8", errors="replace")[:65536]
            try:
                obj = json.loads(raw)
            except json.JSONDecodeError:
                return None
            if isinstance(obj, dict):
                return _extract_cwd_from_record(obj)
    except OSError:
        return None
    return None


def _extract_cwd_from_record(record: dict[str, Any]) -> str | None:
    for key in ("cwd", "workspace", "projectPath", "project_path", "workingDirectory"):
        val = record.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    payload = record.get("payload")
    if isinstance(payload, dict):
        for key in ("cwd", "workspace", "projectPath", "project_path"):
            val = payload.get(key)
            if isinstance(val, str) and val.strip():
                return val.strip()
    return None


def _iso_mtime(path: Path) -> str:
    try:
        ts = path.stat().st_mtime
        return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    except OSError:
        return ""


def _build_session_entry(
    harness: str,
    path: Path,
    source_root: Path,
    project_cwd: str | None = None,
) -> dict[str, Any]:
    try:
        st = path.stat()
        mtime = st.st_mtime
        size_bytes = st.st_size
    except OSError:
        mtime = 0.0
        size_bytes = 0
    return {
        "harness": harness,
        "session_id": path.stem,
        "path": str(path),
        "source_root": str(source_root),
        "project_cwd": project_cwd,
        "modified_at": _iso_mtime(path),
        "size_bytes": size_bytes,
        "_mtime": mtime,
    }


def _iter_files_with_extensions(
    base: Path,
    extensions: frozenset[str],
    skip_dirs: frozenset[str] = frozenset({"subagents"}),
) -> list[Path]:
    found: list[Path] = []
    if not base.is_dir():
        return found
    for dirpath, dirnames, filenames in os.walk(base):
        dirnames[:] = sorted(
            d for d in dirnames if not d.startswith(".git") and d not in skip_dirs
        )
        for filename in sorted(filenames):
            candidate = Path(dirpath) / filename
            if candidate.suffix.lower() in extensions:
                found.append(candidate)
    return found


def _iter_codex_session_files(
    sessions_dir: Path,
    max_age_days: int | None = None,
) -> list[Path]:
    """Walk Codex sessions_dir, pruning YYYY/MM/DD directories older than max_age_days."""
    found: list[Path] = []
    if not sessions_dir.is_dir():
        return found

    cutoff_date = (
        (datetime.now(timezone.utc) - timedelta(days=max_age_days)).date()
        if max_age_days is not None and max_age_days >= 0
        else None
    )

    for dirpath, dirnames, filenames in os.walk(sessions_dir):
        current = Path(dirpath)
        rel_parts = current.relative_to(sessions_dir).parts
        pruned: list[str] = []
        for dirname in sorted(dirnames, reverse=True):
            if dirname.startswith(".git") or dirname == "subagents":
                continue
            if cutoff_date is not None:
                # Prune YYYY, YYYY/MM, or YYYY/MM/DD directories strictly older than cutoff_date
                if len(rel_parts) == 0 and len(dirname) == 4 and dirname.isdigit():
                    if int(dirname) < cutoff_date.year:
                        continue
                elif len(rel_parts) == 1 and rel_parts[0].isdigit() and len(dirname) == 2 and dirname.isdigit():
                    yr, mo = int(rel_parts[0]), int(dirname)
                    if (yr, mo) < (cutoff_date.year, cutoff_date.month):
                        continue
                elif (
                    len(rel_parts) == 2
                    and rel_parts[0].isdigit()
                    and rel_parts[1].isdigit()
                    and len(dirname) == 2
                    and dirname.isdigit()
                ):
                    try:
                        dir_date = datetime(int(rel_parts[0]), int(rel_parts[1]), int(dirname)).date()
                        if dir_date < cutoff_date:
                            continue
                    except ValueError:
                        pass
            pruned.append(dirname)
        dirnames[:] = pruned
        for filename in sorted(filenames):
            candidate = current / filename
            if candidate.suffix.lower() == ".jsonl":
                found.append(candidate)
    return found


def discover_sessions(
    project: Path | None = None,
    all_projects: bool = False,
    harness: str = "all",
    claude_dirs: list[str] | None = None,
    codex_dirs: list[str] | None = None,
    cursor_dirs: list[str] | None = None,
    explicit_paths: list[str] | None = None,
    limit: int = 20,
    max_age_days: int | None = None,
) -> dict[str, Any]:
    """Discover past session files across supported harnesses and explicit paths.

    Filters encoded project directories before opening files, stats and sorts candidates
    newest-first, and stops peeking once `limit` matching sessions are found.
    """
    project_root: Path | None = None
    warnings: list[str] = []
    if all_projects:
        warnings.append(
            "WARNING: --all-projects is enabled; sessions from other projects may be included."
        )
    else:
        raw_project = project if project is not None else Path.cwd()
        try:
            project_root = raw_project.expanduser().resolve()
        except OSError:
            project_root = raw_project

    # Collect candidate records using stat() only — no transcript files opened yet.
    # Tuple: (mtime, size_bytes, harness_name, path, source_root, dir_matches, is_explicit)
    candidates: list[tuple[float, int, str, Path, Path, bool, bool]] = []
    seen_candidate_paths: set[str] = set()

    def _queue_candidate(
        h_name: str,
        fpath: Path,
        source_root: Path,
        dir_matches: bool,
        is_explicit: bool = False,
    ) -> None:
        key = str(fpath)
        if key in seen_candidate_paths:
            return
        seen_candidate_paths.add(key)
        try:
            st = fpath.stat()
            mtime = st.st_mtime
            size_bytes = st.st_size
        except OSError:
            mtime = 0.0
            size_bytes = 0
        candidates.append((mtime, size_bytes, h_name, fpath, source_root, dir_matches, is_explicit))

    # 1. Explicit / generic paths (always included if they exist)
    if explicit_paths:
        for raw in explicit_paths:
            candidate = Path(raw).expanduser()
            if not candidate.exists():
                warnings.append(f"Explicit session path does not exist: {raw}")
                continue
            resolved = candidate.resolve()
            if resolved.is_file():
                _queue_candidate("generic", resolved, resolved.parent, True, is_explicit=True)
            elif resolved.is_dir():
                for file_path in _iter_files_with_extensions(
                    resolved, SUPPORTED_TEXT_EXTENSIONS, skip_dirs=frozenset()
                ):
                    _queue_candidate("generic", file_path, resolved, True, is_explicit=True)

    # 2. Claude Code (~/.claude/projects/<encoded>/*.jsonl) — filter dirs before opening files
    if harness in ("all", "claude"):
        for claude_root in get_claude_roots(claude_dirs):
            projects_dir = claude_root / "projects"
            if not projects_dir.is_dir():
                continue
            try:
                proj_entries = sorted(projects_dir.iterdir())
            except OSError as error:
                warnings.append(f"Could not read {projects_dir}: {error}")
                continue
            for proj_dir in proj_entries:
                if not proj_dir.is_dir():
                    continue
                dir_matches = (
                    True
                    if project_root is None
                    else _encoded_dir_matches_project(proj_dir.name, project_root)
                )
                if project_root is not None and not dir_matches:
                    continue
                for jsonl_file in _iter_files_with_extensions(
                    proj_dir, frozenset({".jsonl"}), skip_dirs=frozenset({"subagents"})
                ):
                    _queue_candidate("claude", jsonl_file, claude_root, dir_matches)

    # 3. Codex ($CODEX_HOME/sessions, ~/.codex/sessions, ~/.codex*/sessions)
    if harness in ("all", "codex"):
        for codex_root in get_codex_roots(codex_dirs):
            sessions_dir = codex_root / "sessions"
            if not sessions_dir.is_dir():
                continue
            for jsonl_file in _iter_codex_session_files(sessions_dir, max_age_days=max_age_days):
                _queue_candidate("codex", jsonl_file, codex_root, False)

    # 4. Cursor (~/.cursor/projects/*/agent-transcripts/*, ~/.cursor/chats/*, custom dirs)
    if harness in ("all", "cursor"):
        for cursor_root in get_cursor_roots(cursor_dirs):
            projects_dir = cursor_root / "projects"
            if projects_dir.is_dir():
                try:
                    for proj_dir in sorted(projects_dir.iterdir()):
                        if not proj_dir.is_dir():
                            continue
                        dir_matches = (
                            True
                            if project_root is None
                            else _encoded_dir_matches_project(proj_dir.name, project_root)
                        )
                        if project_root is not None and not dir_matches:
                            continue
                        transcripts_dir = proj_dir / "agent-transcripts"
                        if not transcripts_dir.is_dir():
                            continue
                        for fpath in _iter_files_with_extensions(
                            transcripts_dir,
                            SUPPORTED_TEXT_EXTENSIONS,
                            skip_dirs=frozenset({"subagents"}),
                        ):
                            _queue_candidate("cursor", fpath, cursor_root, dir_matches)
                except OSError as error:
                    warnings.append(f"Could not read {projects_dir}: {error}")

            for sub_name in ("chats", "transcripts"):
                sub_dir = cursor_root / sub_name
                if sub_dir.is_dir():
                    for fpath in _iter_files_with_extensions(
                        sub_dir,
                        SUPPORTED_TEXT_EXTENSIONS,
                        skip_dirs=frozenset({"subagents"}),
                    ):
                        _queue_candidate("cursor", fpath, cursor_root, False)

            # If a user passed --cursor-dir pointing directly at a transcripts folder
            if cursor_dirs and str(cursor_root) in {
                str(Path(d).expanduser().resolve()) for d in cursor_dirs
            }:
                for fpath in sorted(cursor_root.iterdir()):
                    if fpath.is_file() and fpath.suffix.lower() in SUPPORTED_TEXT_EXTENSIONS:
                        _queue_candidate("cursor", fpath, cursor_root, False)

    # Sort all candidates newest-first by mtime BEFORE opening/peeking any transcript
    candidates.sort(key=lambda item: (item[0], str(item[3])), reverse=True)

    sessions: list[dict[str, Any]] = []
    for mtime, size_bytes, h_name, fpath, source_root, dir_matches, is_explicit in candidates:
        if limit > 0 and len(sessions) >= limit:
            break
        cwd = _peek_session_cwd(fpath)
        if not is_explicit and project_root is not None:
            if cwd:
                # Whenever a session records a cwd, require that cwd to match project_root.
                if not _paths_match_project(cwd, project_root):
                    continue
            elif not dir_matches:
                continue
        entry = {
            "harness": h_name,
            "session_id": fpath.stem,
            "path": str(fpath),
            "source_root": str(source_root),
            "project_cwd": cwd,
            "modified_at": (
                datetime.fromtimestamp(mtime, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
                if mtime
                else ""
            ),
            "size_bytes": size_bytes,
        }
        sessions.append(entry)

    return {
        "project": str(project_root) if project_root is not None else None,
        "harness": harness,
        "total_found": len(sessions),
        "sessions": sessions,
        "warnings": warnings,
    }


def _extract_text_from_content(content: Any) -> str:
    """Normalize string or content-block arrays from Claude/Codex/Cursor into plain text."""
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, str):
                cleaned = item.strip()
                if cleaned:
                    parts.append(cleaned)
            elif isinstance(item, dict):
                item_type = str(item.get("type", "")).lower()
                if item_type in ("tool_use", "tool_result", "thinking", "reasoning"):
                    continue
                text_val = item.get("text")
                if not isinstance(text_val, str):
                    text_val = item.get("content")
                if isinstance(text_val, str) and text_val.strip():
                    parts.append(text_val.strip())
        return "\n".join(parts).strip()
    if isinstance(content, dict):
        for key in ("text", "content", "message"):
            val = content.get(key)
            if isinstance(val, str) and val.strip():
                return val.strip()
    return ""


def _normalize_role(raw_role: Any) -> str | None:
    if not isinstance(raw_role, str):
        return None
    role = raw_role.strip().lower()
    if role in ("user", "human", "user_message"):
        return "user"
    if role in ("assistant", "ai", "agent", "agent_message", "model", "claude", "codex", "cursor"):
        return "assistant"
    return None


def _extract_turn_from_json_record(record: dict[str, Any]) -> tuple[str, str, str | None] | None:
    """Return (role, text, timestamp) from a single JSON/JSONL record, or None."""
    if record.get("isMeta") is True:
        return None

    timestamp = record.get("timestamp")
    ts_str = str(timestamp) if isinstance(timestamp, (str, int, float)) else None
    rec_type = str(record.get("type", "")).lower()

    # Claude Code format: {"type": "user"|"assistant", "message": {"role": ..., "content": ...}}
    message = record.get("message")
    if isinstance(message, dict):
        role = _normalize_role(message.get("role") or rec_type)
        text = _extract_text_from_content(message.get("content"))
        if role and text:
            return role, text, ts_str

    # Codex format: {"type": "response_item", "payload": {"type": "message", "role": ..., "content": [...]}}
    payload = record.get("payload")
    if isinstance(payload, dict):
        payload_type = str(payload.get("type", "")).lower()
        if rec_type == "response_item" and payload_type == "message":
            role = _normalize_role(payload.get("role"))
            text = _extract_text_from_content(payload.get("content"))
            if role and text:
                return role, text, ts_str
        if rec_type == "event_msg" and payload_type in ("user_message", "agent_message"):
            role = _normalize_role(payload_type)
            text = _extract_text_from_content(payload.get("message") or payload.get("text"))
            if role and text:
                return role, text, ts_str

    # Generic / Cursor JSONL or JSON object turn
    role = _normalize_role(record.get("role") or record.get("sender") or rec_type)
    if role:
        for field in ("content", "text", "message"):
            if field in record:
                text = _extract_text_from_content(record.get(field))
                if text:
                    return role, text, ts_str
    return None


def _parse_plain_text_transcript(raw_text: str) -> list[dict[str, Any]]:
    """Parse plain text or Markdown transcripts into normalized turns."""
    turns: list[dict[str, Any]] = []
    current_role: str | None = None
    buffer: list[str] = []

    def _flush() -> None:
        if current_role and buffer:
            joined = "\n".join(buffer).strip()
            if joined:
                turns.append(
                    {
                        "turn_index": len(turns) + 1,
                        "role": current_role,
                        "text": joined,
                        "timestamp": None,
                    }
                )
        buffer.clear()

    saw_role_marker = False
    for line in raw_text.splitlines():
        match = ROLE_HEADING_RE.match(line.strip())
        if match:
            role_candidate = _normalize_role(match.group(1))
            rest = match.group(2).strip()
            if role_candidate:
                saw_role_marker = True
                _flush()
                current_role = role_candidate
                if rest:
                    buffer.append(rest)
                continue
        if current_role is not None:
            buffer.append(line)

    _flush()
    if saw_role_marker:
        return turns

    # Fallback: treat non-empty paragraphs as user turns
    paragraphs = [p.strip() for p in re.split(r"\n\s*\n", raw_text) if p.strip()]
    return [
        {
            "turn_index": idx,
            "role": "user",
            "text": para,
            "timestamp": None,
        }
        for idx, para in enumerate(paragraphs, start=1)
    ]


def parse_session_file(
    path: Path,
    harness: str = "generic",
    roles: frozenset[str] = frozenset({"user", "assistant"}),
    max_turns: int = 80,
    max_chars: int = 1200,
    max_bytes: int = DEFAULT_MAX_SESSION_BYTES,
) -> dict[str, Any]:
    """Stream and normalize a session transcript file gracefully, capping bytes and keeping the last N turns."""
    warnings: list[str] = []
    malformed_lines = 0
    detected_cwd: str | None = None
    session_id = path.stem

    if not path.exists():
        warnings.append(f"Session file not found: {path}")
        return {
            "harness": harness,
            "session_id": session_id,
            "path": str(path),
            "project_cwd": None,
            "modified_at": "",
            "turns": [],
            "malformed_lines": 0,
            "warnings": warnings,
        }

    suffix = path.suffix.lower()
    turns_window: deque[dict[str, Any]] = deque(maxlen=max_turns if max_turns > 0 else None)
    turn_counter = 0
    last_pair: tuple[str, str] | None = None
    truncated_bytes = False

    def _record_turn(role: str, text: str, ts: str | None) -> None:
        nonlocal turn_counter, last_pair
        # Deduplicate identical consecutive (role, text) pairs (e.g. Codex event_msg + response_item)
        if last_pair is not None and last_pair[0] == role and last_pair[1] == text:
            return
        last_pair = (role, text)
        turn_counter += 1
        if role not in roles:
            return
        cleaned = redact_secrets(text)
        if max_chars > 0 and len(cleaned) > max_chars:
            cleaned = cleaned[: max_chars - 3].rstrip() + "..."
        turns_window.append(
            {
                "turn_index": turn_counter,
                "role": role,
                "text": cleaned,
                "timestamp": ts,
            }
        )

    try:
        if suffix == ".jsonl":
            bytes_read = 0
            with path.open("rb") as handle:
                for raw_bytes in handle:
                    bytes_read += len(raw_bytes)
                    if max_bytes > 0 and bytes_read > max_bytes:
                        truncated_bytes = True
                        break
                    line = raw_bytes.decode("utf-8", errors="replace").strip()
                    if not line:
                        continue
                    try:
                        record = json.loads(line)
                    except json.JSONDecodeError:
                        malformed_lines += 1
                        continue
                    if not isinstance(record, dict):
                        malformed_lines += 1
                        continue
                    if detected_cwd is None:
                        detected_cwd = _extract_cwd_from_record(record)
                    if session_id == path.stem:
                        for id_key in ("sessionId", "session_id"):
                            if isinstance(record.get(id_key), str) and record[id_key].strip():
                                session_id = record[id_key].strip()
                                break
                        payload = record.get("payload")
                        if (
                            session_id == path.stem
                            and isinstance(payload, dict)
                            and isinstance(payload.get("id"), str)
                            and payload["id"].strip()
                        ):
                            session_id = payload["id"].strip()

                    extracted = _extract_turn_from_json_record(record)
                    if extracted is not None:
                        _record_turn(extracted[0], extracted[1], extracted[2])
        else:
            with path.open("rb") as handle:
                if max_bytes > 0:
                    raw_bytes = handle.read(max_bytes + 1)
                    if len(raw_bytes) > max_bytes:
                        truncated_bytes = True
                        raw_bytes = raw_bytes[:max_bytes]
                else:
                    raw_bytes = handle.read()
            raw_text = raw_bytes.decode("utf-8", errors="replace")

            if suffix == ".json":
                try:
                    data = json.loads(raw_text)
                except json.JSONDecodeError as error:
                    warnings.append(f"Malformed JSON in {path}: {error}")
                    data = None

                items: list[Any] = []
                if isinstance(data, list):
                    items = data
                elif isinstance(data, dict):
                    detected_cwd = _extract_cwd_from_record(data)
                    if isinstance(data.get("session_id"), str) and data["session_id"].strip():
                        session_id = data["session_id"].strip()
                    elif isinstance(data.get("id"), str) and data["id"].strip():
                        session_id = data["id"].strip()
                    for container_key in ("messages", "turns", "conversation", "bubbles", "history"):
                        if isinstance(data.get(container_key), list):
                            items = data[container_key]
                            break
                for entry in items:
                    if not isinstance(entry, dict):
                        malformed_lines += 1
                        continue
                    extracted = _extract_turn_from_json_record(entry)
                    if extracted is not None:
                        _record_turn(extracted[0], extracted[1], extracted[2])
            else:
                for turn in _parse_plain_text_transcript(raw_text):
                    _record_turn(turn["role"], turn["text"], turn["timestamp"])
    except OSError as error:
        warnings.append(f"Could not read {path}: {error}")
        return {
            "harness": harness,
            "session_id": session_id,
            "path": str(path),
            "project_cwd": None,
            "modified_at": _iso_mtime(path),
            "turns": [],
            "malformed_lines": 0,
            "warnings": warnings,
        }

    if truncated_bytes:
        warnings.append(
            f"Reached {max_bytes}-byte read cap for {path.name}; truncated remaining content."
        )
    if malformed_lines:
        warnings.append(f"Skipped {malformed_lines} malformed record(s) in {path.name}")

    return {
        "harness": harness,
        "session_id": session_id,
        "path": str(path),
        "project_cwd": detected_cwd,
        "modified_at": _iso_mtime(path),
        "turns": list(turns_window),
        "malformed_lines": malformed_lines,
        "warnings": warnings,
    }


def _split_candidate_clauses(text: str) -> list[str]:
    """Split a user turn into individual lines/sentences suitable for rule extraction."""
    clauses: list[str] = []
    for raw_line in text.splitlines():
        line = re.sub(r"^\s*(?:[-*•]|\d+[.)])\s+", "", raw_line).strip()
        if not line or line.startswith("```") or line.startswith("/"):
            continue
        # Split into sentences while avoiding splitting on common file extensions or dotted identifiers
        parts = re.split(r"(?<=[.!?;])\s+(?=[A-Z0-9`\"'])", line)
        for part in parts:
            cleaned = part.strip()
            if cleaned:
                clauses.append(cleaned)
    return clauses


def _normalize_rule_text(clause: str) -> str:
    """Convert a conversational directive into a concise single-line expectation."""
    text = re.sub(r"\s+", " ", clause).strip()
    text = CONVERSATIONAL_PREFIX_RE.sub("", text).strip()
    text = text.strip("\"' ")
    if not text:
        return ""
    # Capitalize first letter while preserving backticks/acronyms
    if text[0].islower():
        text = text[0].upper() + text[1:]
    if not text.endswith("."):
        text += "."
    if len(text) > 180:
        text = text[:177].rstrip(" ,;:") + "..."
    return text


def infer_category(text: str) -> str:
    """Infer a concise Markdown ## Category from rule text."""
    lowered = text.lower()
    for category, keywords in CATEGORY_KEYWORDS:
        for keyword in keywords:
            if " " in keyword:
                if keyword in lowered:
                    return category
            elif re.search(rf"\b{re.escape(keyword)}\b", lowered):
                return category
    return "General"


def _tokenize_for_similarity(text: str) -> set[str]:
    tokens = re.findall(r"[a-z0-9]+", text.lower())
    return {t for t in tokens if len(t) > 1 and t not in STOPWORDS}


def _jaccard_similarity(a: set[str], b: set[str]) -> float:
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def derive_subject(text: str, existing_subjects: list[str] | None = None) -> str:
    """Derive a valid kebab-case subject, preferring an existing subject on strong overlap."""
    text_tokens = _tokenize_for_similarity(text)
    if existing_subjects:
        best_subject: str | None = None
        best_score = 0.0
        for subj in existing_subjects:
            subj_tokens = {t for t in subj.split("-") if len(t) > 1}
            if not subj_tokens:
                continue
            overlap = len(subj_tokens & text_tokens) / len(subj_tokens)
            if overlap >= 0.75 and overlap > best_score:
                best_score = overlap
                best_subject = subj
        if best_subject is not None:
            return best_subject

    raw_tokens = re.findall(r"[a-z0-9]+", text.lower())
    meaningful: list[str] = []
    for token in raw_tokens:
        if token in STOPWORDS or len(token) <= 1:
            continue
        if token not in meaningful:
            meaningful.append(token)
        if len(meaningful) >= 3:
            break
    if not meaningful:
        meaningful = [t for t in raw_tokens if t][:3] or ["session-rule"]
    candidate = "-".join(meaningful)
    candidate = re.sub(r"[^a-z0-9-]+", "-", candidate).strip("-")
    candidate = re.sub(r"-{2,}", "-", candidate)
    if not SUBJECT_PATTERN.fullmatch(candidate):
        return "session-rule"
    return candidate


def _infer_scope_from_text(
    text: str,
    repo_root: Path,
    default_scope_dir: Path,
    init_mod: Any | None = None,
    session_cwd: str | None = None,
    root: Path | None = None,
    global_file: Path | None = None,
    boundaries: list[dict[str, Any]] | None = None,
    extra_generic_names: frozenset[str] | None = None,
    placement_cache: dict[tuple[str, str], Path] | None = None,
) -> Path:
    """Resolve the tightest owning app/project directory using hierarchical placement rules.

    Prefers explicit path or app-name matches in text, then nearest owning app boundary
    for default_scope_dir or session_cwd, avoiding root-level dumping for app-specific rules.
    Reuses precomputed boundaries and memoizes by (anchor, text) when provided.
    """
    if init_mod is None:
        init_mod = _load_initialize_module()

    anchor = default_scope_dir
    if default_scope_dir == repo_root and session_cwd:
        try:
            cwd_path = Path(session_cwd).expanduser().resolve()
            cwd_path.relative_to(repo_root)
            if cwd_path.is_dir() and cwd_path != repo_root:
                anchor = cwd_path
        except (OSError, ValueError):
            pass

    cache_key = (str(anchor), text)
    if placement_cache is not None and cache_key in placement_cache:
        return placement_cache[cache_key]

    placement = init_mod.recommend_placement(
        anchor,
        text=text,
        root=root,
        global_file=global_file,
        boundaries=boundaries,
        extra_generic_names=extra_generic_names,
    )
    recommended = Path(placement["recommended_path"])
    result = recommended if recommended.is_dir() else default_scope_dir
    if placement_cache is not None:
        placement_cache[cache_key] = result
    return result


def extract_candidates_from_transcripts(
    transcripts: list[dict[str, Any]],
    target_dir: Path,
    repo_root: Path,
    root: Path | None = None,
    global_file: Path | None = None,
    init_mod: Any | None = None,
) -> dict[str, Any]:
    """Extract candidate expectations and compare against existing resolved EXPECTATIONS.md.

    Strictly read-only: never writes to any file.
    Discovers app boundaries once per run and redacts secrets before extraction.
    """
    if init_mod is None:
        init_mod = _load_initialize_module()
    boundaries = init_mod.discover_app_boundaries(repo_root)
    extra_generic_names = init_mod.load_repo_generic_app_names(repo_root)
    placement_cache: dict[tuple[str, str], Path] = {}
    resolved_cache: dict[str, dict[str, dict[str, Any]]] = {}

    def _get_existing_by_subject(scope_dir: Path) -> dict[str, dict[str, Any]]:
        key = str(scope_dir)
        if key not in resolved_cache:
            res = init_mod.resolve_expectations(
                scope_dir, root=root, global_file=global_file
            )
            resolved_cache[key] = {
                item["subject"]: item for item in res["expectations"]
            }
        return resolved_cache[key]

    candidates: list[dict[str, Any]] = []
    skipped_duplicates: list[dict[str, Any]] = []
    seen_candidate_keys: set[tuple[str, str]] = set()
    seen_candidate_tokens: list[tuple[str, set[str]]] = []

    for transcript in transcripts:
        harness = transcript.get("harness", "generic")
        session_id = transcript.get("session_id", "session")
        session_path = transcript.get("path", "")
        session_cwd = transcript.get("project_cwd")

        for turn in transcript.get("turns", []):
            if turn.get("role") != "user":
                continue
            turn_index = turn.get("turn_index", 0)
            turn_text = redact_secrets(turn.get("text", ""))
            for clause in _split_candidate_clauses(turn_text):
                if clause.endswith("?"):
                    continue
                if len(clause) < 15:
                    continue
                if not DIRECTIVE_PATTERN.search(clause):
                    continue

                expectation = redact_secrets(_normalize_rule_text(clause))
                if len(expectation) < 12:
                    continue

                scope_dir = _infer_scope_from_text(
                    clause,
                    repo_root,
                    target_dir,
                    init_mod=init_mod,
                    session_cwd=session_cwd,
                    root=root,
                    global_file=global_file,
                    boundaries=boundaries,
                    extra_generic_names=extra_generic_names,
                    placement_cache=placement_cache,
                )
                rel_scope = scope_dir.relative_to(repo_root).as_posix() or "."
                existing_by_subject = _get_existing_by_subject(scope_dir)
                subject = derive_subject(expectation, list(existing_by_subject.keys()))
                category = infer_category(expectation)
                cand_tokens = _tokenize_for_similarity(expectation)

                provenance = {
                    "harness": harness,
                    "session_id": session_id,
                    "session_path": session_path,
                    "turn_index": turn_index,
                    "snippet": redact_secrets(clause)[:160],
                }

                # Check against existing resolved expectations at this scope
                existing_match = existing_by_subject.get(subject)
                if existing_match is not None:
                    existing_tokens = _tokenize_for_similarity(existing_match["expectation"])
                    same_text = (
                        existing_match["expectation"].strip().casefold()
                        == expectation.strip().casefold()
                    )
                    if same_text or _jaccard_similarity(cand_tokens, existing_tokens) >= 0.8:
                        skipped_duplicates.append(
                            {
                                "scope": rel_scope,
                                "subject": subject,
                                "expectation": expectation,
                                "existing_subject": existing_match["subject"],
                                "existing_source": existing_match["source"],
                                "provenance": provenance,
                            }
                        )
                        continue
                    status = "override"
                    existing_info: dict[str, Any] | None = {
                        "subject": existing_match["subject"],
                        "category": existing_match["category"],
                        "expectation": existing_match["expectation"],
                        "source": existing_match["source"],
                    }
                else:
                    # Also check semantic duplicate against any existing subject in scope
                    dup_of: dict[str, Any] | None = None
                    for ex in existing_by_subject.values():
                        ex_tokens = _tokenize_for_similarity(ex["expectation"])
                        if (
                            ex["expectation"].strip().casefold() == expectation.strip().casefold()
                            or _jaccard_similarity(cand_tokens, ex_tokens) >= 0.8
                        ):
                            dup_of = ex
                            break
                    if dup_of is not None:
                        skipped_duplicates.append(
                            {
                                "scope": rel_scope,
                                "subject": subject,
                                "expectation": expectation,
                                "existing_subject": dup_of["subject"],
                                "existing_source": dup_of["source"],
                                "provenance": provenance,
                            }
                        )
                        continue
                    status = "new"
                    existing_info = None

                # Deduplicate within this suggestion batch
                dedupe_key = (rel_scope, subject)
                if dedupe_key in seen_candidate_keys:
                    continue
                if any(
                    prev_scope == rel_scope and _jaccard_similarity(cand_tokens, prev_tokens) >= 0.8
                    for prev_scope, prev_tokens in seen_candidate_tokens
                ):
                    continue

                seen_candidate_keys.add(dedupe_key)
                seen_candidate_tokens.append((rel_scope, cand_tokens))

                scope_options = ["global"]
                if rel_scope not in scope_options:
                    scope_options.append(rel_scope)
                if "." not in scope_options:
                    scope_options.append(".")

                candidates.append(
                    {
                        "scope": rel_scope,
                        "scope_options": scope_options,
                        "target_file": (
                            "EXPECTATIONS.md"
                            if rel_scope == "."
                            else f"{rel_scope}/EXPECTATIONS.md"
                        ),
                        "category": category,
                        "subject": subject,
                        "expectation": expectation,
                        "status": status,
                        "existing": existing_info,
                        "provenance": provenance,
                    }
                )

    return {
        "repo_root": str(repo_root),
        "target": str(target_dir),
        "global_file": str(init_mod.get_global_expectations_path(global_file)),
        "requires_confirmation": True,
        "requires_scope_confirmation": True,
        "candidates": candidates,
        "skipped_duplicates": skipped_duplicates,
    }


def format_discovered_markdown(result: dict[str, Any]) -> str:
    lines = [
        "# Discovered Sessions",
        "",
        f"- Project filter: `{result['project']}`" if result["project"] else "- Project filter: none (all projects)",
        f"- Harness: `{result['harness']}`",
        f"- Sessions returned: {len(result['sessions'])} (total matched: {result['total_found']})",
    ]
    if not result["sessions"]:
        lines.extend(["", "No matching session transcripts found."])
    else:
        lines.append("")
        for idx, item in enumerate(result["sessions"], start=1):
            cwd_note = f" | cwd: `{item['project_cwd']}`" if item.get("project_cwd") else ""
            lines.append(
                f"{idx}. `[{item['harness']}]` `{item['path']}` "
                f"*(modified: {item['modified_at'] or 'unknown'}{cwd_note})*"
            )
    if result["warnings"]:
        lines.extend(["", "## Warnings", ""])
        for warning in result["warnings"]:
            lines.append(f"- {warning}")
    return "\n".join(lines) + "\n"


def format_read_markdown(sessions: list[dict[str, Any]], warnings: list[str]) -> str:
    lines = ["# Session Transcripts", ""]
    if not sessions:
        lines.append("No session transcripts loaded.")
    for sess in sessions:
        lines.append(f"## [{sess['harness']}] {sess['session_id']}")
        lines.append(f"- Path: `{sess['path']}`")
        if sess.get("project_cwd"):
            lines.append(f"- Project CWD: `{sess['project_cwd']}`")
        lines.append(f"- Turns: {len(sess['turns'])}")
        lines.append("")
        for turn in sess["turns"]:
            lines.append(f"**Turn {turn['turn_index']} ({turn['role']}):** {turn['text']}")
            lines.append("")
    if warnings:
        lines.extend(["## Warnings", ""])
        for warning in warnings:
            lines.append(f"- {warning}")
    return "\n".join(lines).rstrip() + "\n"


def format_suggestions_markdown(result: dict[str, Any]) -> str:
    lines = [
        "# Suggested Candidate Expectations",
        "",
        "> No `EXPECTATIONS.md` files were modified. Review each candidate below, explicitly",
        "> accept, edit, or reject it, and confirm whether each accepted rule should be placed",
        "> **globally** (every project on this machine) or **per-app / per-project** before writing.",
        "",
        f"- Repository root: `{result['repo_root']}`",
        f"- Default scope: `{result['target']}`",
        f"- Global expectations file: `{result.get('global_file', '')}`",
        f"- Sessions analyzed: {result['sessions_analyzed']}",
    ]
    candidates = result["candidates"]
    if not candidates:
        lines.extend(["", "No new candidate expectations found."])
    else:
        lines.append("")
        for idx, cand in enumerate(candidates, start=1):
            badge = (
                f"potential override of `{cand['existing']['source']}`"
                if cand["status"] == "override" and cand.get("existing")
                else "new"
            )
            prov = cand["provenance"]
            scope_opts = ", ".join(f"`{opt}`" for opt in cand.get("scope_options", ["global", cand["scope"]]))
            lines.append(f"### {idx}. `{cand['target_file']}` ({badge})")
            lines.append(f"- Scope choices (ask user before writing): {scope_opts}")
            lines.append(f"- Category: `## {cand['category']}`")
            lines.append(f"- Rule: `- \`{cand['subject']}\`: {cand['expectation']}`")
            lines.append(
                f"- Provenance: {prov['harness']} session `{prov['session_id']}` (turn {prov['turn_index']})"
            )
            if cand["status"] == "override" and cand.get("existing"):
                ex = cand["existing"]
                lines.append(
                    f"- Existing rule (`{ex['source']}`): `- \`{ex['subject']}\`: {ex['expectation']}`"
                )
            lines.append("")

    skipped = result["skipped_duplicates"]
    if skipped:
        lines.extend(["## Skipped Duplicates", ""])
        for dup in skipped:
            lines.append(
                f"- `{dup['subject']}` in `{dup['scope']}` already covered by "
                f"`{dup['existing_subject']}` ({dup['existing_source']})"
            )
        lines.append("")

    warnings = result.get("warnings", [])
    if warnings:
        lines.extend(["## Warnings", ""])
        for warning in warnings:
            lines.append(f"- {warning}")
    return "\n".join(lines).rstrip() + "\n"


def _add_source_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--project",
        help="Project directory used to filter discovered harness sessions (default: current directory).",
    )
    parser.add_argument(
        "--all-projects",
        action="store_true",
        help="Include discovered sessions from all projects instead of filtering to --project.",
    )
    parser.add_argument(
        "--harness",
        choices=("all", "claude", "codex", "cursor", "generic"),
        default="all",
        help="Limit session discovery to one harness (default: all).",
    )
    parser.add_argument(
        "--claude-dir",
        action="append",
        default=[],
        help="Additional Claude Code config directory (repeatable).",
    )
    parser.add_argument(
        "--codex-dir",
        action="append",
        default=[],
        help="Additional Codex config directory (repeatable).",
    )
    parser.add_argument(
        "--cursor-dir",
        action="append",
        default=[],
        help="Additional Cursor config or transcript directory (repeatable).",
    )
    parser.add_argument(
        "--path",
        action="append",
        default=[],
        help="Explicit session transcript file or directory to include (repeatable).",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=20,
        help="Maximum number of sessions to include, newest first (default: 20).",
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Discover, read, and suggest candidate expectations from current or past "
            "coding-agent sessions (strictly read-only)."
        )
    )
    subparsers = parser.add_subparsers(dest="subcommand", required=True)

    discover_parser = subparsers.add_parser(
        "discover",
        help="Discover past session transcripts across Claude Code, Codex, Cursor, and explicit paths.",
    )
    _add_source_arguments(discover_parser)
    discover_parser.add_argument(
        "--format",
        choices=("markdown", "json"),
        default="markdown",
    )

    read_parser = subparsers.add_parser(
        "read",
        help="Read and normalize turns from discovered or explicit session transcripts.",
    )
    _add_source_arguments(read_parser)
    read_parser.add_argument(
        "--roles",
        default="user,assistant",
        help="Comma-separated roles to include (default: user,assistant).",
    )
    read_parser.add_argument(
        "--max-turns",
        type=int,
        default=80,
        help="Maximum turns per session (default: 80).",
    )
    read_parser.add_argument(
        "--max-chars",
        type=int,
        default=1200,
        help="Maximum characters per turn (default: 1200).",
    )
    read_parser.add_argument(
        "--format",
        choices=("markdown", "json"),
        default="markdown",
    )

    suggest_parser = subparsers.add_parser(
        "suggest",
        help=(
            "Extract candidate expectations from current/past session context and compare "
            "against existing resolved EXPECTATIONS.md without modifying any files."
        ),
    )
    _add_source_arguments(suggest_parser)
    suggest_parser.add_argument(
        "--target",
        default=".",
        help="Default target folder for resolving existing expectations and scoping rules (default: .).",
    )
    suggest_parser.add_argument(
        "--root",
        help="Explicit workspace root boundary (optional; defaults to enclosing .git root).",
    )
    suggest_parser.add_argument(
        "--global-file",
        help="Override the global EXPECTATIONS.md file path.",
    )
    suggest_parser.add_argument(
        "--text",
        action="append",
        default=[],
        help="Current-session guidance or correction text to analyze directly (repeatable).",
    )
    suggest_parser.add_argument(
        "--stdin",
        action="store_true",
        help="Read current-session transcript or notes from stdin.",
    )
    suggest_parser.add_argument(
        "--no-discover",
        action="store_true",
        help="Skip auto-discovering past harness sessions (analyze only --text, --stdin, and --path).",
    )
    suggest_parser.add_argument(
        "--format",
        choices=("markdown", "json"),
        default="markdown",
    )

    return parser


def run(arguments: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(arguments)

    try:
        if getattr(args, "all_projects", False):
            print(
                "Warning: --all-projects is enabled; sessions from other projects may be included.",
                file=sys.stderr,
            )

        if args.subcommand == "discover":
            project_path = Path(args.project) if args.project else None
            result = discover_sessions(
                project=project_path,
                all_projects=args.all_projects,
                harness=args.harness,
                claude_dirs=args.claude_dir,
                codex_dirs=args.codex_dir,
                cursor_dirs=args.cursor_dir,
                explicit_paths=args.path,
                limit=args.limit,
            )
            if args.format == "json":
                print(json.dumps(result, indent=2))
            else:
                print(format_discovered_markdown(result), end="")
            return 0

        if args.subcommand == "read":
            roles = frozenset(
                r.strip().lower() for r in args.roles.split(",") if r.strip()
            )
            project_path = Path(args.project) if args.project else None
            discovered = discover_sessions(
                project=project_path,
                all_projects=args.all_projects,
                harness=args.harness,
                claude_dirs=args.claude_dir,
                codex_dirs=args.codex_dir,
                cursor_dirs=args.cursor_dir,
                explicit_paths=args.path,
                limit=args.limit,
            )
            transcripts: list[dict[str, Any]] = []
            warnings = list(discovered["warnings"])
            for entry in discovered["sessions"]:
                parsed = parse_session_file(
                    Path(entry["path"]),
                    harness=entry["harness"],
                    roles=roles,
                    max_turns=args.max_turns,
                    max_chars=args.max_chars,
                )
                warnings.extend(parsed["warnings"])
                transcripts.append(parsed)
            if args.format == "json":
                print(
                    json.dumps(
                        {
                            "sessions": transcripts,
                            "warnings": warnings,
                        },
                        indent=2,
                    )
                )
            else:
                print(format_read_markdown(transcripts, warnings), end="")
            return 0

        if args.subcommand == "suggest":
            init_mod = _load_initialize_module()
            target_path = Path(args.target).expanduser().resolve()
            if not target_path.exists():
                raise ValueError(f"Target path does not exist: {target_path}")
            target_dir = target_path if target_path.is_dir() else target_path.parent
            root_path = Path(args.root) if args.root else None
            global_path = Path(args.global_file) if args.global_file else None
            repo_root = init_mod.resolve_repository_root(target_dir, root_path)

            transcripts = []
            warnings = []

            # Current-session direct text / stdin inputs
            if args.text:
                turns = [
                    {
                        "turn_index": idx,
                        "role": "user",
                        "text": text,
                        "timestamp": None,
                    }
                    for idx, text in enumerate(args.text, start=1)
                ]
                transcripts.append(
                    {
                        "harness": "current-session",
                        "session_id": "current",
                        "path": "<current-session>",
                        "project_cwd": str(target_dir),
                        "modified_at": "",
                        "turns": turns,
                        "malformed_lines": 0,
                        "warnings": [],
                    }
                )

            if args.stdin:
                stdin_text = sys.stdin.read()
                if stdin_text.strip():
                    transcripts.append(
                        {
                            "harness": "current-session",
                            "session_id": "stdin",
                            "path": "<stdin>",
                            "project_cwd": str(target_dir),
                            "modified_at": "",
                            "turns": _parse_plain_text_transcript(stdin_text),
                            "malformed_lines": 0,
                            "warnings": [],
                        }
                    )

            # Past session files (explicit --path or auto-discovered across harnesses)
            should_discover = (not args.no_discover) or bool(args.path)
            if should_discover:
                project_path = Path(args.project) if args.project else repo_root
                effective_harness = "generic" if args.no_discover else args.harness
                discovered = discover_sessions(
                    project=project_path,
                    all_projects=args.all_projects,
                    harness=effective_harness,
                    claude_dirs=args.claude_dir,
                    codex_dirs=args.codex_dir,
                    cursor_dirs=args.cursor_dir,
                    explicit_paths=args.path,
                    limit=args.limit,
                )
                warnings.extend(discovered["warnings"])
                for entry in discovered["sessions"]:
                    parsed = parse_session_file(
                        Path(entry["path"]),
                        harness=entry["harness"],
                        roles=frozenset({"user"}),
                    )
                    warnings.extend(parsed["warnings"])
                    transcripts.append(parsed)

            suggestion_result = extract_candidates_from_transcripts(
                transcripts=transcripts,
                target_dir=target_dir,
                repo_root=repo_root,
                root=root_path,
                global_file=global_path,
            )
            suggestion_result["sessions_analyzed"] = len(transcripts)
            suggestion_result["warnings"] = warnings

            if args.format == "json":
                print(json.dumps(suggestion_result, indent=2))
            else:
                print(format_suggestions_markdown(suggestion_result), end="")
            return 0
    except (OSError, ValueError) as error:
        print(f"Error: {error}", file=sys.stderr)
        return 2
    return 2


if __name__ == "__main__":
    raise SystemExit(run())
