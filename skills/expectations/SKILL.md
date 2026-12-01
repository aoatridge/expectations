---
name: expectations
description: Use when the user says to add something to expectations, record an expectation, initialize folder expectations, change or remove a scoped expectation, resolve or list expectations, validate expectation syntax or precedence, audit or split mixed expectations, suggest or extract expectations from the current conversation or past sessions, or request the expectations system prompt.
---

# Expectations

Create and maintain mandatory, hierarchically scoped `EXPECTATIONS.md` files across a single user-wide global base and per-project/per-app directories.

**Resolution order (broadest to most specific):**
`global base (~/.expectations/EXPECTATIONS.md or $XDG_CONFIG_HOME/expectations/EXPECTATIONS.md)` -> `repository root (EXPECTATIONS.md)` -> `intermediate directories` -> `nearest owning app / working directory`.

Distinct `kebab-case` subjects accumulate across layers; when the same subject appears more than once, the closest (most specific) expectation wins. Keep large files readable by grouping rules under Markdown `##` categories.

## Startup Index (Mandatory — Once Per Session Load)

The **very first time** the `/expectations` skill is loaded in a session, run a **one-time** startup index before deciding to add, create, append, override, or move any expectation:

```bash
python3 <skill-directory>/scripts/initialize_expectations.py index <repo-root>
```

- Run this **once per session load** — do not re-run it repeatedly on every turn.
- The index maps **both** the user's global `EXPECTATIONS.md` and every per-project / per-app `EXPECTATIONS.md` across the working tree (relative scopes, categories, subjects, rule counts), detects app/package boundaries, and surfaces scoping health alerts (misplaced rules or mixed-app files).
- Use this map to know where every file lives before touching anything.

## Mandatory Ask-Before-Write Scope Decision (HARD REQUIREMENT)

**HARD REQUIREMENT — NOT A SUGGESTION:** Whenever you are about to write or suggest a new expectation, you **MUST** explicitly ask the user whether it should be placed **globally** (in the user's home-directory `EXPECTATIONS.md`, applying to every project on this machine) or **per-app / per-project** (in the nearest owning app/project directory). **NEVER silently choose a level.**

- Example: if the user says *"never zip or compress a file"*, ask:
  > *"Do you want that global so no project on your machine can zip files, or just for this project?"* (or for the specific owning app folder, such as `apps/billing/`).
- Only skip asking if the user already explicitly stated the exact level in the same request (for example, *"add a global expectation..."* or *"add this to `apps/billing/EXPECTATIONS.md`"*).
- Do not write to either the global `EXPECTATIONS.md` or any project/app `EXPECTATIONS.md` until the user confirms the scope.

## Hierarchical Placement Rule (Nearest Owning App — Never Dump at Root)

When placing a per-project or per-app expectation, **walk the folder tree and place each `EXPECTATIONS.md` in the nearest app/project subdirectory that actually owns the context — NEVER the repository root when the context belongs to a specific app.**

- Always run `locate` before writing when the owning folder is not already obvious:

```bash
python3 <skill-directory>/scripts/initialize_expectations.py locate <target-path> --subject <subject> --text "<expectation>"
```

- The helper detects app, package, and subsystem boundaries automatically:
  - Children of container folders (`apps/<name>`, `packages/<name>`, `services/<name>`, `modules/<name>`, `libs/<name>`, `crates/<name>`, etc.)
  - Directories with project/app markers (`apps.py`, `package.json`, `pyproject.toml`, `Cargo.toml`, `go.mod`, `setup.py`, `Gemfile`, `pom.xml`, etc.)
  - Existing subfolder `EXPECTATIONS.md` files
- **Large multi-app repositories (e.g., 30–40 complex apps):**
  - **Global (`--global`):** Machine-wide personal/workflow rules that apply to every project on the machine (`~/.expectations/EXPECTATIONS.md` or `$XDG_CONFIG_HOME/expectations/EXPECTATIONS.md`, shared across Claude Code, Codex, and Cursor).
  - **Repository root (`EXPECTATIONS.md`):** Strictly cross-cutting repo-wide standards (migrations policy, logging format, security, test runners). Never dump app-specific rules here.
  - **Intermediate container (`apps/EXPECTATIONS.md`, `services/EXPECTATIONS.md`):** Shared layer conventions that genuinely apply to every app underneath.
  - **Nearest owning app (`apps/billing/EXPECTATIONS.md`):** All app-specific rules and overrides. Sibling apps (e.g., `apps/inventory/`) remain completely isolated from `apps/billing/`.
  - Override an inherited global, root, or parent rule by writing an explicit rule with the exact same `kebab-case` subject in the narrower folder (no special tombstone syntax).
- **Flat or small repositories (e.g., single JS/TS package):**
  - Keep project-wide rules in the repository root `EXPECTATIONS.md`, grouped under `##` categories (`TypeScript`, `CSS`, `Testing`, `Build`), and add subfolder files only where a subtree genuinely diverges (`src/legacy/`, `tests/`, `scripts/`).

## Capture an Expectation

When the user says to add, change, or override an expectation:

1. Ensure the one-time **Startup Index** has run in this session.
2. Run `locate` on the current/named target with the candidate rule to identify the tightest owning app/project directory (refusing root dumping for app-owned rules).
3. **Ask the user to confirm the scope** (global vs. per-app/per-project — HARD REQUIREMENT above) unless they already explicitly specified it.
4. Run `resolve` on the target directory to inspect inherited expectations from global base -> repo root -> target.
5. Reuse the exact parent `kebab-case` subject when overriding an inherited rule, and avoid duplicating rules already inherited unchanged.
6. Choose a concise Markdown category (`CSS`, `TypeScript`, `Django`, `Testing`, etc.), a concise `kebab-case` subject, and a mandatory single-line expectation without rationale, history, examples, warnings, or extra metadata (other than an optional trailing `[expires: YYYY-MM-DD]` tag for short-lived rules).
7. Write the rule using `initialize_expectations.py` (with `--global` for global rules, `--strict-scope` on project/app writes to guard against root dumping, and `--expires YYYY-MM-DD` or `--expires-in <N><unit>` when the user wants a short-lived expectation).
8. Show the exact bullet added, replaced, moved, or removed, along with its file path and governed scope.

## Short-Lived / Expiring Expectations

Expectations can optionally carry a concrete trailing expiry date tag: `[expires: YYYY-MM-DD]` (for example, temporary migration guardrails, feature-flag workarounds, or rules tied to a sibling ticket).

1. **Natural creation (always store a concrete date):**
   - When the user asks naturally for a temporary or expiring rule (for example, *"Create an expectation that expires in a week"* or *"Add a temporary rule for 3 days"*), compute the concrete ISO date and write it explicitly using `--expires-in` (`3d`, `7d`, `1w`, `2w`, `1m`) or `--expires YYYY-MM-DD`:
   ```bash
   python3 <skill-directory>/scripts/initialize_expectations.py <target-directory> --category <category> --subject <subject> --expectation "<expectation>" --expires-in 1w --strict-scope
   python3 <skill-directory>/scripts/initialize_expectations.py <target-directory> --category <category> --subject <subject> --expectation "<expectation>" --expires 2026-06-15 --strict-scope
   ```
   - Never store a relative duration like `1w` in `EXPECTATIONS.md`; the script always resolves and writes the concrete `[expires: YYYY-MM-DD]` date.
   - Plain expectations without an expiry tag continue to work unchanged.

2. **Conversational review when expired or nearing expiry:**
   - `index`, `audit`, `list`, and `resolve` flag both **expired** rules (`days_overdue`) and **expiring-soon** rules (`days_remaining`, default within 3 days via `--expiring-within-days N`).
   - Whenever you encounter an expired or nearing-expiry expectation during indexing, resolution, or auditing, surface it conversationally to the user and ask what they want to do — for example:
     > *"It's been three days since this expectation's date (`2026-06-01`), it might be invalid — want to remove it, extend it, or ignore it?"*
   - For a nearing-expiry rule (including one expiring today), mention how many days remain and ask whether it should be kept, extended, or removed.

3. **NEVER auto-prune or silently drop expired expectations (HARD REQUIREMENT):**
   - **Never automatically delete, prune, skip, or silently ignore an expired expectation.** Expired rules stay active and visible in `EXPECTATIONS.md` and in all script outputs until the human explicitly decides what to do.
   - **Why:** The developer may not know whether a referenced sibling ticket, rollout, or migration was actually finished by another developer. The AI flags the expiry date and asks; the human decides whether to **remove**, **extend** (update with a new `--expires` / `--expires-in`), or **ignore** it.

## Active Maintenance & Scoping Pass

The skill and model proactively own keeping the expectation layout clean, accurate, and scalable as work proceeds:

1. **Audit for drift, misplaced rules, and mixed-app files:**

```bash
python3 <skill-directory>/scripts/initialize_expectations.py audit <repo-root>
```

2. **Watch for:**
   - **Mixed-app files** (especially a root-level or parent `EXPECTATIONS.md` containing rules from multiple apps).
   - **Misplaced app-specific rules** sitting at the repository root, in a parent container folder, or inside the wrong sibling app.
   - **Outdated or obsolete rules** that contradict current code or are no longer relevant.
   - **Redundant child rules** that duplicate an identical parent/global rule.
   - **Empty `EXPECTATIONS.md` files** with 0 rules.
3. **Break apart and relocate mixed or misplaced rules cleanly** using atomic `relocate` (writes targets first so no rule is ever lost, prunes empty categories, and removes empty source files automatically unless `--keep-empty-source` is passed):

```bash
# Move specific subjects from root to an owning app directory
python3 <skill-directory>/scripts/initialize_expectations.py relocate --from <repo-root> --to <repo-root>/apps/billing --subject billing-decimal --subject invoice-atomic

# Split a mixed root EXPECTATIONS.md across multiple owning apps in one shot
python3 <skill-directory>/scripts/initialize_expectations.py relocate --from <repo-root> \
  --map billing-decimal=<repo-root>/apps/billing \
  --map inventory-sku=<repo-root>/apps/inventory \
  --map shipping-rates=<repo-root>/apps/shipping
```

4. Report every relocated, updated, or removed rule clearly to the user.

## Workflow Commands

All project commands accept optional `--root <dir>` (for non-Git workspaces) and `--global-file <path>` (or `EXPECTATIONS_GLOBAL_FILE`):

```bash
# 1. One-time startup index (run once per session load)
python3 <skill-directory>/scripts/initialize_expectations.py index [repo-root] [--format json] [--expiring-within-days 3]

# 2. Locate the tightest owning app/project directory (prevents root dumping)
python3 <skill-directory>/scripts/initialize_expectations.py locate <target-path> [--subject <subject>] [--text "<rule>"] [--format json]

# 3. Resolve effective merged rules (global -> repo root -> target) with provenance & expiry status
python3 <skill-directory>/scripts/initialize_expectations.py resolve <file-or-dir> [--format json] [--expiring-within-days 3]

# 4a. Add or update a per-app / per-project rule (use --strict-scope to refuse root dumping; optional --expires / --expires-in)
python3 <skill-directory>/scripts/initialize_expectations.py <target-directory> --category <category> --subject <subject> --expectation "<expectation>" [--expires YYYY-MM-DD | --expires-in 1w] --strict-scope

# 4b. Add or update a global cross-project rule (~/.expectations/EXPECTATIONS.md)
python3 <skill-directory>/scripts/initialize_expectations.py --global --category <category> --subject <subject> --expectation "<expectation>" [--expires YYYY-MM-DD | --expires-in 1w]

# 5. Audit for misplaced, mixed-app, redundant, empty, or expired/expiring expectations
python3 <skill-directory>/scripts/initialize_expectations.py audit [repo-root] [--format json] [--expiring-within-days 3]

# 6. Split or relocate subjects atomically between EXPECTATIONS.md files (supports 'global')
python3 <skill-directory>/scripts/initialize_expectations.py relocate --from <source-dir> --to <target-dir> --subject <subject>
python3 <skill-directory>/scripts/initialize_expectations.py relocate --from <source-dir> --map <subject1>=<app1-dir> --map <subject2>=<app2-dir>

# 7. Validate all EXPECTATIONS.md files (global + repo/subtree)
python3 <skill-directory>/scripts/initialize_expectations.py validate [path]

# 8. Surgically remove a subject and prune empty categories (add --prune-empty to remove empty file)
python3 <skill-directory>/scripts/initialize_expectations.py remove <target-directory> --subject <subject>
python3 <skill-directory>/scripts/initialize_expectations.py remove --global --subject <subject>

# 9. List all EXPECTATIONS.md files and rule counts across a repo
python3 <skill-directory>/scripts/initialize_expectations.py list [repo-root] [--json]
```

If any command fails, report the error and stop. Do not rewrite malformed files, infer duplicate precedence, or bypass validation. Do not print the global instruction during ordinary updates.

## Suggest Expectations from Current or Past Sessions

When the user asks to mine, extract, or suggest expectations from the current conversation or from past sessions:

1. **Analyze the current session context** directly for corrections, standing preferences, architectural rules, tool/testing constraints, and recurring guidance established in the active conversation.
2. **Discover and read past sessions** when requested (or when looking for recurring guidance across sessions) using the read-only session helper. It supports Claude Code (`~/.claude/projects/<encoded>/*.jsonl`), Codex (`~/.codex/sessions`, `$CODEX_HOME/sessions`, and custom `~/.codex*` folders such as work and personal profiles), Cursor transcripts, and explicit user-supplied files or directories:

```bash
# Discover recent sessions for the current project across supported harnesses
python3 <skill-directory>/scripts/session_expectations.py discover --project <repo-root>

# Read normalized turns from discovered or explicit session files
python3 <skill-directory>/scripts/session_expectations.py read --project <repo-root> --limit 5
python3 <skill-directory>/scripts/session_expectations.py read --path <session-file-or-dir>

# Extract candidate expectations using hierarchical nearest-app placement (read-only)
python3 <skill-directory>/scripts/session_expectations.py suggest --target <target-directory>
python3 <skill-directory>/scripts/session_expectations.py suggest --target <target-directory> --path <session-file-or-dir> --format json
```

3. **Compare against existing resolved rules** (`initialize_expectations.py resolve`, including the global base layer) to avoid duplicating already-active expectations and to clearly flag any candidate that would override an inherited or existing rule.
4. **Present suggested candidates clearly** before writing anything. For each candidate, show:
   - Scope choices to confirm (`global` vs. nearest owning app/project folder such as `apps/billing/EXPECTATIONS.md`)
   - `## Category`
   - Backticked `kebab-case` subject and concise single-line expectation text
   - Brief provenance (current session or past session/turn it came from), plus whether it is `new` or a `potential override` of an existing rule
5. **Always require explicit user accept/reject AND scope confirmation before writing.** Never silently auto-write suggested expectations to the global `EXPECTATIONS.md` or any project `EXPECTATIONS.md` file. Wait for the user to accept, edit, or reject specific candidates and confirm whether each accepted rule is global or per-app/per-project, then write only the accepted ones using `initialize_expectations.py`.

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

   Reproduce the complete `Required global instruction` block verbatim along with its harness placement hint (`~/.claude/CLAUDE.md`, `~/.codex/AGENTS.md`, Cursor User Rules, or main system prompt). This mode only prints the prompt; it does not create or change any `EXPECTATIONS.md` or global prompt file.

## Fail-Closed Contract

- Use the script rather than hand-editing a generated file; it keeps categories and rules sorted as the file grows.
- Stop when an applicable expectation is unreadable, ambiguous, contradictory, conflicts with a higher-priority instruction, or cannot be delivered to a delegated agent.
- A repository with no applicable `EXPECTATIONS.md` (and no global `EXPECTATIONS.md`) has no scoped expectations and may proceed normally.
- Never modify global instructions automatically. The user copies the displayed block into their agent harness's global instruction file (such as `~/.claude/CLAUDE.md`, `~/.codex/AGENTS.md`, Cursor User Rules, or their main system prompt) only when they explicitly request it.

## Example

```text
## Documentation

- `comments`: Document current behavior only; leave no historical-removal comments.
- `retired-api-key`: Treat the retired key as nonexistent and add no handling for it.
```

A deeper `comments` subject replaces the global or parent `comments` subject for that subtree. The unrelated `retired-api-key` expectation remains active.
