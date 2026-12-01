---
name: initialize-expectations
description: Use when the user says to add something to expectations, record an expectation, initialize folder expectations, change or remove a scoped expectation, resolve or list expectations, validate expectation syntax or precedence, or request the expectations system prompt.
---

# Initialize Expectations

Create and maintain mandatory, folder-scoped `EXPECTATIONS.md` files. Expectations accumulate from repository root to the target directory; the closest value for the same subject wins. Keep large files readable by grouping rules under Markdown `##` categories.

## Capture an Expectation

When the user says to add, change, or override an expectation:

1. Use the current working directory unless the user names another scope.
2. Run `resolve` on the target directory first to inspect inherited subjects and categories.
3. Reuse the exact parent `kebab-case` subject when overriding an inherited rule, and avoid duplicating rules already inherited unchanged.
4. Choose a concise Markdown category that groups related rules, such as `CSS`, `TypeScript`, `Django`, or `Testing`.
5. Convert the request into a concise `kebab-case` subject and a mandatory, single-line expectation.
6. Reuse an existing subject when changing the same behavior; move it to a new category when clearer.
7. Keep the intended rule without adding rationale, history, examples, warnings, metadata, or implementation advice.
8. Ask only when the target directory, category, or intended rule is genuinely ambiguous.
9. Show the exact bullet added, replaced, moved, or removed.

## Scope Placement Guidance

Choose the narrowest directory that accurately covers the rule's intent:

- **Large multi-app repositories (e.g., 30–40 Django apps):**
  - Put cross-cutting org/repo standards in the repository root `EXPECTATIONS.md` (e.g., migrations, logging, security, test runners).
  - Put shared domain/layer conventions in intermediate grouping directories (e.g., `apps/EXPECTATIONS.md` or `services/EXPECTATIONS.md`) when they apply to multiple apps.
  - Put app-specific rules and overrides in that app's directory (e.g., `apps/billing/EXPECTATIONS.md`). Sibling apps (e.g., `apps/inventory/`) remain completely isolated from `apps/billing/` overrides.
  - Override an inherited subject by writing an explicit rule with the exact same `kebab-case` subject in the narrower folder (no special tombstone syntax).
- **Flat or small repositories (e.g., JavaScript/TypeScript packages):**
  - Keep most rules in the repository root `EXPECTATIONS.md`, grouped cleanly under `##` categories (`TypeScript`, `CSS`, `Testing`, `Build`).
  - Add subfolder `EXPECTATIONS.md` files only where a subtree genuinely diverges (e.g., `src/legacy/`, `tests/`, `scripts/`).

## Workflow

1. Resolve the requested target directory. Use the current working directory only when the user did not name another location. Stop if the target is ambiguous.
2. Inspect inherited expectations first:

```bash
python3 <skill-directory>/scripts/initialize_expectations.py resolve <target-directory>
```

3. Express each expectation as a category, `kebab-case-subject`, and mandatory expectation. Ask for a subject when the intended override boundary is unclear.
4. Add or update the rule:

```bash
python3 <skill-directory>/scripts/initialize_expectations.py <target-directory> --category <category> --subject <subject> --expectation <expectation>
```

5. Additional maintenance commands (all accept optional `--root <dir>` for non-Git workspaces):

```bash
# Resolve effective rules with provenance (markdown or json)
python3 <skill-directory>/scripts/initialize_expectations.py resolve <file-or-dir> --format json

# Validate all EXPECTATIONS.md files in a repo or subtree
python3 <skill-directory>/scripts/initialize_expectations.py validate [path]

# Surgically remove a subject and prune empty categories
python3 <skill-directory>/scripts/initialize_expectations.py remove <target-directory> --subject <subject>

# List all EXPECTATIONS.md files and rule counts across a repo
python3 <skill-directory>/scripts/initialize_expectations.py list [repo-root]
```

6. If any command fails, report the error and stop. Do not rewrite malformed files, infer duplicate precedence, or bypass validation.
7. The script sorts categories and rules, consolidating moved subjects into their new category. Report the created or updated file, its governed subtree, and the changed subject. Do not print the global instruction during ordinary updates.

## Opt-In Global Discovery Instruction

Global discovery is **strictly opt-in** and is never injected automatically during `install`, `update`, or normal skill runs. Users choose between two explicit manual flows:

1. **Per-session manual trigger (ephemeral opt-in):**
   When the user explicitly asks to *"load the expectations discovery instruction"* (or invokes a session trigger) for the current conversation only, run:

   ```bash
   python3 <skill-directory>/scripts/initialize_expectations.py --print-global-instruction
   ```

   Apply the printed discovery and fail-closed contract for the remainder of that session without modifying any global config files.

2. **One-time manual global setup (print-only copy):**
   When the user explicitly asks for the expectations system prompt or global instruction to paste into their harness, run:

   ```bash
   python3 <skill-directory>/scripts/initialize_expectations.py --print-global-instruction --harness <claude|codex|cursor|generic>
   ```

   Or via the controller CLI:

   ```bash
   expectations-ctl print-global-instruction --harness <claude|codex|cursor|generic>
   ```

   Reproduce the complete `Required global instruction` block verbatim along with its harness placement hint (`~/.claude/CLAUDE.md`, `~/.codex/AGENTS.md`, Cursor User Rules, or main system prompt). This mode only prints the prompt; it does not create or change any `EXPECTATIONS.md` or global prompt file.

## Fail-Closed Contract

- Use the script rather than hand-editing a generated file; it keeps categories and rules sorted as the file grows.
- Stop when an applicable expectation is unreadable, ambiguous, contradictory, conflicts with a higher-priority instruction, or cannot be delivered to a delegated agent.
- A repository with no applicable `EXPECTATIONS.md` has no scoped expectations and may proceed normally.
- Never modify global instructions automatically. The user copies the displayed block into their agent harness's global instruction file (such as `~/.claude/CLAUDE.md`, `~/.codex/AGENTS.md`, Cursor User Rules, or their main system prompt) only when they explicitly request it.

## Example

```text
## Documentation

- `comments`: Document current behavior only; leave no historical-removal comments.
- `retired-api-key`: Treat the retired key as nonexistent and add no handling for it.
```

A deeper `comments` subject replaces the parent `comments` subject for that subtree. The unrelated `retired-api-key` expectation remains active.
