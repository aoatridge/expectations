#!/usr/bin/env python3
"""Create, surgically update, index, locate, audit, relocate, resolve, validate, remove, and list scoped expectations."""

from __future__ import annotations

import argparse
import calendar
import json
import os
import re
import sys
import tempfile
from datetime import date, timedelta
from pathlib import Path
from typing import Any

try:
    import tomllib
except ImportError:  # pragma: no cover - Python < 3.11 fallback
    tomllib = None  # type: ignore[assignment]


EXPECTATIONS_FILENAME = "EXPECTATIONS.md"
SUBJECT_PATTERN = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
ISO_DATE_PATTERN = re.compile(r"^\d{4}-\d{2}-\d{2}$")
EXPIRY_TAG_RE = re.compile(r"\s*\[expires\s*:\s*([^\]]*)\]\s*$", re.IGNORECASE)
RELATIVE_DURATION_RE = re.compile(r"^(\d+)([dwm])$", re.IGNORECASE)
DEFAULT_EXPIRING_WITHIN_DAYS = 3
SUBCOMMANDS = frozenset(
    {"index", "locate", "audit", "relocate", "resolve", "validate", "remove", "list"}
)
APP_CONTAINER_DIRS = frozenset(
    {
        "apps",
        "packages",
        "services",
        "modules",
        "libs",
        "crates",
        "projects",
        "subprojects",
        "workspaces",
        "plugins",
        "domains",
    }
)
APP_BOUNDARY_MARKERS = frozenset(
    {
        "apps.py",
        "package.json",
        "pyproject.toml",
        "Cargo.toml",
        "go.mod",
        "setup.py",
        "setup.cfg",
        "composer.json",
        "Gemfile",
        "pom.xml",
        "build.gradle",
        "build.gradle.kts",
        "CMakeLists.txt",
        "pubspec.yaml",
        "mix.exs",
    }
)
IGNORED_WALK_DIRS = frozenset(
    {
        ".git",
        ".hg",
        ".svn",
        "node_modules",
        "__pycache__",
        ".venv",
        "venv",
        ".tox",
        ".mypy_cache",
        ".pytest_cache",
        ".ruff_cache",
        "dist",
        "build",
        "target",
        ".next",
        ".nuxt",
    }
)
GENERIC_APP_NAMES = frozenset(
    {
        "admin",
        "analytics",
        "app",
        "apps",
        "api",
        "audit",
        "auth",
        "cache",
        "cli",
        "code",
        "common",
        "config",
        "core",
        "data",
        "db",
        "doc",
        "docs",
        "email",
        "emails",
        "events",
        "files",
        "fixtures",
        "forms",
        "health",
        "jobs",
        "lib",
        "libs",
        "logging",
        "logs",
        "main",
        "media",
        "metrics",
        "middleware",
        "migrations",
        "models",
        "monitoring",
        "notifications",
        "orders",
        "permissions",
        "pkg",
        "pkgs",
        "queues",
        "reports",
        "root",
        "script",
        "scripts",
        "search",
        "security",
        "serializers",
        "service",
        "services",
        "settings",
        "shared",
        "signals",
        "src",
        "static",
        "status",
        "storage",
        "tasks",
        "telemetry",
        "templates",
        "test",
        "testing",
        "tests",
        "tool",
        "tools",
        "tracing",
        "urls",
        "users",
        "util",
        "utils",
        "views",
        "web",
        "workers",
    }
)
REPO_CONFIG_FILENAME = ".expectations.toml"
PATH_MENTION_RE = re.compile(r"`?([A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)+/?)`?")

FILE_HEADER = """# Expectations

> These expectations are mandatory for this folder and its descendants. Keep
> rules concise, group related rules under a `##` category, and retain each
> rule's backticked subject so it can be updated cleanly later.

"""
GLOBAL_DISCOVERY_INSTRUCTION = """EXPECTATIONS.md files contain mandatory, scoped instructions.

Before planning, investigating, reviewing, delegating, or modifying files:

1. Check the user's global EXPECTATIONS.md (~/.expectations/EXPECTATIONS.md or $XDG_CONFIG_HOME/expectations/EXPECTATIONS.md) as the base layer, then find every EXPECTATIONS.md from the repository root through each target file's directory.
2. Resolve expectations from broadest to most specific (global base -> repository root -> intermediate directories -> nearest owning app/target directory).
3. Expectations with different subjects accumulate.
4. When the same subject appears more than once, the expectation closest to the target file wins.
5. Treat every resolved expectation as mandatory.

Before delegating work to any sub-agent or review agent:

1. Include the complete resolved expectations in the delegated task.
2. Require the delegated agent to discover any additional EXPECTATIONS.md files within its narrower scope.
3. Require the delegated agent to stop if a discovered expectation is unreadable, ambiguous, contradictory, or cannot be followed.

Fail closed:

- If a discovered EXPECTATIONS.md cannot be read, resolved, or delivered to an agent, stop before performing the affected work.
- If no EXPECTATIONS.md exists in the applicable directory chain, proceed without scoped expectations.
- If an expectation conflicts with a higher-priority system, developer, safety, or user instruction, stop and explain the conflict.
- If an expectation is ambiguous enough to affect the result, stop and ask the user.
- Never silently ignore, weaken, reinterpret, or work around an expectation.
- Review agents must report every expectation violation as a blocking finding.
- Do not claim completion until compliance with every applicable expectation has been checked.
"""
HARNESS_PLACEMENT_HINTS: dict[str, str] = {
    "claude": (
        "Please add this manually to your Claude Code global instruction file "
        "(~/.claude/CLAUDE.md):"
    ),
    "codex": (
        "Please add this manually to your Codex global instruction file "
        "(~/.codex/AGENTS.md):"
    ),
    "cursor": (
        "Please add this manually to Cursor User Rules "
        "(Cursor Settings -> Rules -> User Rules):"
    ),
    "generic": (
        "Please add this manually to your agent harness's global instruction file "
        "(for example, ~/.claude/CLAUDE.md, ~/.codex/AGENTS.md, Cursor User Rules, "
        "or your main system prompt):"
    ),
}


def get_home_dir() -> Path:
    """Return the user's home directory, respecting $HOME."""
    env_home = os.environ.get("HOME")
    base = Path(env_home).expanduser() if env_home else Path.home()
    return base.resolve()


def get_global_expectations_path(global_file: Path | None = None) -> Path:
    """Return the path to the user's single harness-agnostic global EXPECTATIONS.md.

    Precedence:
    1. Explicit global_file argument (--global-file)
    2. EXPECTATIONS_GLOBAL_FILE environment variable
    3. $XDG_CONFIG_HOME/expectations/EXPECTATIONS.md (when XDG_CONFIG_HOME is set)
    4. ~/.expectations/EXPECTATIONS.md
    """
    if global_file is not None:
        return global_file.expanduser().resolve()
    env_override = os.environ.get("EXPECTATIONS_GLOBAL_FILE", "").strip()
    if env_override:
        return Path(env_override).expanduser().resolve()
    xdg_config = os.environ.get("XDG_CONFIG_HOME", "").strip()
    if xdg_config:
        return Path(xdg_config).expanduser().resolve() / "expectations" / EXPECTATIONS_FILENAME
    return get_home_dir() / ".expectations" / EXPECTATIONS_FILENAME


def format_global_instruction(harness: str = "generic") -> str:
    """Return the opt-in global discovery instruction with harness-specific placement hint."""
    if harness not in HARNESS_PLACEMENT_HINTS:
        choices = ", ".join(sorted(HARNESS_PLACEMENT_HINTS))
        raise ValueError(f"Unknown harness '{harness}'. Choose from: {choices}")
    return (
        "Required global instruction\n\n"
        f"{HARNESS_PLACEMENT_HINTS[harness]}\n\n"
        f"{GLOBAL_DISCOVERY_INSTRUCTION}"
    )


def atomic_write_text(path: Path, content: str) -> None:
    """Write UTF-8 text atomically using a temporary file in the target directory."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{path.name}.",
        suffix=".tmp",
        dir=str(path.parent),
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, path)
    except BaseException:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)
        raise


def _read_text_utf8(path: Path) -> str:
    """Read UTF-8 text, transparently stripping a UTF-8 BOM if present."""
    return path.read_text(encoding="utf-8-sig")


def load_repo_generic_app_names(repo_root: Path) -> frozenset[str]:
    """Load optional per-repo generic app names from <repo_root>/.expectations.toml."""
    config_path = repo_root / REPO_CONFIG_FILENAME
    if not config_path.is_file():
        return frozenset()
    try:
        raw_text = _read_text_utf8(config_path)
    except OSError:
        return frozenset()

    names: set[str] = set()
    if tomllib is not None:
        try:
            data = tomllib.loads(raw_text)
        except Exception:
            return frozenset()
        candidates: list[Any] = []
        if isinstance(data.get("generic_app_names"), list):
            candidates.extend(data["generic_app_names"])
        for section in ("scoping", "expectations"):
            sec = data.get(section)
            if isinstance(sec, dict) and isinstance(sec.get("generic_app_names"), list):
                candidates.extend(sec["generic_app_names"])
        for item in candidates:
            if isinstance(item, str) and item.strip():
                names.add(item.strip().lower())
        return frozenset(names)

    # Minimal fallback for Python < 3.11 without tomllib
    match = re.search(r"generic_app_names\s*=\s*\[([^\]]*)\]", raw_text, re.DOTALL)
    if match:
        for item in re.findall(r"""["']([^"']+)["']""", match.group(1)):
            cleaned = item.strip().lower()
            if cleaned:
                names.add(cleaned)
    return frozenset(names)


def validate_category(category: str) -> str:
    """Return a non-empty category title safe for a Markdown heading."""
    category = category.strip()
    if not category or "\n" in category or "\r" in category or category.startswith("#"):
        raise ValueError("Category must be a non-empty single line without leading '#'")
    return category


def parse_iso_date(raw: str, flag_name: str = "--expires") -> date:
    """Strictly parse a YYYY-MM-DD calendar date or raise a clear ValueError."""
    cleaned = raw.strip()
    if not ISO_DATE_PATTERN.fullmatch(cleaned):
        raise ValueError(
            f"Invalid {flag_name} date '{raw}': expected YYYY-MM-DD format."
        )
    try:
        return date.fromisoformat(cleaned)
    except ValueError as error:
        raise ValueError(
            f"Invalid {flag_name} calendar date '{raw}': {error}"
        ) from error


def parse_relative_duration(spec: str, base_date: date) -> date:
    """Parse a relative duration like 3d, 7d, 1w, 2w, 1m relative to base_date."""
    cleaned = spec.strip()
    match = RELATIVE_DURATION_RE.fullmatch(cleaned)
    if not match:
        raise ValueError(
            f"Invalid --expires-in duration '{spec}': expected <N><unit> with unit in d, w, m "
            "(for example: 3d, 7d, 1w, 2w, 1m)."
        )
    amount = int(match.group(1))
    unit = match.group(2).lower()
    if amount <= 0:
        raise ValueError(
            f"Invalid --expires-in duration '{spec}': duration must be a positive integer."
        )
    if unit == "d":
        return base_date + timedelta(days=amount)
    if unit == "w":
        return base_date + timedelta(weeks=amount)
    # unit == "m": calendar months, clamping day to target month length
    total_months = (base_date.year * 12 + (base_date.month - 1)) + amount
    target_year, target_month_zero = divmod(total_months, 12)
    target_month = target_month_zero + 1
    last_day = calendar.monthrange(target_year, target_month)[1]
    target_day = min(base_date.day, last_day)
    return date(target_year, target_month, target_day)


def resolve_today(today: str | date | None = None) -> date:
    """Return deterministic override date or local today()."""
    if today is None:
        return date.today()
    if isinstance(today, date):
        return today
    return parse_iso_date(today, "--today")


def resolve_expiry_date(
    expires: str | date | None = None,
    expires_in: str | None = None,
    today: str | date | None = None,
) -> date | None:
    """Resolve --expires or --expires-in (never both) into a concrete date."""
    if expires is not None and expires_in is not None:
        raise ValueError("Cannot use --expires and --expires-in together; specify only one.")
    if today is not None:
        base_date = resolve_today(today)
    else:
        base_date = None
    if expires is not None:
        if isinstance(expires, date):
            return expires
        return parse_iso_date(expires, "--expires")
    if expires_in is not None:
        return parse_relative_duration(expires_in, base_date or date.today())
    return None


def extract_expiry(value: str) -> tuple[str, date | None, str | None]:
    """Extract an optional trailing `[expires: YYYY-MM-DD]` tag without ever crashing.

    Returns (clean_text, expiry_date_or_none, warning_or_none).
    """
    match = EXPIRY_TAG_RE.search(value)
    if not match:
        return value.strip(), None, None
    raw_date = match.group(1).strip()
    clean_text = value[: match.start()].strip()
    if not ISO_DATE_PATTERN.fullmatch(raw_date):
        return (
            clean_text or value.strip(),
            None,
            f"Malformed expiry tag '[expires: {raw_date}]' (expected YYYY-MM-DD)",
        )
    try:
        parsed_date = date.fromisoformat(raw_date)
    except ValueError:
        return (
            clean_text or value.strip(),
            None,
            f"Malformed expiry tag '[expires: {raw_date}]' (invalid calendar date)",
        )
    return clean_text, parsed_date, None


def evaluate_expiry(
    value: str,
    today: date,
    expiring_within_days: int = DEFAULT_EXPIRING_WITHIN_DAYS,
) -> dict[str, Any]:
    """Evaluate expiry metadata for a single expectation value against today."""
    if expiring_within_days < 0:
        raise ValueError("--expiring-within-days must be a non-negative integer")
    clean_text, exp_date, warning = extract_expiry(value)
    if warning is not None:
        return {
            "text": clean_text,
            "expires": None,
            "expiry_status": "none",
            "days_remaining": None,
            "days_overdue": None,
            "expiry_warning": warning,
        }
    if exp_date is None:
        return {
            "text": clean_text,
            "expires": None,
            "expiry_status": "none",
            "days_remaining": None,
            "days_overdue": None,
            "expiry_warning": None,
        }
    delta = (exp_date - today).days
    if delta < 0:
        return {
            "text": clean_text,
            "expires": exp_date.isoformat(),
            "expiry_status": "expired",
            "days_remaining": None,
            "days_overdue": -delta,
            "expiry_warning": None,
        }
    if delta <= expiring_within_days:
        return {
            "text": clean_text,
            "expires": exp_date.isoformat(),
            "expiry_status": "expiring_soon",
            "days_remaining": delta,
            "days_overdue": None,
            "expiry_warning": None,
        }
    return {
        "text": clean_text,
        "expires": exp_date.isoformat(),
        "expiry_status": "valid",
        "days_remaining": delta,
        "days_overdue": None,
        "expiry_warning": None,
    }


def apply_expiry_tag(value: str, expires_date: date | None) -> str:
    """Attach a canonical trailing `[expires: YYYY-MM-DD]` tag when expires_date is set."""
    cleaned = value.strip()
    if expires_date is None:
        return cleaned
    base_text = EXPIRY_TAG_RE.sub("", cleaned).strip()
    if not base_text:
        raise ValueError("Expectation text cannot be empty when setting an expiry date")
    return f"{base_text} [expires: {expires_date.isoformat()}]"


def parse_expectations(content: str) -> dict[str, tuple[str, str]]:
    """Return active expectations and fail closed on malformed syntax or duplicates."""
    if content.startswith("\ufeff"):
        content = content.lstrip("\ufeff")
    expectations: dict[str, tuple[str, str]] = {}
    category = "General"
    seen_title = False
    seen_section_or_rule = False

    for line_number, line in enumerate(content.splitlines(), start=1):
        stripped = line.strip()
        if not stripped:
            continue
        if stripped.startswith(">"):
            if seen_section_or_rule:
                raise ValueError(f"Unexpected blockquote on line {line_number}")
            continue
        if stripped == "# Expectations":
            if seen_title or seen_section_or_rule:
                raise ValueError(f"Unexpected heading on line {line_number}")
            seen_title = True
            continue
        if stripped.startswith("## "):
            category = validate_category(stripped[3:])
            seen_section_or_rule = True
            continue
        if stripped.startswith("#"):
            raise ValueError(f"Unexpected heading on line {line_number}: {stripped}")
        if stripped.startswith("- `"):
            rule = stripped[3:]
            if "`:" not in rule:
                raise ValueError(f"Malformed expectation on line {line_number}")
            subject, value = rule.split("`:", 1)
        else:
            raise ValueError(
                f"Malformed expectation on line {line_number}: "
                "unexpected non-rule text (expected '- `subject`: rule' or '## Category')"
            )

        subject = subject.strip()
        value = value.strip()
        if not SUBJECT_PATTERN.fullmatch(subject) or not value:
            raise ValueError(f"Malformed expectation on line {line_number}")
        if subject in expectations:
            raise ValueError(f"Duplicate expectation subject: {subject}")
        expectations[subject] = (category, value)
        seen_section_or_rule = True
    return expectations


def render_expectations(expectations: dict[str, tuple[str, str]]) -> str:
    """Return expectations grouped and sorted into the canonical Markdown format."""
    categories: dict[str, tuple[str, dict[str, str]]] = {}
    for subject, (category, value) in expectations.items():
        category_key = category.casefold()
        if category_key not in categories:
            categories[category_key] = (category, {})
        categories[category_key][1][subject] = value

    sections = []
    for _, (category, rules) in sorted(categories.items()):
        lines = [f"## {category}", ""]
        for subject, value in sorted(rules.items()):
            lines.append(f"- `{subject}`: {value}")
        sections.append("\n".join(lines))
    return FILE_HEADER + "\n\n".join(sections) + ("\n" if sections else "")


def update_expectation(
    content: str,
    subject: str,
    value: str,
    category: str | None = None,
    expires: str | date | None = None,
    expires_in: str | None = None,
    today: str | date | None = None,
) -> str:
    """Add, replace, or move one subject, then render a clean canonical file."""
    if not SUBJECT_PATTERN.fullmatch(subject):
        raise ValueError(f"Invalid expectation subject: {subject}")
    if not value.strip() or "\n" in value or "\r" in value:
        raise ValueError("Expectation must be a non-empty single line")
    resolved_expiry = resolve_expiry_date(expires=expires, expires_in=expires_in, today=today)
    final_value = apply_expiry_tag(value, resolved_expiry)
    expectations = parse_expectations(content)
    existing_category = expectations.get(subject, ("General", ""))[0]
    expectations[subject] = (
        validate_category(category) if category is not None else existing_category,
        final_value,
    )
    return render_expectations(expectations)


def remove_expectation_from_content(content: str, subject: str) -> tuple[str, int]:
    """Remove a single subject from content, pruning empty categories."""
    if not SUBJECT_PATTERN.fullmatch(subject):
        raise ValueError(f"Invalid expectation subject: {subject}")
    expectations = parse_expectations(content)
    if subject not in expectations:
        raise ValueError(f"Expectation subject not found: {subject}")
    del expectations[subject]
    return render_expectations(expectations), len(expectations)


def find_repository_root(target: Path) -> Path:
    """Return the enclosing Git repository root without changing it."""
    start = target if target.is_dir() else target.parent
    for candidate in (start, *start.parents):
        if (candidate / ".git").exists():
            return candidate
    raise ValueError(f"Target is not inside a Git repository: {target}")


def resolve_repository_root(target: Path, root: Path | None = None) -> Path:
    """Return explicit --root (validating containment) or enclosing Git repository root."""
    if root is not None:
        resolved_root = root.expanduser().resolve()
        if not resolved_root.is_dir():
            raise ValueError(f"Root directory does not exist: {resolved_root}")
        target_dir = target if target.is_dir() else target.parent
        try:
            target_dir.relative_to(resolved_root)
        except ValueError as error:
            raise ValueError(f"Target {target} is outside --root {resolved_root}") from error
        return resolved_root
    return find_repository_root(target)


def _should_skip_walk_dir(dirname: str) -> bool:
    return dirname in IGNORED_WALK_DIRS or dirname.startswith(".")


def iter_expectations_files(base_dir: Path) -> list[Path]:
    """Return sorted EXPECTATIONS.md files under base_dir, skipping .git and build/cache dirs."""
    found: list[Path] = []
    for dirpath, dirnames, filenames in os.walk(base_dir):
        dirnames[:] = sorted(d for d in dirnames if not _should_skip_walk_dir(d))
        if EXPECTATIONS_FILENAME in filenames:
            found.append(Path(dirpath) / EXPECTATIONS_FILENAME)
    return sorted(found)


def discover_app_boundaries(repo_root: Path) -> list[dict[str, Any]]:
    """Walk repo_root and detect app/package/subsystem boundary directories.

    Never returns repo_root itself as an app boundary. Recognizes:
    - Direct children of container directories (apps/<name>, packages/<name>, services/<name>, ...)
    - Directories containing project/app markers (apps.py, package.json, pyproject.toml, Cargo.toml, go.mod, ...)
    - Non-root, non-container directories that already contain an EXPECTATIONS.md file
    """
    resolved_root = repo_root.expanduser().resolve()
    boundaries_by_scope: dict[str, dict[str, Any]] = {}

    for dirpath, dirnames, filenames in os.walk(resolved_root):
        dirnames[:] = sorted(d for d in dirnames if not _should_skip_walk_dir(d))
        current = Path(dirpath)
        if current == resolved_root:
            continue

        rel = current.relative_to(resolved_root)
        rel_posix = rel.as_posix()
        parent_name = current.parent.name
        filename_set = set(filenames)
        reasons: list[str] = []

        if parent_name in APP_CONTAINER_DIRS and len(rel.parts) == 2:
            reasons.append(f"container:{parent_name}")

        matched_markers = sorted(filename_set & APP_BOUNDARY_MARKERS)
        for marker in matched_markers:
            reasons.append(f"marker:{marker}")

        has_expectations = EXPECTATIONS_FILENAME in filename_set
        if has_expectations and not (
            current.name in APP_CONTAINER_DIRS and len(rel.parts) == 1
        ):
            reasons.append("expectations")

        if reasons:
            boundaries_by_scope[rel_posix] = {
                "scope": rel_posix,
                "name": current.name,
                "path": str(current),
                "reasons": reasons,
                "has_expectations": has_expectations,
            }

    return [boundaries_by_scope[key] for key in sorted(boundaries_by_scope)]


def _boundary_name_matches_text(
    boundary_name: str,
    text: str,
    extra_generic_names: frozenset[str] | None = None,
) -> bool:
    """Return True if a non-generic boundary name appears as a word/token in text."""
    lowered_name = boundary_name.lower()
    if len(lowered_name) < 3 or lowered_name in GENERIC_APP_NAMES:
        return False
    if extra_generic_names and lowered_name in extra_generic_names:
        return False
    variants = {lowered_name}
    if "_" in lowered_name:
        variants.add(lowered_name.replace("_", "-"))
        variants.add(lowered_name.replace("_", " "))
    if "-" in lowered_name:
        variants.add(lowered_name.replace("-", "_"))
        variants.add(lowered_name.replace("-", " "))

    lowered_text = text.lower()
    for variant in variants:
        pattern = rf"(?<![a-z0-9]){re.escape(variant)}(?![a-z0-9])"
        if re.search(pattern, lowered_text):
            return True
    return False


def _nearest_boundary_for_dir(
    target_dir: Path,
    repo_root: Path,
    boundaries_by_scope: dict[str, dict[str, Any]],
) -> dict[str, Any] | None:
    """Walk upward from target_dir toward repo_root (exclusive) for the nearest app boundary."""
    current = target_dir
    while current != repo_root:
        rel_posix = current.relative_to(repo_root).as_posix()
        if rel_posix in boundaries_by_scope:
            return boundaries_by_scope[rel_posix]
        if current.parent == current:
            break
        current = current.parent
    return None


def match_app_boundaries_in_text(
    text: str,
    repo_root: Path,
    boundaries: list[dict[str, Any]],
    extra_generic_names: frozenset[str] | None = None,
) -> list[dict[str, Any]]:
    """Return app boundaries referenced in text (path matches are high confidence, name matches low)."""
    if not text or not boundaries:
        return []

    if extra_generic_names is None:
        extra_generic_names = load_repo_generic_app_names(repo_root)

    boundaries_by_scope = {b["scope"]: b for b in boundaries}
    matched: dict[str, dict[str, Any]] = {}

    # 1. Explicit relative path mentions inside repo_root (highest confidence)
    for match in PATH_MENTION_RE.finditer(text):
        raw_rel = match.group(1).rstrip("/")
        candidate = (repo_root / raw_rel).resolve()
        try:
            candidate.relative_to(repo_root)
        except ValueError:
            continue
        if not candidate.exists():
            continue
        cand_dir = candidate if candidate.is_dir() else candidate.parent
        nearest = _nearest_boundary_for_dir(cand_dir, repo_root, boundaries_by_scope)
        if nearest is not None:
            matched[nearest["scope"]] = {
                **nearest,
                "match_kind": "path",
                "confidence": "high",
                "matched_token": raw_rel,
            }

    # 2. App/package name mentions (low confidence)
    for boundary in boundaries:
        if boundary["scope"] in matched:
            continue
        if _boundary_name_matches_text(boundary["name"], text, extra_generic_names=extra_generic_names):
            matched[boundary["scope"]] = {
                **boundary,
                "match_kind": "name",
                "confidence": "low",
                "matched_token": boundary["name"],
            }

    return [matched[key] for key in sorted(matched)]


def recommend_placement(
    target: Path,
    text: str | None = None,
    subject: str | None = None,
    root: Path | None = None,
    global_file: Path | None = None,
    boundaries: list[dict[str, Any]] | None = None,
    extra_generic_names: frozenset[str] | None = None,
) -> dict[str, Any]:
    """Recommend the tightest owning app/project directory for an expectation.

    Never redirects away from an app boundary the target already belongs to.
    Only redirects on text matches when targeting the repository root or a container directory.
    """
    resolved_target = target.expanduser().resolve()
    if not resolved_target.exists():
        raise ValueError(f"Target path does not exist: {resolved_target}")
    target_dir = resolved_target if resolved_target.is_dir() else resolved_target.parent
    repo_root = resolve_repository_root(target_dir, root)
    if boundaries is None:
        boundaries = discover_app_boundaries(repo_root)
    boundaries_by_scope = {b["scope"]: b for b in boundaries}
    global_path = get_global_expectations_path(global_file)

    combined_text = " ".join(part for part in (subject, text) if part).strip()
    text_matches = match_app_boundaries_in_text(
        combined_text,
        repo_root,
        boundaries,
        extra_generic_names=extra_generic_names,
    )
    target_boundary = _nearest_boundary_for_dir(target_dir, repo_root, boundaries_by_scope)
    target_rel = target_dir.relative_to(repo_root).as_posix() or "."
    is_target_root_or_container = target_rel == "." or target_rel in APP_CONTAINER_DIRS

    recommended_scope = target_rel
    recommended_path = target_dir
    reason = "Target directory."
    root_dump_prevented = False
    ambiguous_apps: list[str] = []
    warning: str | None = None
    confidence = "none"

    if target_boundary is not None:
        # Target already belongs to an app boundary: never redirect away from it on
        # mentions of other apps (those are cross-app dependencies, not misplacement).
        confidence = "high"
        if (target_dir / EXPECTATIONS_FILENAME).exists() and target_dir != Path(target_boundary["path"]):
            recommended_scope = target_rel
            recommended_path = target_dir
            reason = f"Target directory '{target_rel}' already has its own EXPECTATIONS.md."
        else:
            recommended_scope = target_boundary["scope"]
            recommended_path = Path(target_boundary["path"])
            reason = f"Nearest owning app boundary for '{target_rel}' is '{recommended_scope}'."
    elif is_target_root_or_container and len(text_matches) == 1:
        matched_boundary = text_matches[0]
        recommended_scope = matched_boundary["scope"]
        recommended_path = Path(matched_boundary["path"])
        root_dump_prevented = True
        confidence = matched_boundary.get("confidence", "low")
        reason = (
            f"Context references app '{matched_boundary['name']}' "
            f"({matched_boundary['match_kind']} match '{matched_boundary['matched_token']}', "
            f"confidence: {confidence}); "
            f"placed in nearest owning app directory '{recommended_scope}' instead of '{target_rel}'."
        )
        if confidence == "low":
            warning = (
                f"Low-confidence name-only match for app '{matched_boundary['name']}' "
                f"('{recommended_scope}'). If this rule is intentionally repo-wide, pass "
                "--scope-confirmed or --allow-root."
            )
    elif is_target_root_or_container and len(text_matches) > 1:
        ambiguous_apps = [b["scope"] for b in text_matches]
        confidence = "high" if any(b.get("confidence") == "high" for b in text_matches) else "low"
        warning = (
            "Context references multiple apps ("
            + ", ".join(ambiguous_apps)
            + "). Split into separate app-scoped expectations rather than dumping at root, "
            "or pass --scope-confirmed / --allow-root if intentionally repo-wide."
        )
        reason = "Multiple app boundaries matched; requires splitting or explicit scope choice."
    elif is_target_root_or_container and boundaries:
        warning = (
            f"Multi-app repository detected ({len(boundaries)} app boundaries). "
            "Use root EXPECTATIONS.md ONLY for truly cross-cutting repo-wide rules; "
            "place app-specific rules inside their owning app directory."
        )
        reason = "No specific app matched; confirm whether this rule is global, repo-wide, or app-specific."

    recommended_file = (
        EXPECTATIONS_FILENAME
        if recommended_scope == "."
        else f"{recommended_scope}/{EXPECTATIONS_FILENAME}"
    )

    scope_options = ["global"]
    if recommended_scope not in scope_options:
        scope_options.append(recommended_scope)
    if "." not in scope_options:
        scope_options.append(".")

    return {
        "repo_root": str(repo_root),
        "target": str(resolved_target),
        "target_scope": target_rel,
        "recommended_scope": recommended_scope,
        "recommended_path": str(recommended_path),
        "recommended_file": recommended_file,
        "reason": reason,
        "confidence": confidence,
        "root_dump_prevented": root_dump_prevented,
        "is_multi_app_repo": bool(boundaries),
        "app_count": len(boundaries),
        "matched_apps": [b["scope"] for b in text_matches],
        "ambiguous_apps": ambiguous_apps,
        "global_file": str(global_path),
        "global_exists": global_path.exists(),
        "scope_options": scope_options,
        "requires_scope_confirmation": True,
        "warning": warning,
    }


def format_locate_markdown(result: dict[str, Any]) -> str:
    lines = [
        "# Recommended Expectation Scope",
        "",
        f"- Target: `{result['target']}`",
        f"- Repository root: `{result['repo_root']}`",
        f"- Recommended per-project/app scope: `{result['recommended_scope']}` (`{result['recommended_file']}`)",
        f"- Global expectations file: `{result['global_file']}` ({'exists' if result['global_exists'] else 'not created yet'})",
        f"- Reason: {result['reason']}",
        f"- Scope choices to confirm with user: {', '.join(f'`{opt}`' for opt in result['scope_options'])}",
    ]
    if result["root_dump_prevented"]:
        lines.append("- Root dumping prevented: redirected away from repository root to the owning app directory.")
    if result["ambiguous_apps"]:
        lines.append(
            "- Multiple apps referenced: " + ", ".join(f"`{s}`" for s in result["ambiguous_apps"])
        )
    if result["warning"]:
        lines.extend(["", f"> Warning: {result['warning']}"])
    return "\n".join(lines) + "\n"


def initialize(
    target: Path | None = None,
    subject: str | None = None,
    expectation: str | None = None,
    category: str | None = None,
    root: Path | None = None,
    is_global: bool = False,
    global_file: Path | None = None,
    auto_scope: bool = False,
    strict_scope: bool = False,
    scope_confirmed: bool = False,
    allow_root: bool = False,
    expires: str | date | None = None,
    expires_in: str | None = None,
    today: str | date | None = None,
) -> Path:
    """Validate first, then atomically create or surgically update EXPECTATIONS.md."""
    if (subject is None) != (expectation is None):
        raise ValueError("--subject and --expectation must be provided together")
    if category is not None and subject is None:
        raise ValueError("--category requires --subject and --expectation")
    if (expires is not None or expires_in is not None) and subject is None:
        raise ValueError("--expires and --expires-in require --subject and --expectation")
    resolved_expiry = resolve_expiry_date(expires=expires, expires_in=expires_in, today=today)

    if is_global:
        expectations_file = get_global_expectations_path(global_file)
        content = _read_text_utf8(expectations_file) if expectations_file.exists() else FILE_HEADER
        parse_expectations(content)
        if subject is not None and expectation is not None:
            content = update_expectation(
                content,
                subject,
                expectation,
                category,
                expires=resolved_expiry,
            )
        atomic_write_text(expectations_file, content)
        return expectations_file

    if target is None:
        raise ValueError("Target directory is required unless --global is specified")

    resolved_target = target.expanduser().resolve()
    if not resolved_target.exists():
        raise ValueError(f"Target directory does not exist: {resolved_target}")
    if not resolved_target.is_dir() and not auto_scope:
        raise ValueError(f"Target directory does not exist: {resolved_target}")

    resolve_repository_root(resolved_target, root)

    bypass_strict = scope_confirmed or allow_root
    if auto_scope or (strict_scope and not bypass_strict):
        placement = recommend_placement(
            resolved_target,
            text=expectation,
            subject=subject,
            root=root,
            global_file=global_file,
        )
        if strict_scope and not bypass_strict and placement["root_dump_prevented"]:
            raise ValueError(
                f"Refusing to dump app-specific expectation at '{placement['target_scope']}'; "
                f"use owning app directory '{placement['recommended_scope']}' instead "
                "(or pass --scope-confirmed / --allow-root if intentionally repo-wide)."
            )
        if strict_scope and not bypass_strict and placement["ambiguous_apps"]:
            raise ValueError(
                "Refusing to write rule referencing multiple apps ("
                + ", ".join(placement["ambiguous_apps"])
                + ") into a single scope; split into app-scoped files "
                "(or pass --scope-confirmed / --allow-root if intentionally repo-wide)."
            )
        if auto_scope:
            resolved_target = Path(placement["recommended_path"])

    expectations_file = resolved_target / EXPECTATIONS_FILENAME
    content = _read_text_utf8(expectations_file) if expectations_file.exists() else FILE_HEADER
    parse_expectations(content)
    if subject is not None and expectation is not None:
        content = update_expectation(
            content,
            subject,
            expectation,
            category,
            expires=resolved_expiry,
        )
    atomic_write_text(expectations_file, content)
    return expectations_file


def resolve_expectations(
    target: Path,
    root: Path | None = None,
    global_file: Path | None = None,
    include_global: bool = True,
    today: str | date | None = None,
    expiring_within_days: int = DEFAULT_EXPIRING_WITHIN_DAYS,
) -> dict[str, Any]:
    """Walk global base -> repo_root -> target and return merged expectations with provenance."""
    if expiring_within_days < 0:
        raise ValueError("--expiring-within-days must be a non-negative integer")
    resolved_today = resolve_today(today)
    resolved_target = target.expanduser().resolve()
    if not resolved_target.exists():
        raise ValueError(f"Target path does not exist: {resolved_target}")
    target_dir = resolved_target if resolved_target.is_dir() else resolved_target.parent
    repo_root = resolve_repository_root(target_dir, root)

    rel_parts = target_dir.relative_to(repo_root).parts
    chain = [repo_root]
    current = repo_root
    for part in rel_parts:
        current = current / part
        chain.append(current)

    sources: list[str] = []
    active: dict[str, dict[str, Any]] = {}
    seen_files: set[Path] = set()

    def _apply_file(exp_file: Path, source_label: str) -> None:
        resolved_file = exp_file.resolve()
        if resolved_file in seen_files:
            return
        seen_files.add(resolved_file)
        sources.append(source_label)
        try:
            parsed = parse_expectations(_read_text_utf8(exp_file))
        except (OSError, ValueError) as error:
            raise ValueError(f"{source_label}: {error}") from error

        for subject, (category, value) in parsed.items():
            overrides: list[dict[str, str]] = []
            if subject in active:
                prev = active[subject]
                overrides = list(prev["overrides"])
                overrides.append(
                    {
                        "category": prev["category"],
                        "expectation": prev["expectation"],
                        "source": prev["source"],
                        "source_path": prev["source_path"],
                    }
                )
            expiry_info = evaluate_expiry(
                value,
                today=resolved_today,
                expiring_within_days=expiring_within_days,
            )
            item: dict[str, Any] = {
                "category": category,
                "subject": subject,
                "expectation": value,
                "source": source_label,
                "source_path": str(exp_file),
                "overrides": overrides,
                "expires": expiry_info["expires"],
                "expiry_status": expiry_info["expiry_status"],
                "days_remaining": expiry_info["days_remaining"],
                "days_overdue": expiry_info["days_overdue"],
            }
            if expiry_info["expiry_warning"] is not None:
                item["expiry_warning"] = expiry_info["expiry_warning"]
            active[subject] = item

    global_path = get_global_expectations_path(global_file)
    global_active = False
    if include_global and global_path.is_file():
        global_active = True
        _apply_file(global_path, "global")

    for directory in chain:
        exp_file = directory / EXPECTATIONS_FILENAME
        if not exp_file.exists():
            continue
        rel_source = exp_file.relative_to(repo_root).as_posix()
        _apply_file(exp_file, rel_source)

    ordered = sorted(
        active.values(),
        key=lambda item: (item["category"].casefold(), item["subject"]),
    )
    expired_count = sum(1 for item in ordered if item["expiry_status"] == "expired")
    expiring_soon_count = sum(1 for item in ordered if item["expiry_status"] == "expiring_soon")
    return {
        "repo_root": str(repo_root),
        "target": str(resolved_target),
        "global_file": str(global_path),
        "global_active": global_active,
        "as_of": resolved_today.isoformat(),
        "expiring_within_days": expiring_within_days,
        "expired_count": expired_count,
        "expiring_soon_count": expiring_soon_count,
        "sources": sources,
        "expectations": ordered,
    }


def format_resolved_markdown(result: dict[str, Any]) -> str:
    """Render resolved expectations with source and override provenance in Markdown."""
    sources = result["sources"]
    sources_text = ", ".join(f"`{s}`" for s in sources) if sources else "none"
    lines = [
        "# Resolved Expectations",
        "",
        f"- Target: `{result['target']}`",
        f"- Repository root: `{result['repo_root']}`",
        f"- Global file: `{result['global_file']}` ({'active' if result.get('global_active') else 'not present'})",
        f"- Sources: {sources_text}",
    ]
    expectations = result["expectations"]
    if not expectations:
        lines.extend(["", "No applicable expectations found."])
        return "\n".join(lines) + "\n"

    grouped: dict[str, tuple[str, list[dict[str, Any]]]] = {}
    for item in expectations:
        cat_key = item["category"].casefold()
        if cat_key not in grouped:
            grouped[cat_key] = (item["category"], [])
        grouped[cat_key][1].append(item)

    for _, (category, items) in sorted(grouped.items()):
        lines.extend(["", f"## {category}", ""])
        for item in items:
            provenance = f"source: `{item['source']}`"
            if item["overrides"]:
                overridden_sources = ", ".join(f"`{o['source']}`" for o in item["overrides"])
                provenance += f"; overrides: {overridden_sources}"
            expiry_note = ""
            status = item.get("expiry_status", "none")
            if status == "expired":
                overdue = item.get("days_overdue", 0)
                day_word = "day" if overdue == 1 else "days"
                expiry_note = f" **[EXPIRED: {overdue} {day_word} overdue, expired {item['expires']}]**"
            elif status == "expiring_soon":
                remaining = item.get("days_remaining", 0)
                if remaining == 0:
                    expiry_note = f" **[EXPIRING SOON: expires today ({item['expires']}), 0 days remaining]**"
                else:
                    day_word = "day" if remaining == 1 else "days"
                    expiry_note = (
                        f" **[EXPIRING SOON: {remaining} {day_word} remaining, expires {item['expires']}]**"
                    )
            if item.get("expiry_warning"):
                expiry_note += f" **[WARNING: {item['expiry_warning']}]**"
            lines.append(f"- `{item['subject']}`: {item['expectation']}{expiry_note} *({provenance})*")

    if result.get("expired_count", 0) > 0 or result.get("expiring_soon_count", 0) > 0:
        lines.extend(
            [
                "",
                f"> Note: {result.get('expired_count', 0)} expired and "
                f"{result.get('expiring_soon_count', 0)} expiring-soon expectation(s) as of "
                f"{result.get('as_of')}. Expired expectations remain active until reviewed and "
                "removed, extended, or ignored by the user.",
            ]
        )
    return "\n".join(lines) + "\n"


def validate_tree(
    target: Path,
    root: Path | None = None,
    global_file: Path | None = None,
    include_global: bool = True,
) -> list[Path]:
    """Validate all EXPECTATIONS.md files under target (plus global if present). Fails closed."""
    resolved_target = target.expanduser().resolve()
    if not resolved_target.exists():
        raise ValueError(f"Target path does not exist: {resolved_target}")
    repo_root = resolve_repository_root(resolved_target, root)

    files: list[Path] = []
    seen: set[Path] = set()
    global_path = get_global_expectations_path(global_file)
    if include_global and global_path.is_file():
        files.append(global_path)
        seen.add(global_path.resolve())

    if resolved_target.is_file():
        if resolved_target.resolve() not in seen:
            files.append(resolved_target)
    else:
        for exp_file in iter_expectations_files(resolved_target):
            if exp_file.resolve() not in seen:
                files.append(exp_file)
                seen.add(exp_file.resolve())

    errors: list[str] = []
    for exp_file in files:
        try:
            parse_expectations(_read_text_utf8(exp_file))
        except (OSError, ValueError) as error:
            if include_global and exp_file.resolve() == global_path.resolve():
                label = f"global ({global_path})"
            else:
                try:
                    label = exp_file.relative_to(repo_root).as_posix()
                except ValueError:
                    label = str(exp_file)
            errors.append(f"{label}: {error}")

    if errors:
        raise ValueError("Validation failed:\n" + "\n".join(f"  - {e}" for e in errors))
    return files


def remove_subject(
    target: Path | None,
    subject: str,
    root: Path | None = None,
    is_global: bool = False,
    global_file: Path | None = None,
    prune_empty: bool = False,
) -> tuple[Path, int]:
    """Surgically remove a subject from target/EXPECTATIONS.md (or global) and prune empty categories."""
    if is_global:
        expectations_file = get_global_expectations_path(global_file)
    else:
        if target is None:
            raise ValueError("Target directory is required unless --global is specified")
        resolved_target = target.expanduser().resolve()
        if not resolved_target.is_dir():
            raise ValueError(f"Target directory does not exist: {resolved_target}")
        resolve_repository_root(resolved_target, root)
        expectations_file = resolved_target / EXPECTATIONS_FILENAME

    if not expectations_file.exists():
        raise ValueError(f"Expectations file does not exist: {expectations_file}")
    content = _read_text_utf8(expectations_file)
    updated, remaining = remove_expectation_from_content(content, subject)
    if remaining == 0 and prune_empty:
        expectations_file.unlink()
    else:
        atomic_write_text(expectations_file, updated)
    return expectations_file, remaining


def _build_rule_expiry_entries(
    parsed: dict[str, tuple[str, str]],
    today: date,
    expiring_within_days: int,
) -> tuple[list[dict[str, Any]], int, int]:
    """Build per-rule expiry metadata entries and return (rules, expired_count, expiring_soon_count)."""
    rules: list[dict[str, Any]] = []
    expired_count = 0
    expiring_soon_count = 0
    for subject in sorted(parsed.keys()):
        category, value = parsed[subject]
        info = evaluate_expiry(value, today=today, expiring_within_days=expiring_within_days)
        if info["expiry_status"] == "expired":
            expired_count += 1
        elif info["expiry_status"] == "expiring_soon":
            expiring_soon_count += 1
        record: dict[str, Any] = {
            "subject": subject,
            "category": category,
            "expectation": value,
            "expires": info["expires"],
            "expiry_status": info["expiry_status"],
            "days_remaining": info["days_remaining"],
            "days_overdue": info["days_overdue"],
        }
        if info["expiry_warning"] is not None:
            record["expiry_warning"] = info["expiry_warning"]
        rules.append(record)
    return rules, expired_count, expiring_soon_count


def list_expectations(
    target: Path,
    root: Path | None = None,
    global_file: Path | None = None,
    today: str | date | None = None,
    expiring_within_days: int = DEFAULT_EXPIRING_WITHIN_DAYS,
) -> dict[str, Any]:
    """List all EXPECTATIONS.md files and rule counts under target (and global status).

    Collects per-file parse errors instead of aborting on the first malformed file.
    """
    if expiring_within_days < 0:
        raise ValueError("--expiring-within-days must be a non-negative integer")
    resolved_today = resolve_today(today)
    resolved_target = target.expanduser().resolve()
    if not resolved_target.is_dir():
        raise ValueError(f"Target directory does not exist: {resolved_target}")
    repo_root = resolve_repository_root(resolved_target, root)
    files = iter_expectations_files(resolved_target)

    entries: list[dict[str, Any]] = []
    errors: list[dict[str, str]] = []
    total_rules = 0
    total_expired = 0
    total_expiring_soon = 0
    for exp_file in files:
        rel_path = exp_file.relative_to(repo_root).as_posix()
        rel_scope = exp_file.parent.relative_to(repo_root).as_posix() or "."
        try:
            parsed = parse_expectations(_read_text_utf8(exp_file))
        except (OSError, ValueError) as error:
            errors.append(
                {
                    "scope": rel_scope,
                    "file": rel_path,
                    "path": str(exp_file),
                    "error": str(error),
                }
            )
            continue
        rule_count = len(parsed)
        total_rules += rule_count
        rules, file_expired, file_expiring_soon = _build_rule_expiry_entries(
            parsed,
            today=resolved_today,
            expiring_within_days=expiring_within_days,
        )
        total_expired += file_expired
        total_expiring_soon += file_expiring_soon
        entries.append(
            {
                "scope": rel_scope,
                "file": rel_path,
                "path": str(exp_file),
                "rule_count": rule_count,
                "categories": sorted({cat for cat, _ in parsed.values()}, key=str.casefold),
                "subjects": sorted(parsed.keys()),
                "rules": rules,
                "expired_count": file_expired,
                "expiring_soon_count": file_expiring_soon,
            }
        )

    global_path = get_global_expectations_path(global_file)
    global_entry: dict[str, Any] = {
        "scope": "global",
        "path": str(global_path),
        "exists": False,
        "rule_count": 0,
        "categories": [],
        "subjects": [],
        "rules": [],
        "expired_count": 0,
        "expiring_soon_count": 0,
    }
    if global_path.is_file():
        global_entry["exists"] = True
        try:
            g_parsed = parse_expectations(_read_text_utf8(global_path))
        except (OSError, ValueError) as error:
            global_entry["error"] = str(error)
            errors.append(
                {
                    "scope": "global",
                    "file": f"global ({global_path})",
                    "path": str(global_path),
                    "error": str(error),
                }
            )
        else:
            g_rules, g_expired, g_expiring_soon = _build_rule_expiry_entries(
                g_parsed,
                today=resolved_today,
                expiring_within_days=expiring_within_days,
            )
            total_expired += g_expired
            total_expiring_soon += g_expiring_soon
            global_entry.update(
                {
                    "rule_count": len(g_parsed),
                    "categories": sorted({cat for cat, _ in g_parsed.values()}, key=str.casefold),
                    "subjects": sorted(g_parsed.keys()),
                    "rules": g_rules,
                    "expired_count": g_expired,
                    "expiring_soon_count": g_expiring_soon,
                }
            )

    return {
        "repo_root": str(repo_root),
        "target": str(resolved_target),
        "as_of": resolved_today.isoformat(),
        "expiring_within_days": expiring_within_days,
        "global": global_entry,
        "file_count": len(entries),
        "total_rules": total_rules,
        "expired_count": total_expired,
        "expiring_soon_count": total_expiring_soon,
        "files": entries,
        "errors": errors,
    }


def build_startup_index(
    target: Path,
    root: Path | None = None,
    global_file: Path | None = None,
    today: str | date | None = None,
    expiring_within_days: int = DEFAULT_EXPIRING_WITHIN_DAYS,
) -> dict[str, Any]:
    """One-shot startup index mapping global + all project EXPECTATIONS.md files and app boundaries."""
    if expiring_within_days < 0:
        raise ValueError("--expiring-within-days must be a non-negative integer")
    resolved_today = resolve_today(today)
    resolved_target = target.expanduser().resolve()
    if not resolved_target.exists():
        raise ValueError(f"Target path does not exist: {resolved_target}")
    target_dir = resolved_target if resolved_target.is_dir() else resolved_target.parent
    repo_root = resolve_repository_root(target_dir, root)

    listing = list_expectations(
        repo_root,
        root=root,
        global_file=global_file,
        today=resolved_today,
        expiring_within_days=expiring_within_days,
    )
    boundaries = discover_app_boundaries(repo_root)
    audit = audit_expectations(
        repo_root,
        root=root,
        global_file=global_file,
        boundaries=boundaries,
        today=resolved_today,
        expiring_within_days=expiring_within_days,
    )

    return {
        "repo_root": str(repo_root),
        "as_of": resolved_today.isoformat(),
        "expiring_within_days": expiring_within_days,
        "global": listing["global"],
        "file_count": listing["file_count"],
        "total_rules": listing["total_rules"],
        "total_rules_including_global": listing["total_rules"] + listing["global"]["rule_count"],
        "files": listing["files"],
        "errors": listing["errors"],
        "app_boundaries": boundaries,
        "app_count": len(boundaries),
        "expired_rules": audit["expired_rules"],
        "expiring_soon_rules": audit["expiring_soon_rules"],
        "malformed_expiry_tags": audit["malformed_expiry_tags"],
        "health": {
            "misplaced_rule_count": len(audit["misplaced_rules"]),
            "mixed_app_file_count": len(audit["mixed_app_files"]),
            "redundant_rule_count": len(audit["redundant_rules"]),
            "empty_file_count": len(audit["empty_files"]),
            "parse_error_count": len(listing["errors"]),
            "expired_rule_count": len(audit["expired_rules"]),
            "expiring_soon_rule_count": len(audit["expiring_soon_rules"]),
            "malformed_expiry_count": len(audit["malformed_expiry_tags"]),
        },
    }


def format_startup_index_markdown(index_data: dict[str, Any]) -> str:
    """Render the one-time startup index cleanly in Markdown."""
    global_info = index_data["global"]
    if global_info.get("error"):
        global_desc = f"(parse error: {global_info['error']})"
    elif global_info["exists"]:
        global_desc = (
            f"({global_info['rule_count']} rule(s); subjects: "
            + (", ".join(f"`{s}`" for s in global_info["subjects"]) or "none")
            + ")"
        )
    else:
        global_desc = "(not created yet)"

    lines = [
        "# Expectations Startup Index",
        "",
        f"- Repository root: `{index_data['repo_root']}`",
        f"- Global file: `{global_info['path']}` {global_desc}",
        f"- Project EXPECTATIONS.md files: {index_data['file_count']} ({index_data['total_rules']} rule(s))",
        f"- Detected app/package boundaries: {index_data['app_count']}",
        "",
        "## Existing Project Expectations",
        "",
    ]

    if not index_data["files"]:
        lines.append("No project `EXPECTATIONS.md` files found.")
    else:
        for entry in index_data["files"]:
            cats = ", ".join(entry["categories"]) if entry["categories"] else "none"
            subjs = ", ".join(f"`{s}`" for s in entry["subjects"]) if entry["subjects"] else "none"
            lines.append(
                f"- `{entry['file']}` (scope: `{entry['scope']}`, {entry['rule_count']} rule(s), "
                f"categories: {cats}; subjects: {subjs})"
            )

    if index_data.get("errors"):
        lines.extend(["", "## Parse Errors", ""])
        for err in index_data["errors"]:
            lines.append(f"- `{err['file']}`: {err['error']}")

    expired_rules = index_data.get("expired_rules", [])
    expiring_soon_rules = index_data.get("expiring_soon_rules", [])
    malformed_expiry_tags = index_data.get("malformed_expiry_tags", [])
    if expired_rules or expiring_soon_rules or malformed_expiry_tags:
        lines.extend(["", "## Expiring & Expired Expectations", ""])
        for item in expired_rules:
            overdue = item["days_overdue"]
            day_word = "day" if overdue == 1 else "days"
            lines.append(
                f"- EXPIRED: `{item['subject']}` in `{item['file']}` "
                f"(expired {item['expires']}, {overdue} {day_word} overdue) — still active until reviewed"
            )
        for item in expiring_soon_rules:
            remaining = item["days_remaining"]
            if remaining == 0:
                rem_text = "expires today, 0 days remaining"
            else:
                day_word = "day" if remaining == 1 else "days"
                rem_text = f"{remaining} {day_word} remaining"
            lines.append(
                f"- EXPIRING SOON: `{item['subject']}` in `{item['file']}` "
                f"(expires {item['expires']}, {rem_text})"
            )
        for item in malformed_expiry_tags:
            lines.append(
                f"- MALFORMED EXPIRY TAG: `{item['subject']}` in `{item['file']}` ({item['warning']})"
            )

    if index_data["app_boundaries"]:
        lines.extend(["", "## Detected App / Package Boundaries", ""])
        for boundary in index_data["app_boundaries"]:
            status = "has EXPECTATIONS.md" if boundary["has_expectations"] else "inherits parent rules"
            lines.append(
                f"- `{boundary['scope']}` ({status}; detected via {', '.join(boundary['reasons'])})"
            )

    health = index_data["health"]
    issues = (
        health["misplaced_rule_count"]
        + health["mixed_app_file_count"]
        + health["redundant_rule_count"]
        + health["empty_file_count"]
        + health.get("parse_error_count", 0)
        + health.get("expired_rule_count", 0)
        + health.get("expiring_soon_rule_count", 0)
        + health.get("malformed_expiry_count", 0)
    )
    if issues > 0:
        lines.extend(
            [
                "",
                "## Scoping Health Alerts",
                "",
                f"- Misplaced rules detected: {health['misplaced_rule_count']}",
                f"- Mixed-app files detected: {health['mixed_app_file_count']}",
                f"- Redundant child rules detected: {health['redundant_rule_count']}",
                f"- Empty EXPECTATIONS.md files: {health['empty_file_count']}",
                f"- Malformed EXPECTATIONS.md files: {health.get('parse_error_count', 0)}",
                f"- Expired expectations (review required): {health.get('expired_rule_count', 0)}",
                f"- Expiring-soon expectations: {health.get('expiring_soon_rule_count', 0)}",
                f"- Malformed expiry tags: {health.get('malformed_expiry_count', 0)}",
                "- Run `audit` for details and `relocate` to split/move misplaced rules.",
            ]
        )

    return "\n".join(lines) + "\n"


def audit_expectations(
    target: Path,
    root: Path | None = None,
    global_file: Path | None = None,
    boundaries: list[dict[str, Any]] | None = None,
    today: str | date | None = None,
    expiring_within_days: int = DEFAULT_EXPIRING_WITHIN_DAYS,
) -> dict[str, Any]:
    """Audit all EXPECTATIONS.md files for misplaced app rules, mixed-app files, duplicates, empty files, and expiry.

    Collects per-file parse errors instead of aborting on the first malformed file.
    """
    if expiring_within_days < 0:
        raise ValueError("--expiring-within-days must be a non-negative integer")
    resolved_today = resolve_today(today)
    resolved_target = target.expanduser().resolve()
    if not resolved_target.exists():
        raise ValueError(f"Target path does not exist: {resolved_target}")
    target_dir = resolved_target if resolved_target.is_dir() else resolved_target.parent
    repo_root = resolve_repository_root(target_dir, root)

    if boundaries is None:
        boundaries = discover_app_boundaries(repo_root)
    boundaries_by_scope = {b["scope"]: b for b in boundaries}
    extra_generic_names = load_repo_generic_app_names(repo_root)
    files = iter_expectations_files(repo_root)

    parsed_by_scope: dict[str, dict[str, tuple[str, str]]] = {}
    file_by_scope: dict[str, Path] = {}
    errors: list[dict[str, str]] = []
    for exp_file in files:
        rel_path = exp_file.relative_to(repo_root).as_posix()
        rel_scope = exp_file.parent.relative_to(repo_root).as_posix() or "."
        try:
            parsed_by_scope[rel_scope] = parse_expectations(_read_text_utf8(exp_file))
        except (OSError, ValueError) as error:
            errors.append(
                {
                    "scope": rel_scope,
                    "file": rel_path,
                    "path": str(exp_file),
                    "error": str(error),
                }
            )
            continue
        file_by_scope[rel_scope] = exp_file

    misplaced_rules: list[dict[str, Any]] = []
    mixed_app_files: list[dict[str, Any]] = []
    redundant_rules: list[dict[str, Any]] = []
    empty_files: list[str] = []
    expired_rules: list[dict[str, Any]] = []
    expiring_soon_rules: list[dict[str, Any]] = []
    malformed_expiry_tags: list[dict[str, Any]] = []

    def _collect_expiry_finding(
        scope: str,
        rel_file: str,
        subject: str,
        category: str,
        value: str,
    ) -> str:
        info = evaluate_expiry(
            value,
            today=resolved_today,
            expiring_within_days=expiring_within_days,
        )
        if info["expiry_warning"] is not None:
            malformed_expiry_tags.append(
                {
                    "scope": scope,
                    "file": rel_file,
                    "subject": subject,
                    "category": category,
                    "expectation": value,
                    "warning": info["expiry_warning"],
                }
            )
        elif info["expiry_status"] == "expired":
            expired_rules.append(
                {
                    "scope": scope,
                    "file": rel_file,
                    "subject": subject,
                    "category": category,
                    "expectation": value,
                    "expires": info["expires"],
                    "expiry_status": "expired",
                    "days_overdue": info["days_overdue"],
                }
            )
        elif info["expiry_status"] == "expiring_soon":
            expiring_soon_rules.append(
                {
                    "scope": scope,
                    "file": rel_file,
                    "subject": subject,
                    "category": category,
                    "expectation": value,
                    "expires": info["expires"],
                    "expiry_status": "expiring_soon",
                    "days_remaining": info["days_remaining"],
                }
            )
        return info["text"]

    for scope, parsed in sorted(parsed_by_scope.items()):
        exp_file = file_by_scope[scope]
        rel_file = exp_file.relative_to(repo_root).as_posix()
        if not parsed:
            empty_files.append(rel_file)
            continue

        owning_boundary = (
            _nearest_boundary_for_dir(exp_file.parent, repo_root, boundaries_by_scope)
            if scope != "."
            else None
        )
        is_root_or_container = scope == "." or scope in APP_CONTAINER_DIRS
        targets_in_this_file: dict[str, list[str]] = {}

        for subject, (category, value) in sorted(parsed.items()):
            clean_text = _collect_expiry_finding(scope, rel_file, subject, category, value)
            combined = f"{subject} {category} {clean_text}"
            matched = match_app_boundaries_in_text(
                combined,
                repo_root,
                boundaries,
                extra_generic_names=extra_generic_names,
            )

            if is_root_or_container and matched:
                if len(matched) == 1:
                    dest = matched[0]["scope"]
                    confidence = matched[0].get("confidence", "low")
                    targets_in_this_file.setdefault(dest, []).append(subject)
                    misplaced_rules.append(
                        {
                            "source_scope": scope,
                            "source_file": rel_file,
                            "subject": subject,
                            "category": category,
                            "expectation": value,
                            "recommended_scope": dest,
                            "recommended_file": f"{dest}/{EXPECTATIONS_FILENAME}",
                            "confidence": confidence,
                            "reason": (
                                f"App-specific rule for '{matched[0]['name']}' "
                                f"({matched[0]['match_kind']} match '{matched[0]['matched_token']}', "
                                f"confidence: {confidence}) "
                                f"found in '{rel_file}'."
                            ),
                        }
                    )
                else:
                    dests = [b["scope"] for b in matched]
                    confidence = "high" if any(b.get("confidence") == "high" for b in matched) else "low"
                    for d in dests:
                        targets_in_this_file.setdefault(d, []).append(subject)
                    misplaced_rules.append(
                        {
                            "source_scope": scope,
                            "source_file": rel_file,
                            "subject": subject,
                            "category": category,
                            "expectation": value,
                            "recommended_scope": None,
                            "candidate_scopes": dests,
                            "confidence": confidence,
                            "reason": (
                                f"Rule in '{rel_file}' mentions multiple apps "
                                f"({', '.join(dests)}); split per app."
                            ),
                        }
                    )
            elif owning_boundary is not None and matched:
                # Inside an app's own file, name-only mentions of another app are treated
                # as cross-app dependencies, not misplacement. Only high-confidence path
                # matches exclusively targeting another app are flagged.
                other_path_matches = [
                    b
                    for b in matched
                    if b["scope"] != owning_boundary["scope"] and b.get("match_kind") == "path"
                ]
                own_matched = any(b["scope"] == owning_boundary["scope"] for b in matched)
                if other_path_matches and not own_matched and len(other_path_matches) == 1:
                    dest = other_path_matches[0]["scope"]
                    targets_in_this_file.setdefault(dest, []).append(subject)
                    misplaced_rules.append(
                        {
                            "source_scope": scope,
                            "source_file": rel_file,
                            "subject": subject,
                            "category": category,
                            "expectation": value,
                            "recommended_scope": dest,
                            "recommended_file": f"{dest}/{EXPECTATIONS_FILENAME}",
                            "confidence": "high",
                            "reason": (
                                f"Rule referencing path '{other_path_matches[0]['matched_token']}' "
                                f"in '{other_path_matches[0]['name']}' found inside "
                                f"sibling/unrelated app '{owning_boundary['scope']}'."
                            ),
                        }
                    )

            # Check for redundant exact duplicate of an ancestor rule
            if scope != ".":
                parent = exp_file.parent.parent
                while True:
                    parent_scope = parent.relative_to(repo_root).as_posix() or "."
                    parent_rules = parsed_by_scope.get(parent_scope)
                    if parent_rules and subject in parent_rules:
                        parent_val = parent_rules[subject][1]
                        if parent_val.strip().casefold() == value.strip().casefold():
                            parent_file = (
                                EXPECTATIONS_FILENAME
                                if parent_scope == "."
                                else f"{parent_scope}/{EXPECTATIONS_FILENAME}"
                            )
                            redundant_rules.append(
                                {
                                    "scope": scope,
                                    "file": rel_file,
                                    "subject": subject,
                                    "inherited_from": parent_file,
                                }
                            )
                        break
                    if parent == repo_root or parent.parent == parent:
                        break
                    parent = parent.parent

        if len(targets_in_this_file) >= 2:
            mixed_app_files.append(
                {
                    "scope": scope,
                    "file": rel_file,
                    "apps": {k: sorted(v) for k, v in sorted(targets_in_this_file.items())},
                    "reason": (
                        f"'{rel_file}' mixes rules for {len(targets_in_this_file)} distinct apps "
                        f"({', '.join(sorted(targets_in_this_file))}); break apart and relocate."
                    ),
                }
            )

    # Also check global file if it exists for any repo-specific path references
    global_path = get_global_expectations_path(global_file)
    if global_path.is_file():
        try:
            g_parsed = parse_expectations(_read_text_utf8(global_path))
        except (OSError, ValueError) as error:
            errors.append(
                {
                    "scope": "global",
                    "file": f"global ({global_path})",
                    "path": str(global_path),
                    "error": str(error),
                }
            )
            g_parsed = {}
        for subject, (category, value) in sorted(g_parsed.items()):
            clean_text = _collect_expiry_finding("global", str(global_path), subject, category, value)
            for match in PATH_MENTION_RE.finditer(f"{subject} {category} {clean_text}"):
                raw_rel = match.group(1).rstrip("/")
                candidate = (repo_root / raw_rel).resolve()
                try:
                    candidate.relative_to(repo_root)
                except ValueError:
                    continue
                if candidate.exists():
                    cand_dir = candidate if candidate.is_dir() else candidate.parent
                    nearest = _nearest_boundary_for_dir(cand_dir, repo_root, boundaries_by_scope)
                    dest = nearest["scope"] if nearest is not None else (
                        cand_dir.relative_to(repo_root).as_posix() or "."
                    )
                    misplaced_rules.append(
                        {
                            "source_scope": "global",
                            "source_file": str(global_path),
                            "subject": subject,
                            "category": category,
                            "expectation": value,
                            "recommended_scope": dest,
                            "recommended_file": (
                                EXPECTATIONS_FILENAME
                                if dest == "."
                                else f"{dest}/{EXPECTATIONS_FILENAME}"
                            ),
                            "confidence": "high",
                            "reason": (
                                f"Global rule references repo path '{raw_rel}'; "
                                f"consider relocating to '{dest}'."
                            ),
                        }
                    )
                    break

    return {
        "repo_root": str(repo_root),
        "as_of": resolved_today.isoformat(),
        "expiring_within_days": expiring_within_days,
        "files_scanned": len(files),
        "app_count": len(boundaries),
        "misplaced_rules": misplaced_rules,
        "mixed_app_files": mixed_app_files,
        "redundant_rules": redundant_rules,
        "empty_files": empty_files,
        "expired_rules": expired_rules,
        "expiring_soon_rules": expiring_soon_rules,
        "malformed_expiry_tags": malformed_expiry_tags,
        "errors": errors,
        "clean": not (
            misplaced_rules
            or mixed_app_files
            or redundant_rules
            or empty_files
            or expired_rules
            or expiring_soon_rules
            or malformed_expiry_tags
            or errors
        ),
    }


def format_audit_markdown(report: dict[str, Any]) -> str:
    lines = [
        "# Expectations Scoping Audit",
        "",
        f"- Repository root: `{report['repo_root']}`",
        f"- Files scanned: {report['files_scanned']}",
        f"- Detected apps: {report['app_count']}",
        f"- Status: {'CLEAN' if report['clean'] else 'ACTION NEEDED'}",
    ]
    if report["clean"]:
        lines.extend(["", "No misplaced, mixed-app, redundant, empty, or expiring/expired expectations detected."])
        return "\n".join(lines) + "\n"

    if report.get("errors"):
        lines.extend(["", "## Parse Errors", ""])
        for err in report["errors"]:
            lines.append(f"- `{err['file']}`: {err['error']}")

    if report.get("expired_rules"):
        lines.extend(["", "## Expired Expectations (Review Required — Not Auto-Removed)", ""])
        for item in report["expired_rules"]:
            overdue = item["days_overdue"]
            day_word = "day" if overdue == 1 else "days"
            lines.append(
                f"- `{item['subject']}` in `{item['file']}` expired {item['expires']} "
                f"({overdue} {day_word} overdue) — still active until reviewed"
            )

    if report.get("expiring_soon_rules"):
        lines.extend(["", "## Expiring Soon Expectations", ""])
        for item in report["expiring_soon_rules"]:
            remaining = item["days_remaining"]
            if remaining == 0:
                rem_text = "expires today, 0 days remaining"
            else:
                day_word = "day" if remaining == 1 else "days"
                rem_text = f"{remaining} {day_word} remaining"
            lines.append(
                f"- `{item['subject']}` in `{item['file']}` expires {item['expires']} ({rem_text})"
            )

    if report.get("malformed_expiry_tags"):
        lines.extend(["", "## Malformed Expiry Tags", ""])
        for item in report["malformed_expiry_tags"]:
            lines.append(f"- `{item['subject']}` in `{item['file']}`: {item['warning']}")

    if report["mixed_app_files"]:
        lines.extend(["", "## Mixed-App Files (Split Recommended)", ""])
        for item in report["mixed_app_files"]:
            apps_summary = ", ".join(
                f"`{app}` ({', '.join(f'`{s}`' for s in subjs)})"
                for app, subjs in item["apps"].items()
            )
            lines.append(f"- `{item['file']}`: {item['reason']} Targets: {apps_summary}")

    if report["misplaced_rules"]:
        lines.extend(["", "## Misplaced Rules", ""])
        for item in report["misplaced_rules"]:
            dest = (
                f"`{item['recommended_file']}`"
                if item.get("recommended_file")
                else ", ".join(f"`{s}`" for s in item.get("candidate_scopes", []))
            )
            lines.append(
                f"- `{item['subject']}` in `{item['source_file']}` -> {dest} ({item['reason']})"
            )

    if report["redundant_rules"]:
        lines.extend(["", "## Redundant Rules", ""])
        for item in report["redundant_rules"]:
            lines.append(
                f"- `{item['subject']}` in `{item['file']}` duplicates `{item['inherited_from']}`"
            )

    if report["empty_files"]:
        lines.extend(["", "## Empty Files", ""])
        for rel_file in report["empty_files"]:
            lines.append(f"- `{rel_file}` (0 rules)")

    return "\n".join(lines) + "\n"


def _resolve_scope_file(
    scope_ref: Path | str,
    repo_root: Path | None,
    global_file: Path | None,
) -> tuple[Path, str]:
    """Resolve either 'global' or a directory path inside repo_root to (EXPECTATIONS.md path, label)."""
    if isinstance(scope_ref, str) and scope_ref.strip().lower() == "global":
        gpath = get_global_expectations_path(global_file)
        return gpath, "global"
    path = Path(scope_ref).expanduser().resolve()
    if not path.is_dir():
        raise ValueError(f"Scope directory does not exist: {path}")
    if repo_root is not None:
        try:
            rel = path.relative_to(repo_root).as_posix() or "."
        except ValueError as error:
            raise ValueError(f"Scope directory {path} is outside repository root {repo_root}") from error
    else:
        rel = str(path)
    return path / EXPECTATIONS_FILENAME, rel


def relocate_expectations(
    source: Path | str,
    moves: dict[str, Path | str],
    category: str | None = None,
    root: Path | None = None,
    global_file: Path | None = None,
    prune_empty_source: bool = True,
    overwrite: bool = False,
) -> dict[str, Any]:
    """Atomically relocate one or more subjects from source EXPECTATIONS.md to target directory/directories.

    Validates source and ALL target files before performing any write. Refuses to overwrite
    a destination subject that already exists with a different value unless overwrite=True.
    Writes targets first so no rule is ever lost on failure, then updates or cleanly removes
    an empty source file.
    """
    if not moves:
        raise ValueError("At least one subject move must be specified")

    # Determine repo_root from any non-global path
    anchor_paths: list[Path] = []
    if not (isinstance(source, str) and source.strip().lower() == "global"):
        anchor_paths.append(Path(source).expanduser().resolve())
    for dest in moves.values():
        if not (isinstance(dest, str) and dest.strip().lower() == "global"):
            anchor_paths.append(Path(dest).expanduser().resolve())

    repo_root: Path | None = None
    if anchor_paths:
        repo_root = resolve_repository_root(anchor_paths[0], root)

    source_file, source_label = _resolve_scope_file(source, repo_root, global_file)
    if not source_file.exists():
        raise ValueError(f"Source expectations file does not exist: {source_file}")

    source_rules = parse_expectations(_read_text_utf8(source_file))

    # Group moves by resolved target file and validate everything upfront
    target_files: dict[Path, tuple[str, dict[str, tuple[str, str]]]] = {}
    moved_records: list[dict[str, str]] = []
    collisions: list[dict[str, Any]] = []
    blocking_collisions: list[dict[str, Any]] = []

    for subject, dest_ref in moves.items():
        if not SUBJECT_PATTERN.fullmatch(subject):
            raise ValueError(f"Invalid expectation subject: {subject}")
        if subject not in source_rules:
            raise ValueError(f"Subject '{subject}' not found in {source_file}")

        dest_file, dest_label = _resolve_scope_file(dest_ref, repo_root, global_file)
        if dest_file.resolve() == source_file.resolve():
            raise ValueError(f"Source and target are the same file for subject '{subject}': {source_file}")

        if dest_file not in target_files:
            dest_content = _read_text_utf8(dest_file) if dest_file.exists() else FILE_HEADER
            dest_rules = parse_expectations(dest_content)
            target_files[dest_file] = (dest_label, dest_rules)

        orig_cat, orig_val = source_rules[subject]
        new_cat = validate_category(category) if category is not None else orig_cat
        dest_rules = target_files[dest_file][1]

        if subject in dest_rules:
            existing_val = dest_rules[subject][1]
            same_value = existing_val.strip() == orig_val.strip()
            collision = {
                "subject": subject,
                "destination_scope": dest_label,
                "destination_file": str(dest_file),
                "existing_expectation": existing_val,
                "incoming_expectation": orig_val,
                "same_value": same_value,
                "overwritten": bool(overwrite or same_value),
            }
            collisions.append(collision)
            if not same_value and not overwrite:
                blocking_collisions.append(collision)

        dest_rules[subject] = (new_cat, orig_val)
        moved_records.append(
            {
                "subject": subject,
                "category": new_cat,
                "expectation": orig_val,
                "from": source_label,
                "to": dest_label,
                "to_file": str(dest_file),
            }
        )

    if blocking_collisions:
        details = "; ".join(
            f"'{c['subject']}' in '{c['destination_scope']}' "
            f"(existing: {c['existing_expectation']!r}, incoming: {c['incoming_expectation']!r})"
            for c in blocking_collisions
        )
        raise ValueError(
            "Refusing to overwrite existing destination subject(s) with different values: "
            f"{details}. Pass --overwrite to replace."
        )

    # Compute inheritance impact when moving rules down from root or a container directory
    inheritance_impact: list[dict[str, Any]] = []
    if repo_root is not None and (source_label == "." or source_label in APP_CONTAINER_DIRS):
        boundaries = discover_app_boundaries(repo_root)
        prefix = "" if source_label == "." else f"{source_label}/"
        for record in moved_records:
            dest_scope = record["to"]
            if dest_scope in (".", "global") or dest_scope in APP_CONTAINER_DIRS:
                continue
            affected = [
                b["scope"]
                for b in boundaries
                if (not prefix or b["scope"].startswith(prefix))
                and b["scope"] != dest_scope
            ]
            if affected:
                inheritance_impact.append(
                    {
                        "subject": record["subject"],
                        "from": source_label,
                        "to": dest_scope,
                        "scopes_losing_inheritance": affected,
                    }
                )

    # Phase 1: Write all target files atomically first (never lose a rule if a target write fails)
    updated_targets: list[dict[str, Any]] = []
    for dest_file, (dest_label, dest_rules) in target_files.items():
        atomic_write_text(dest_file, render_expectations(dest_rules))
        updated_targets.append(
            {
                "scope": dest_label,
                "path": str(dest_file),
                "rule_count": len(dest_rules),
            }
        )

    # Phase 2: Update source file atomically, or remove it cleanly if empty and prune_empty_source
    for subject in moves:
        del source_rules[subject]

    source_removed = False
    remaining = len(source_rules)
    if remaining == 0 and prune_empty_source:
        source_file.unlink()
        source_removed = True
    else:
        atomic_write_text(source_file, render_expectations(source_rules))

    return {
        "source_scope": source_label,
        "source_path": str(source_file),
        "source_remaining_rules": remaining,
        "source_removed": source_removed,
        "moved": moved_records,
        "targets": updated_targets,
        "collisions": collisions,
        "inheritance_impact": inheritance_impact,
    }


def format_relocate_markdown(result: dict[str, Any]) -> str:
    lines = [
        "# Relocated Expectations",
        "",
        f"- Source: `{result['source_path']}` (scope: `{result['source_scope']}`)",
    ]
    if result["source_removed"]:
        lines.append("- Source status: removed cleanly (0 rules remaining)")
    else:
        lines.append(f"- Source remaining rules: {result['source_remaining_rules']}")
    lines.extend(["", "## Moved Rules", ""])
    for item in result["moved"]:
        lines.append(
            f"- `{item['subject']}` (`## {item['category']}`) -> `{item['to']}` (`{item['to_file']}`)"
        )
    if result.get("collisions"):
        lines.extend(["", "## Collisions Handled", ""])
        for col in result["collisions"]:
            action = "kept identical value" if col["same_value"] else "overwritten"
            lines.append(
                f"- `{col['subject']}` in `{col['destination_scope']}` ({action}; "
                f"previous: `{col['existing_expectation']}`)"
            )
    if result.get("inheritance_impact"):
        lines.extend(["", "## Inheritance Impact", ""])
        for imp in result["inheritance_impact"]:
            scopes = ", ".join(f"`{s}`" for s in imp["scopes_losing_inheritance"])
            lines.append(
                f"- `{imp['subject']}` moved from `{imp['from']}` to `{imp['to']}`; "
                f"scopes no longer inheriting it: {scopes}"
            )
    return "\n".join(lines) + "\n"


def build_default_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Initialize or update a scoped EXPECTATIONS.md file. "
            "Subcommands: index, locate, audit, relocate, resolve, validate, remove, list."
        )
    )
    parser.add_argument("target", nargs="?", default=".")
    parser.add_argument("--subject")
    parser.add_argument("--expectation")
    parser.add_argument("--category")
    parser.add_argument(
        "--expires",
        help="Optional concrete expiry date in YYYY-MM-DD format (cannot be combined with --expires-in).",
    )
    parser.add_argument(
        "--expires-in",
        help="Optional relative expiry duration like 3d, 7d, 1w, 2w, 1m; stored as a concrete YYYY-MM-DD date.",
    )
    parser.add_argument(
        "--today",
        help="Optional deterministic reference date (YYYY-MM-DD) for relative --expires-in calculations.",
    )
    parser.add_argument(
        "--global",
        dest="is_global",
        action="store_true",
        help="Target the user's single global EXPECTATIONS.md (~/.expectations/EXPECTATIONS.md).",
    )
    parser.add_argument(
        "--global-file",
        help="Override the global EXPECTATIONS.md file path.",
    )
    parser.add_argument(
        "--auto-scope",
        action="store_true",
        help="Automatically route to the nearest owning app directory instead of dumping at root.",
    )
    parser.add_argument(
        "--strict-scope",
        action="store_true",
        help="Fail closed if an app-specific expectation is targeted at the repository root.",
    )
    parser.add_argument(
        "--scope-confirmed",
        action="store_true",
        help="Confirm the target scope and bypass --strict-scope refusals for intentionally repo-wide rules.",
    )
    parser.add_argument(
        "--allow-root",
        action="store_true",
        help="Allow writing to repository root under --strict-scope (alias for --scope-confirmed).",
    )
    parser.add_argument(
        "--root",
        help="Explicit workspace root boundary (optional; defaults to enclosing .git root).",
    )
    parser.add_argument("--print-global-instruction", action="store_true")
    parser.add_argument(
        "--harness",
        choices=("claude", "codex", "cursor", "generic"),
        default=None,
        help="Target harness placement hint for --print-global-instruction.",
    )
    return parser


def build_subcommand_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Manage and inspect scoped EXPECTATIONS.md files."
    )
    subparsers = parser.add_subparsers(dest="subcommand", required=True)

    index_parser = subparsers.add_parser(
        "index",
        help="Build a one-time startup index of global + all project EXPECTATIONS.md files and app boundaries.",
    )
    index_parser.add_argument("repo_root", nargs="?", default=".")
    index_parser.add_argument(
        "--format",
        choices=("markdown", "json"),
        default="markdown",
        help="Output format (default: markdown).",
    )
    index_parser.add_argument("--root", help="Explicit workspace root boundary.")
    index_parser.add_argument("--global-file", help="Override the global EXPECTATIONS.md path.")
    index_parser.add_argument(
        "--today",
        help="Optional deterministic reference date (YYYY-MM-DD) for expiry evaluation.",
    )
    index_parser.add_argument(
        "--expiring-within-days",
        type=int,
        default=DEFAULT_EXPIRING_WITHIN_DAYS,
        help=f"Flag expectations expiring within N days as expiring_soon (default: {DEFAULT_EXPIRING_WITHIN_DAYS}).",
    )

    locate_parser = subparsers.add_parser(
        "locate",
        help="Find the tightest owning app/project directory for a target path or rule text.",
    )
    locate_parser.add_argument("path", nargs="?", default=".")
    locate_parser.add_argument("--text", help="Rule text or user request to match against app boundaries.")
    locate_parser.add_argument("--subject", help="Candidate kebab-case subject to match against app boundaries.")
    locate_parser.add_argument(
        "--format",
        choices=("markdown", "json"),
        default="markdown",
        help="Output format (default: markdown).",
    )
    locate_parser.add_argument("--root", help="Explicit workspace root boundary.")
    locate_parser.add_argument("--global-file", help="Override the global EXPECTATIONS.md path.")

    audit_parser = subparsers.add_parser(
        "audit",
        help="Audit EXPECTATIONS.md files for misplaced app rules, mixed-app files, duplicates, and empty files.",
    )
    audit_parser.add_argument("repo_root", nargs="?", default=".")
    audit_parser.add_argument(
        "--format",
        choices=("markdown", "json"),
        default="markdown",
        help="Output format (default: markdown).",
    )
    audit_parser.add_argument("--root", help="Explicit workspace root boundary.")
    audit_parser.add_argument("--global-file", help="Override the global EXPECTATIONS.md path.")
    audit_parser.add_argument(
        "--today",
        help="Optional deterministic reference date (YYYY-MM-DD) for expiry evaluation.",
    )
    audit_parser.add_argument(
        "--expiring-within-days",
        type=int,
        default=DEFAULT_EXPIRING_WITHIN_DAYS,
        help=f"Flag expectations expiring within N days as expiring_soon (default: {DEFAULT_EXPIRING_WITHIN_DAYS}).",
    )

    relocate_parser = subparsers.add_parser(
        "relocate",
        help="Atomically move or split subjects from one EXPECTATIONS.md into target app directory/directories.",
    )
    relocate_parser.add_argument(
        "--from",
        dest="source",
        required=True,
        help="Source directory containing EXPECTATIONS.md (or 'global').",
    )
    relocate_parser.add_argument(
        "--to",
        dest="destination",
        help="Target directory (or 'global') when used with --subject.",
    )
    relocate_parser.add_argument(
        "--subject",
        action="append",
        default=[],
        help="Subject to move to --to (repeatable).",
    )
    relocate_parser.add_argument(
        "--map",
        dest="mappings",
        action="append",
        default=[],
        help="Split mapping of the form <subject>=<target-dir-or-global> (repeatable).",
    )
    relocate_parser.add_argument("--category", help="Optional replacement category for moved rules.")
    relocate_parser.add_argument(
        "--keep-empty-source",
        action="store_true",
        help="Keep the source EXPECTATIONS.md header even if 0 rules remain (default removes empty source).",
    )
    relocate_parser.add_argument(
        "--overwrite",
        action="store_true",
        help="Overwrite an existing subject in the destination file even if its value differs.",
    )
    relocate_parser.add_argument(
        "--format",
        choices=("markdown", "json"),
        default="markdown",
        help="Output format (default: markdown).",
    )
    relocate_parser.add_argument("--root", help="Explicit workspace root boundary.")
    relocate_parser.add_argument("--global-file", help="Override the global EXPECTATIONS.md path.")

    resolve_parser = subparsers.add_parser(
        "resolve",
        help="Resolve effective merged expectations from global base -> repo root -> target.",
    )
    resolve_parser.add_argument("path", nargs="?", default=".")
    resolve_parser.add_argument(
        "--format",
        choices=("markdown", "json"),
        default="markdown",
        help="Output format (default: markdown).",
    )
    resolve_parser.add_argument("--root", help="Explicit workspace root boundary.")
    resolve_parser.add_argument("--global-file", help="Override the global EXPECTATIONS.md path.")
    resolve_parser.add_argument(
        "--no-global",
        action="store_true",
        help="Exclude the global EXPECTATIONS.md base layer.",
    )
    resolve_parser.add_argument(
        "--today",
        help="Optional deterministic reference date (YYYY-MM-DD) for expiry evaluation.",
    )
    resolve_parser.add_argument(
        "--expiring-within-days",
        type=int,
        default=DEFAULT_EXPIRING_WITHIN_DAYS,
        help=f"Flag expectations expiring within N days as expiring_soon (default: {DEFAULT_EXPIRING_WITHIN_DAYS}).",
    )

    validate_parser = subparsers.add_parser(
        "validate",
        help="Validate all EXPECTATIONS.md files under a repository or subtree.",
    )
    validate_parser.add_argument("path", nargs="?", default=".")
    validate_parser.add_argument("--root", help="Explicit workspace root boundary.")
    validate_parser.add_argument("--global-file", help="Override the global EXPECTATIONS.md path.")
    validate_parser.add_argument(
        "--no-global",
        action="store_true",
        help="Exclude the global EXPECTATIONS.md file from validation.",
    )

    remove_parser = subparsers.add_parser(
        "remove",
        help="Surgically remove a subject from a folder's (or global) EXPECTATIONS.md.",
    )
    remove_parser.add_argument("target", nargs="?", default=None)
    remove_parser.add_argument("--subject", required=True)
    remove_parser.add_argument(
        "--global",
        dest="is_global",
        action="store_true",
        help="Remove the subject from the global EXPECTATIONS.md.",
    )
    remove_parser.add_argument(
        "--prune-empty",
        action="store_true",
        help="Delete the EXPECTATIONS.md file if 0 rules remain after removal.",
    )
    remove_parser.add_argument("--root", help="Explicit workspace root boundary.")
    remove_parser.add_argument("--global-file", help="Override the global EXPECTATIONS.md path.")

    list_parser = subparsers.add_parser(
        "list",
        help="List all EXPECTATIONS.md files and rule counts across a repository.",
    )
    list_parser.add_argument("repo_root", nargs="?", default=".")
    list_parser.add_argument("--root", help="Explicit workspace root boundary.")
    list_parser.add_argument("--global-file", help="Override the global EXPECTATIONS.md path.")
    list_parser.add_argument("--json", action="store_true", help="Output list as JSON.")
    list_parser.add_argument(
        "--today",
        help="Optional deterministic reference date (YYYY-MM-DD) for expiry evaluation.",
    )
    list_parser.add_argument(
        "--expiring-within-days",
        type=int,
        default=DEFAULT_EXPIRING_WITHIN_DAYS,
        help=f"Flag expectations expiring within N days as expiring_soon (default: {DEFAULT_EXPIRING_WITHIN_DAYS}).",
    )

    return parser


def _format_list_expiry_badge(expired_count: int, expiring_soon_count: int) -> str:
    parts: list[str] = []
    if expired_count:
        parts.append(f"{expired_count} expired")
    if expiring_soon_count:
        parts.append(f"{expiring_soon_count} expiring soon")
    return f" [{', '.join(parts)}]" if parts else ""


def _format_list_expiry_details(rules: list[dict[str, Any]]) -> list[str]:
    lines: list[str] = []
    for rule in rules:
        status = rule.get("expiry_status")
        if status == "expired":
            overdue = rule.get("days_overdue", 0)
            day_word = "day" if overdue == 1 else "days"
            lines.append(
                f"  - [EXPIRED] `{rule['subject']}` "
                f"(expired {rule['expires']}, {overdue} {day_word} overdue)"
            )
        elif status == "expiring_soon":
            remaining = rule.get("days_remaining", 0)
            if remaining == 0:
                rem_text = "expires today, 0 days remaining"
            else:
                day_word = "day" if remaining == 1 else "days"
                rem_text = f"{remaining} {day_word} remaining"
            lines.append(
                f"  - [EXPIRING SOON] `{rule['subject']}` "
                f"(expires {rule['expires']}, {rem_text})"
            )
        if rule.get("expiry_warning"):
            lines.append(
                f"  - [WARNING] `{rule['subject']}`: {rule['expiry_warning']}"
            )
    return lines


def run_subcommand(argv: list[str]) -> int:
    args = build_subcommand_parser().parse_args(argv)
    root_path = Path(args.root) if getattr(args, "root", None) else None
    global_path = Path(args.global_file) if getattr(args, "global_file", None) else None

    try:
        if args.subcommand == "index":
            index_data = build_startup_index(
                Path(args.repo_root),
                root=root_path,
                global_file=global_path,
                today=args.today,
                expiring_within_days=args.expiring_within_days,
            )
            if args.format == "json":
                print(json.dumps(index_data, indent=2))
            else:
                print(format_startup_index_markdown(index_data), end="")
            return 0

        if args.subcommand == "locate":
            result = recommend_placement(
                Path(args.path),
                text=args.text,
                subject=args.subject,
                root=root_path,
                global_file=global_path,
            )
            if args.format == "json":
                print(json.dumps(result, indent=2))
            else:
                print(format_locate_markdown(result), end="")
            return 0

        if args.subcommand == "audit":
            report = audit_expectations(
                Path(args.repo_root),
                root=root_path,
                global_file=global_path,
                today=args.today,
                expiring_within_days=args.expiring_within_days,
            )
            if args.format == "json":
                print(json.dumps(report, indent=2))
            else:
                print(format_audit_markdown(report), end="")
            return 0

        if args.subcommand == "relocate":
            moves: dict[str, Path | str] = {}
            if args.subject:
                if not args.destination:
                    raise ValueError("--to is required when using --subject")
                for subj in args.subject:
                    moves[subj] = args.destination
            for mapping in args.mappings:
                if "=" not in mapping:
                    raise ValueError(f"Invalid --map value '{mapping}'; expected <subject>=<target-dir>")
                subj, dest = mapping.split("=", 1)
                subj = subj.strip()
                dest = dest.strip()
                if not subj or not dest:
                    raise ValueError(f"Invalid --map value '{mapping}'; expected <subject>=<target-dir>")
                if subj in moves:
                    raise ValueError(f"Duplicate subject in relocate plan: {subj}")
                moves[subj] = dest
            if not moves:
                raise ValueError("Provide --to with --subject or at least one --map <subject>=<target-dir>")
            result = relocate_expectations(
                source=args.source,
                moves=moves,
                category=args.category,
                root=root_path,
                global_file=global_path,
                prune_empty_source=not args.keep_empty_source,
                overwrite=args.overwrite,
            )
            if args.format == "json":
                print(json.dumps(result, indent=2))
            else:
                print(format_relocate_markdown(result), end="")
            return 0

        if args.subcommand == "resolve":
            result = resolve_expectations(
                Path(args.path),
                root=root_path,
                global_file=global_path,
                include_global=not args.no_global,
                today=args.today,
                expiring_within_days=args.expiring_within_days,
            )
            if args.format == "json":
                print(json.dumps(result, indent=2))
            else:
                print(format_resolved_markdown(result), end="")
            return 0

        if args.subcommand == "validate":
            files = validate_tree(
                Path(args.path),
                root=root_path,
                global_file=global_path,
                include_global=not args.no_global,
            )
            print(f"Validated {len(files)} EXPECTATIONS.md file(s): OK")
            return 0

        if args.subcommand == "remove":
            target_path = Path(args.target) if args.target else None
            exp_file, remaining = remove_subject(
                target_path,
                args.subject,
                root=root_path,
                is_global=args.is_global,
                global_file=global_path,
                prune_empty=args.prune_empty,
            )
            print(f"Expectations file: {exp_file}")
            print(f"Removed subject: {args.subject}")
            print(f"Remaining rules: {remaining}")
            return 0

        if args.subcommand == "list":
            summary = list_expectations(
                Path(args.repo_root),
                root=root_path,
                global_file=global_path,
                today=args.today,
                expiring_within_days=args.expiring_within_days,
            )
            if args.json:
                print(json.dumps(summary, indent=2))
                return 0
            if summary["global"]["exists"]:
                g_count = summary["global"]["rule_count"]
                g_noun = "rule" if g_count == 1 else "rules"
                g_badge = _format_list_expiry_badge(
                    summary["global"].get("expired_count", 0),
                    summary["global"].get("expiring_soon_count", 0),
                )
                print(f"global: {summary['global']['path']} ({g_count} {g_noun}){g_badge}")
                for detail in _format_list_expiry_details(summary["global"].get("rules", [])):
                    print(detail)
            if not summary["files"] and not summary.get("errors"):
                print(f"No EXPECTATIONS.md files found under {summary['target']}.")
                return 0
            for entry in summary["files"]:
                noun = "rule" if entry["rule_count"] == 1 else "rules"
                badge = _format_list_expiry_badge(
                    entry.get("expired_count", 0),
                    entry.get("expiring_soon_count", 0),
                )
                print(f"{entry['file']} ({entry['rule_count']} {noun}){badge}")
                for detail in _format_list_expiry_details(entry.get("rules", [])):
                    print(detail)
            for err in summary.get("errors", []):
                print(f"ERROR {err['file']}: {err['error']}")
            print(
                f"Total: {summary['file_count']} file(s), {summary['total_rules']} rule(s)"
            )
            return 0
    except (OSError, ValueError) as error:
        print(f"Error: {error}", file=sys.stderr)
        return 2
    return 2


def run(arguments: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if arguments is None else arguments)
    if argv and argv[0] in SUBCOMMANDS:
        return run_subcommand(argv)

    args = build_default_parser().parse_args(argv)
    if args.print_global_instruction:
        harness = args.harness or "generic"
        print(format_global_instruction(harness))
        return 0
    if args.harness is not None:
        print("Error: --harness requires --print-global-instruction", file=sys.stderr)
        return 2
    try:
        root_path = Path(args.root) if args.root else None
        global_path = Path(args.global_file) if args.global_file else None
        expectations_file = initialize(
            None if args.is_global else Path(args.target),
            args.subject,
            args.expectation,
            args.category,
            root=root_path,
            is_global=args.is_global,
            global_file=global_path,
            auto_scope=args.auto_scope,
            strict_scope=args.strict_scope,
            scope_confirmed=args.scope_confirmed,
            allow_root=args.allow_root,
            expires=args.expires,
            expires_in=args.expires_in,
            today=args.today,
        )
    except (OSError, ValueError) as error:
        print(f"Error: {error}", file=sys.stderr)
        return 2
    print(f"Expectations file: {expectations_file}")
    if args.is_global:
        print("Scope: global (all projects on this machine)")
    else:
        print(f"Scope: {expectations_file.parent} and all descendants")
    return 0


if __name__ == "__main__":
    raise SystemExit(run())
