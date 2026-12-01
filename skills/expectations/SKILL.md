---
name: expectations
description: Use when the user says to add something to expectations, record an expectation, initialize folder expectations, change or remove a scoped expectation, resolve or list expectations, validate expectation syntax or precedence, audit or split mixed expectations, suggest or extract expectations from the current conversation or past sessions, or request the expectations system prompt.
---

# Expectations

Create and maintain mandatory, hierarchically scoped `EXPECTATIONS.md` files across a single user-wide global base and per-project/per-app directories.

This skill is **for the AI**: the user simply talks to you in natural language. Never ask the user to run operational CLI commands, flags, privileged operations, or manual configuration steps.

**Resolution order (broadest to most specific):**
`global base (~/.expectations/EXPECTATIONS.md or $XDG_CONFIG_HOME/expectations/EXPECTATIONS.md)` -> `repository root (EXPECTATIONS.md)` -> `intermediate directories` -> `nearest owning app / working directory`.

Distinct `kebab-case` subjects accumulate across layers; when the same subject appears more than once, the closest (most specific) expectation wins. Keep large files readable by grouping rules under Markdown `##` categories.

## Startup Index (Mandatory — Once Per Session Load)

The **very first time** the `/expectations` skill is loaded in a session, perform a **one-time** startup index before deciding to add, create, append, override, or move any expectation:

- Run this **once per session load** — do not repeat it on every turn.
- Map **both** the user's global `EXPECTATIONS.md` and every per-project / per-app `EXPECTATIONS.md` across the working tree (relative scopes, categories, subjects, rule counts), detect app/package boundaries, and note any scoping health alerts (misplaced rules, mixed-app files) as well as any expired or nearing-expiry expectations.
- Use this map to know where every file lives before touching anything.

## Mandatory Ask-Before-Write Scope Decision (HARD REQUIREMENT)

**HARD REQUIREMENT — NOT A SUGGESTION:** Whenever you are about to write or suggest a new expectation, you **MUST** explicitly ask the user whether it should be placed **globally** (in the user's home-directory `EXPECTATIONS.md`, applying to every project on this machine) or **per-app / per-project** (in the nearest owning app/project directory). **NEVER silently choose a level.**

- Example: if the user says *"never zip or compress a file"*, ask:
  > *"Do you want that global so no project on your machine can zip files, or just for this project?"* (or for the specific owning app folder, such as `apps/billing/`).
- Only skip asking if the user already explicitly stated the exact level in the same request (for example, *"add a global expectation..."* or *"add this to `apps/billing/EXPECTATIONS.md`"*).
- Do not write to either the global `EXPECTATIONS.md` or any project/app `EXPECTATIONS.md` until the user confirms the scope.

## Hierarchical Placement Rule (Nearest Owning App — Never Dump at Root)

When placing a per-project or per-app expectation, **walk the folder tree and place each `EXPECTATIONS.md` in the nearest app/project subdirectory that actually owns the context — NEVER the repository root when the context belongs to a specific app.**

- Detect app, package, and subsystem boundaries automatically before writing:
  - Children of container folders (`apps/<name>`, `packages/<name>`, `services/<name>`, `modules/<name>`, `libs/<name>`, `crates/<name>`, etc.)
  - Directories with project/app markers (`apps.py`, `package.json`, `pyproject.toml`, `Cargo.toml`, `go.mod`, `setup.py`, `Gemfile`, `pom.xml`, etc.)
  - Existing subfolder `EXPECTATIONS.md` files
  - Any `.expectations.toml` scope hints present in the repository (used automatically by the AI; never ask the user to configure it manually)
- **Large multi-app repositories (e.g., 30–40 complex apps):**
  - **Global:** Machine-wide personal/workflow rules that apply to every project on the machine (`~/.expectations/EXPECTATIONS.md` or `$XDG_CONFIG_HOME/expectations/EXPECTATIONS.md`, shared across Claude Code, Codex, and Cursor).
  - **Repository root (`EXPECTATIONS.md`):** Strictly cross-cutting repo-wide standards (migrations policy, logging format, security, test runners). Never dump app-specific rules here.
  - **Intermediate container (`apps/EXPECTATIONS.md`, `services/EXPECTATIONS.md`):** Shared layer conventions that genuinely apply to every app underneath.
  - **Nearest owning app (`apps/billing/EXPECTATIONS.md`):** All app-specific rules and overrides. Sibling apps (e.g., `apps/inventory/`) remain completely isolated from `apps/billing/`.
  - Override an inherited global, root, or parent rule by writing an explicit rule with the exact same `kebab-case` subject in the narrower folder (no special tombstone syntax).
- **Flat or small repositories (e.g., single JS/TS package):**
  - Keep project-wide rules in the repository root `EXPECTATIONS.md`, grouped under `##` categories (`TypeScript`, `CSS`, `Testing`, `Build`), and add subfolder files only where a subtree genuinely diverges (`src/legacy/`, `tests/`, `scripts/`).

## Capture, Update, or Remove an Expectation

When the user asks to add, change, override, or remove an expectation:

1. Ensure the one-time **Startup Index** has run in this session.
2. Identify the tightest owning app/project directory (refusing to dump app-owned rules at the repository root).
3. **Ask the user to confirm the scope** (global vs. per-app/per-project — HARD REQUIREMENT above) unless they already explicitly specified it.
4. Resolve inherited expectations from global base -> repo root -> target.
5. Reuse the exact parent `kebab-case` subject when overriding an inherited rule, and avoid duplicating rules already inherited unchanged.
6. Choose a concise Markdown category (`CSS`, `TypeScript`, `Django`, `Testing`, etc.), a concise `kebab-case` subject, and a mandatory single-line expectation without rationale, history, examples, warnings, or extra metadata (other than an optional trailing `[expires: YYYY-MM-DD]` tag for short-lived rules).
7. Apply the change cleanly using the bundled internal Python helpers in `<skill-directory>/scripts/initialize_expectations.py` (keeping categories and subjects sorted, preserving valid syntax, and pruning empty categories on removal).
8. Show the exact bullet added, replaced, moved, or removed, along with its file path and governed scope.

## Short-Lived / Expiring Expectations

Expectations can optionally carry a concrete trailing expiry date tag: `[expires: YYYY-MM-DD]` (for example, temporary migration guardrails, feature-flag workarounds, or rules tied to a sibling ticket).

1. **Natural-language creation (always store a concrete date):**
   - When the user asks naturally for a temporary or expiring rule (for example, *"Create an expectation that expires in a week"* or *"Add a temporary rule for 3 days"*), compute the concrete ISO calendar date (`YYYY-MM-DD`) and write the trailing `[expires: YYYY-MM-DD]` tag directly in the `EXPECTATIONS.md` entry (for example, `- \`v1-fallback\`: Keep the v1 checkout fallback enabled until BILL-42 ships. [expires: 2026-06-15]`).
   - Never store a relative duration like `1w` or `next Friday` in `EXPECTATIONS.md`; always resolve it to a concrete `[expires: YYYY-MM-DD]` date.
   - Plain expectations without an expiry tag continue to work unchanged.

2. **Conversational review when expired or nearing expiry:**
   - During startup indexing, resolution, audits, or when the user asks what's expiring, evaluate `[expires: YYYY-MM-DD]` tags against today's date (flagging both **expired** rules with days overdue and **expiring-soon** rules within ~3 days of their date).
   - Whenever you encounter an expired or nearing-expiry expectation, surface it conversationally to the user and ask what they want to do — for example:
     > *"It's been three days since this expectation's date (`2026-06-01`), it might be invalid — want to remove it, extend it, or ignore it?"*
   - For a nearing-expiry rule (including one expiring today), mention how many days remain and ask whether it should be kept, extended, or removed.

3. **NEVER auto-prune or silently drop expired expectations (HARD REQUIREMENT):**
   - **Never automatically delete, prune, skip, or silently ignore an expired expectation.** Expired rules stay active and visible in `EXPECTATIONS.md` until the human explicitly decides what to do.
   - **Why:** The developer may not know whether a referenced sibling ticket, rollout, or migration was actually finished by another developer. The AI flags the expiry date and asks; the human decides whether to **remove**, **extend** (update the `[expires: YYYY-MM-DD]` date in the entry), or **ignore** it.

## Active Maintenance & Scoping Pass

The skill and model proactively own keeping the expectation layout clean, accurate, and scalable as work proceeds:

1. **Watch for:**
   - **Mixed-app files** (especially a root-level or parent `EXPECTATIONS.md` containing rules from multiple apps).
   - **Misplaced app-specific rules** sitting at the repository root, in a parent container folder, or inside the wrong sibling app.
   - **Outdated or obsolete rules** that contradict current code or are no longer relevant.
   - **Redundant child rules** that duplicate an identical parent/global rule.
   - **Empty `EXPECTATIONS.md` files** with 0 rules.
   - **Expired or nearing-expiry expectations** (surface conversationally; never auto-prune).
2. **Break apart and relocate mixed or misplaced rules cleanly** (writing targets first so no rule is ever lost, avoiding silent overwrites of conflicting destination subjects, pruning empty categories, and cleanly removing empty source files).
3. Report every relocated, updated, or removed rule clearly to the user, including any inheritance changes.

## Suggest Expectations from Current or Past Sessions

When the user asks to mine, extract, or suggest expectations from the current conversation or from past sessions:

1. **Analyze the current session context** directly for corrections, standing preferences, architectural rules, tool/testing constraints, and recurring guidance established in the active conversation.
2. **Discover and read past sessions** when requested (or when looking for recurring guidance across sessions) using the read-only internal session helper (`<skill-directory>/scripts/session_expectations.py`). It supports Claude Code (`~/.claude/projects/<encoded>/*.jsonl`), Codex (`~/.codex/sessions`, `$CODEX_HOME/sessions`, and custom `~/.codex*` folders such as work and personal profiles), and Cursor transcripts.
3. **Compare against existing resolved rules** (including the global base layer) to avoid duplicating already-active expectations and to clearly flag any candidate that would override an inherited or existing rule.
4. **Present suggested candidates clearly** before writing anything. For each candidate, show:
   - Scope choices to confirm (`global` vs. nearest owning app/project folder such as `apps/billing/EXPECTATIONS.md`)
   - `## Category`
   - Backticked `kebab-case` subject and concise single-line expectation text
   - Brief provenance (current session or past session/turn it came from), plus whether it is `new` or a `potential override` of an existing rule
5. **Always require explicit user accept/reject AND scope confirmation before writing.** Never silently auto-write suggested expectations to the global `EXPECTATIONS.md` or any project `EXPECTATIONS.md` file. Wait for the user to accept, edit, or reject specific candidates and confirm whether each accepted rule is global or per-app/per-project, then write only the accepted ones.

## Opt-In Global Discovery Instruction

Global discovery is **strictly opt-in** and is never injected automatically during `install`, `update`, or normal skill runs. Users choose between two explicit manual flows:

1. **Per-session manual trigger (ephemeral opt-in):**
   When the user explicitly asks to *"load the expectations discovery instruction"* for the current conversation only, apply the global discovery and fail-closed contract for the remainder of that session without modifying any global config files.

2. **One-time manual global setup (print-only copy):**
   When the user explicitly asks for the expectations system prompt or global instruction to paste into their harness, reproduce the complete `Required global instruction` block verbatim (from `format_global_instruction` in the bundled internal helper) along with its harness placement hint (`~/.claude/CLAUDE.md`, `~/.codex/AGENTS.md`, Cursor User Rules, or main system prompt). Do not create or change any `EXPECTATIONS.md` or global prompt file.

## Fail-Closed Contract

- Stop when an applicable expectation is unreadable, ambiguous, contradictory, conflicts with a higher-priority instruction, or cannot be delivered to a delegated agent.
- Do not rewrite malformed files, infer duplicate precedence, or bypass validation.
- A repository with no applicable `EXPECTATIONS.md` (and no global `EXPECTATIONS.md`) has no scoped expectations and may proceed normally.
- Never modify global instructions automatically. The user copies the displayed block into their agent harness's global instruction file (such as `~/.claude/CLAUDE.md`, `~/.codex/AGENTS.md`, Cursor User Rules, or their main system prompt) only when they explicitly request it.

## Example

```text
## Documentation

- `comments`: Document current behavior only; leave no historical-removal comments.
- `retired-api-key`: Treat the retired key as nonexistent and add no handling for it.
```

A deeper `comments` subject replaces the global or parent `comments` subject for that subtree. The unrelated `retired-api-key` expectation remains active.
