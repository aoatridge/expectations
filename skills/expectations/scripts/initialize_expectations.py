#!/usr/bin/env python3
"""Create, surgically update, resolve, validate, remove, and list scoped expectations."""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import tempfile
from pathlib import Path
from typing import Any


EXPECTATIONS_FILENAME = "EXPECTATIONS.md"
SUBJECT_PATTERN = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
SUBCOMMANDS = frozenset({"resolve", "validate", "remove", "list"})
FILE_HEADER = """# Expectations

> These expectations are mandatory for this folder and its descendants. Keep
> rules concise, group related rules under a `##` category, and retain each
> rule's backticked subject so it can be updated cleanly later.

"""
GLOBAL_DISCOVERY_INSTRUCTION = """EXPECTATIONS.md files contain mandatory, scoped instructions.

Before planning, investigating, reviewing, delegating, or modifying files:

1. Find every EXPECTATIONS.md from the repository root through each target file's directory.
2. Resolve expectations from broadest to most specific.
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


def validate_category(category: str) -> str:
    """Return a non-empty category title safe for a Markdown heading."""
    category = category.strip()
    if not category or "\n" in category or "\r" in category or category.startswith("#"):
        raise ValueError("Category must be a non-empty single line without leading '#'")
    return category


def parse_expectations(content: str) -> dict[str, tuple[str, str]]:
    """Return active expectations and fail closed on malformed syntax or duplicates."""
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
            raise ValueError(f"Malformed expectation on line {line_number}")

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
) -> str:
    """Add, replace, or move one subject, then render a clean canonical file."""
    if not SUBJECT_PATTERN.fullmatch(subject):
        raise ValueError(f"Invalid expectation subject: {subject}")
    if not value.strip() or "\n" in value or "\r" in value:
        raise ValueError("Expectation must be a non-empty single line")
    expectations = parse_expectations(content)
    existing_category = expectations.get(subject, ("General", ""))[0]
    expectations[subject] = (
        validate_category(category) if category is not None else existing_category,
        value.strip(),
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


def iter_expectations_files(base_dir: Path) -> list[Path]:
    """Return sorted EXPECTATIONS.md files under base_dir, skipping .git directories."""
    found: list[Path] = []
    for dirpath, dirnames, filenames in os.walk(base_dir):
        dirnames[:] = sorted(d for d in dirnames if d != ".git")
        if EXPECTATIONS_FILENAME in filenames:
            found.append(Path(dirpath) / EXPECTATIONS_FILENAME)
    return sorted(found)


def initialize(
    target: Path,
    subject: str | None = None,
    expectation: str | None = None,
    category: str | None = None,
    root: Path | None = None,
) -> Path:
    """Validate first, then atomically create or surgically update EXPECTATIONS.md."""
    target = target.expanduser().resolve()
    if not target.is_dir():
        raise ValueError(f"Target directory does not exist: {target}")
    resolve_repository_root(target, root)
    if (subject is None) != (expectation is None):
        raise ValueError("--subject and --expectation must be provided together")
    if category is not None and subject is None:
        raise ValueError("--category requires --subject and --expectation")
    expectations_file = target / EXPECTATIONS_FILENAME
    content = expectations_file.read_text(encoding="utf-8") if expectations_file.exists() else FILE_HEADER
    parse_expectations(content)
    if subject is not None and expectation is not None:
        content = update_expectation(content, subject, expectation, category)
    atomic_write_text(expectations_file, content)
    return expectations_file


def resolve_expectations(
    target: Path,
    root: Path | None = None,
) -> dict[str, Any]:
    """Walk repo_root -> target and return merged expectations with provenance."""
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

    for directory in chain:
        exp_file = directory / EXPECTATIONS_FILENAME
        if not exp_file.exists():
            continue
        rel_source = exp_file.relative_to(repo_root).as_posix()
        sources.append(rel_source)
        try:
            parsed = parse_expectations(exp_file.read_text(encoding="utf-8"))
        except (OSError, ValueError) as error:
            raise ValueError(f"{rel_source}: {error}") from error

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
            active[subject] = {
                "category": category,
                "subject": subject,
                "expectation": value,
                "source": rel_source,
                "source_path": str(exp_file),
                "overrides": overrides,
            }

    ordered = sorted(
        active.values(),
        key=lambda item: (item["category"].casefold(), item["subject"]),
    )
    return {
        "repo_root": str(repo_root),
        "target": str(resolved_target),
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
            lines.append(f"- `{item['subject']}`: {item['expectation']} *({provenance})*")
    return "\n".join(lines) + "\n"


def validate_tree(
    target: Path,
    root: Path | None = None,
) -> list[Path]:
    """Validate all EXPECTATIONS.md files under target (or a single file). Fails closed."""
    resolved_target = target.expanduser().resolve()
    if not resolved_target.exists():
        raise ValueError(f"Target path does not exist: {resolved_target}")
    repo_root = resolve_repository_root(resolved_target, root)

    if resolved_target.is_file():
        files = [resolved_target]
    else:
        files = iter_expectations_files(resolved_target)

    errors: list[str] = []
    for exp_file in files:
        try:
            parse_expectations(exp_file.read_text(encoding="utf-8"))
        except (OSError, ValueError) as error:
            try:
                label = exp_file.relative_to(repo_root).as_posix()
            except ValueError:
                label = str(exp_file)
            errors.append(f"{label}: {error}")

    if errors:
        raise ValueError("Validation failed:\n" + "\n".join(f"  - {e}" for e in errors))
    return files


def remove_subject(
    target: Path,
    subject: str,
    root: Path | None = None,
) -> tuple[Path, int]:
    """Surgically remove a subject from target/EXPECTATIONS.md and prune empty categories."""
    resolved_target = target.expanduser().resolve()
    if not resolved_target.is_dir():
        raise ValueError(f"Target directory does not exist: {resolved_target}")
    resolve_repository_root(resolved_target, root)
    expectations_file = resolved_target / EXPECTATIONS_FILENAME
    if not expectations_file.exists():
        raise ValueError(f"Expectations file does not exist: {expectations_file}")
    content = expectations_file.read_text(encoding="utf-8")
    updated, remaining = remove_expectation_from_content(content, subject)
    atomic_write_text(expectations_file, updated)
    return expectations_file, remaining


def list_expectations(
    target: Path,
    root: Path | None = None,
) -> dict[str, Any]:
    """List all EXPECTATIONS.md files and rule counts under target."""
    resolved_target = target.expanduser().resolve()
    if not resolved_target.is_dir():
        raise ValueError(f"Target directory does not exist: {resolved_target}")
    repo_root = resolve_repository_root(resolved_target, root)
    files = iter_expectations_files(resolved_target)

    entries: list[dict[str, Any]] = []
    total_rules = 0
    for exp_file in files:
        rel_path = exp_file.relative_to(repo_root).as_posix()
        try:
            parsed = parse_expectations(exp_file.read_text(encoding="utf-8"))
        except (OSError, ValueError) as error:
            raise ValueError(f"{rel_path}: {error}") from error
        rule_count = len(parsed)
        total_rules += rule_count
        entries.append(
            {
                "file": rel_path,
                "path": str(exp_file),
                "rule_count": rule_count,
                "categories": sorted({cat for cat, _ in parsed.values()}, key=str.casefold),
            }
        )
    return {
        "repo_root": str(repo_root),
        "target": str(resolved_target),
        "file_count": len(entries),
        "total_rules": total_rules,
        "files": entries,
    }


def build_default_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Initialize or update a scoped EXPECTATIONS.md file. "
            "Subcommands: resolve, validate, remove, list."
        )
    )
    parser.add_argument("target", nargs="?", default=".")
    parser.add_argument("--subject")
    parser.add_argument("--expectation")
    parser.add_argument("--category")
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

    resolve_parser = subparsers.add_parser(
        "resolve",
        help="Resolve effective merged expectations from repo root to a file or directory.",
    )
    resolve_parser.add_argument("path", nargs="?", default=".")
    resolve_parser.add_argument(
        "--format",
        choices=("markdown", "json"),
        default="markdown",
        help="Output format (default: markdown).",
    )
    resolve_parser.add_argument("--root", help="Explicit workspace root boundary.")

    validate_parser = subparsers.add_parser(
        "validate",
        help="Validate all EXPECTATIONS.md files under a repository or subtree.",
    )
    validate_parser.add_argument("path", nargs="?", default=".")
    validate_parser.add_argument("--root", help="Explicit workspace root boundary.")

    remove_parser = subparsers.add_parser(
        "remove",
        help="Surgically remove a subject from a folder's EXPECTATIONS.md.",
    )
    remove_parser.add_argument("target")
    remove_parser.add_argument("--subject", required=True)
    remove_parser.add_argument("--root", help="Explicit workspace root boundary.")

    list_parser = subparsers.add_parser(
        "list",
        help="List all EXPECTATIONS.md files and rule counts across a repository.",
    )
    list_parser.add_argument("repo_root", nargs="?", default=".")
    list_parser.add_argument("--root", help="Explicit workspace root boundary.")
    list_parser.add_argument("--json", action="store_true", help="Output list as JSON.")

    return parser


def run_subcommand(argv: list[str]) -> int:
    args = build_subcommand_parser().parse_args(argv)
    root_path = Path(args.root) if args.root else None

    try:
        if args.subcommand == "resolve":
            result = resolve_expectations(Path(args.path), root=root_path)
            if args.format == "json":
                print(json.dumps(result, indent=2))
            else:
                print(format_resolved_markdown(result), end="")
            return 0

        if args.subcommand == "validate":
            files = validate_tree(Path(args.path), root=root_path)
            print(f"Validated {len(files)} EXPECTATIONS.md file(s): OK")
            return 0

        if args.subcommand == "remove":
            exp_file, remaining = remove_subject(
                Path(args.target),
                args.subject,
                root=root_path,
            )
            print(f"Expectations file: {exp_file}")
            print(f"Removed subject: {args.subject}")
            print(f"Remaining rules: {remaining}")
            return 0

        if args.subcommand == "list":
            summary = list_expectations(Path(args.repo_root), root=root_path)
            if args.json:
                print(json.dumps(summary, indent=2))
                return 0
            if not summary["files"]:
                print(f"No EXPECTATIONS.md files found under {summary['target']}.")
                return 0
            for entry in summary["files"]:
                noun = "rule" if entry["rule_count"] == 1 else "rules"
                print(f"{entry['file']} ({entry['rule_count']} {noun})")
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
        expectations_file = initialize(
            Path(args.target),
            args.subject,
            args.expectation,
            args.category,
            root=root_path,
        )
    except (OSError, ValueError) as error:
        print(f"Error: {error}", file=sys.stderr)
        return 2
    print(f"Expectations file: {expectations_file}")
    print(f"Scope: {expectations_file.parent} and all descendants")
    return 0


if __name__ == "__main__":
    raise SystemExit(run())
