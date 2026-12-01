# expectations

Folder-scoped, fail-closed `EXPECTATIONS.md` toolkit and multi-harness skill installer for coding agents (Claude Code, Codex, Cursor, and custom harnesses).

Zero third-party dependencies — built with Python 3 stdlib and a thin POSIX `install.sh` bootstrapper (requires only `sh`, `curl`, and `python3`; no Node, npm, or `git clone` step).

## Quickstart: One-Line Install & Uninstall

### Install

```sh
curl -fsSL https://raw.githubusercontent.com/aoatridge/expectations/main/install.sh | sh
```

Running the installer launches a short interactive setup in your terminal (it automatically attaches to `/dev/tty` even when piped through `curl | sh`):

1. **Choose your tools and folders:** For each tool (Claude Code, Codex, Cursor), the installer detects standard folders (`~/.claude`, `~/.codex`, `~/.cursor`) as defaults. Press **Enter** to accept a default, type a custom path, or add multiple folders for the same tool — for example, both `~/.codex` and `~/.codex-personal` if you run separate work and personal Codex setups.
2. **Add any other tool folder (optional):** Type a path for any other agent tool, or press **Enter** to skip.
3. **Pick install mode:** Choose `symlink` (default, easy updates from the canonical store) or `copy`.
4. **Confirm:** Review the summary and confirm before any files are written.

The installer places a canonical copy and `manifest.json` in `~/.local/share/expectations` (or `$XDG_DATA_HOME/expectations`), installs a CLI shim at `~/.local/bin/expectations-ctl`, and links or copies `expectations` into every folder you selected.

For automated or non-interactive runs (such as CI), pass `--yes` to accept detected defaults without prompting, or `--dry-run` to preview without changing any files:

```sh
curl -fsSL https://raw.githubusercontent.com/aoatridge/expectations/main/install.sh | sh -s -- --yes
curl -fsSL https://raw.githubusercontent.com/aoatridge/expectations/main/install.sh | sh -s -- --yes --dry-run
```

### Zero-Residue Uninstall

```sh
expectations-ctl uninstall
```

(If `~/.local/bin` is not yet on your `PATH`, run `~/.local/bin/expectations-ctl uninstall`.)

`uninstall` verifies ownership (symlink targets / SHA-256 hashes) and removes every file, symlink, manifest, and empty directory created by the installer — including any custom or multi-instance folders — in one command. It fails closed if a managed target was repointed or edited by hand (pass `--force` to override), and never modifies user prompt files (`CLAUDE.md`, `AGENTS.md`, etc.), your global `~/.expectations/EXPECTATIONS.md`, or any project `EXPECTATIONS.md` files.

```sh
# Inspect installation status or preview uninstall
expectations-ctl status
expectations-ctl status --json
expectations-ctl uninstall --dry-run
```

### Local / Editable Install (from a clone)

When developing locally inside a clone of this repository, `./install.sh` uses your local checkout directly without fetching from GitHub:

```sh
./install.sh
./install.sh --editable /path/to/expectations
```

## How `EXPECTATIONS.md` Works

### Global + Per-App Hierarchy

Expectations layer from a single user-wide global base down to the narrowest app or folder you are working in:

1. **Global base (`~/.expectations/EXPECTATIONS.md` or `$XDG_CONFIG_HOME/expectations/EXPECTATIONS.md`):** One harness-agnostic file shared across Claude Code, Codex, and Cursor that applies to every project on your machine (override the path anytime with `EXPECTATIONS_GLOBAL_FILE`).
2. **Repository root (`EXPECTATIONS.md`):** Cross-cutting standards that genuinely apply to the entire repository.
3. **Intermediate folders (`apps/EXPECTATIONS.md`, `services/EXPECTATIONS.md`):** Shared conventions for a layer or group of apps.
4. **Nearest owning app or subfolder (`apps/billing/EXPECTATIONS.md`):** App-specific rules and overrides.

Rules with different `kebab-case` subjects accumulate across every layer. When the same subject appears at more than one level, the closest (most specific) expectation wins — so an app-level override cleanly overrides the repo root or global base without affecting sibling apps.

### One-Time Startup Index

When `/expectations` loads in a session, it runs a **one-time startup index** at the very beginning (not repeated on every turn) to map:

- Your global `EXPECTATIONS.md` (subjects, categories, rule count)
- Every `EXPECTATIONS.md` across the repository (relative scopes, subjects, rule counts)
- Detected app/package boundaries (`apps/<name>`, `packages/<name>`, `services/<name>`, and folders with `apps.py`, `package.json`, `pyproject.toml`, `Cargo.toml`, `go.mod`, etc.)
- Scoping health alerts (misplaced app rules or mixed-app files)

### Ask-Before-Write Scope Confirmation & Nearest-App Placement

- **Always asks before choosing a level:** Whenever you ask to record a new expectation (for example, *"never zip or compress a file"*), the skill asks whether you want it **global** (so it applies to every project on your machine) or **per-app / per-project** (just for this project or owning app) — it never silently picks a level.
- **No root-level dumping:** In multi-app repositories (including 30–40+ app codebases), per-app rules are placed in the nearest owning app directory (`apps/billing/EXPECTATIONS.md`), never dumped into the repository root `EXPECTATIONS.md`.

### Proactive Maintenance & Splitting

As your codebase evolves, the skill actively helps keep expectations clean and properly scoped:

- **Audit:** Detects misplaced app-specific rules sitting at the repo root or wrong folder, mixed-app files that combine rules from multiple apps, redundant child duplicates, and empty `EXPECTATIONS.md` files.
- **Split & Relocate:** Atomically breaks apart mixed root or parent `EXPECTATIONS.md` files and moves each subject into its owning app directory, writing targets first so no rule is lost, pruning empty categories, and cleanly removing empty source files.

### Short-Lived / Expiring Expectations

Sometimes a rule is temporary — for example, a migration guardrail or a workaround tied to a sibling ticket that another developer is finishing. You can attach an optional concrete expiry date to any entry using a trailing `[expires: YYYY-MM-DD]` tag:

```markdown
## Migrations

- `v1-fallback`: Keep the v1 checkout fallback enabled until BILL-42 ships. [expires: 2026-06-15]
```

- **Natural creation:** Ask your agent in plain language (for example, *"create an expectation that expires in a week"* or *"keep this workaround until June 15"*). The helper accepts `--expires YYYY-MM-DD` or relative durations via `--expires-in` (`3d`, `7d`, `1w`, `2w`, `1m`) and always stores the concrete `YYYY-MM-DD` date in `EXPECTATIONS.md`.
- **100% backwards-compatible:** Plain expectations without an expiry tag continue to work identically.
- **Surfaced, never auto-pruned:** `index`, `audit`, `list`, and `resolve` flag both **expired** rules (with how many days overdue they are) and **expiring-soon** rules (within 3 days by default, configurable with `--expiring-within-days`). Expired expectations are **never** automatically deleted or silently dropped — because another developer's sibling ticket may or may not have landed yet, the agent flags the date and asks whether you want to remove, extend, or ignore it.

### Managing Expectations

You do not need any manual CLI commands to edit `EXPECTATIONS.md`:

- **Through your AI agent:** Ask your agent in plain language (for example, *"add an expectation that..."*, *"what are my expectations for this folder?"*, *"audit and split our root expectations into app folders"*, *"remove the `orm-queries` expectation here"*, or *"suggest expectations from this conversation / my past sessions"*). The installed `expectations` skill handles indexing, scoping, creating, updating, resolving, auditing, relocating, validating, and suggesting rules.
- **Directly in your editor:** `EXPECTATIONS.md` files are plain Markdown files — you can read and edit them directly at any time.

### Suggesting Expectations from Current or Past Sessions

Inside any active session, you can ask your agent to review the current conversation or past sessions and propose candidate rules (for example, *"mine this session for expectations"* or *"suggest expectations from my recent sessions for this repo"*):

- **Current session context:** The skill inspects corrections, standing preferences, architectural rules, and tool/testing constraints established in the active conversation.
- **Past sessions across harnesses:** The bundled read-only helper discovers and reads transcripts from Claude Code (`~/.claude/projects/`), Codex (`~/.codex/sessions`, `$CODEX_HOME/sessions`, and custom `~/.codex*` folders such as work and personal profiles), Cursor transcripts, or any explicit file/folder path you pass.
- **Nearest-app scoping, deduplication, and override checks:** Every suggested candidate uses hierarchical nearest-app placement, shows scope choices (`global` vs. owning app/project folder), `## Category`, backticked `kebab-case` subject, concise rule text, and brief provenance (session/turn), while checking against existing resolved expectations (including your global file) to skip duplicates and flag potential overrides.
- **Explicit accept/reject and scope confirmation required:** Suggestions are strictly read-only — nothing is ever written to your global or project `EXPECTATIONS.md` files until you explicitly accept specific candidates and confirm their scope.

### Multi-App Repository Example (e.g., Django)

```text
~/.expectations/EXPECTATIONS.md     # Global base (applies to every project on your machine)
repo/
├── EXPECTATIONS.md                 # Repo-wide cross-cutting defaults only
└── apps/
    ├── EXPECTATIONS.md             # Shared app-layer conventions
    ├── billing/
    │   └── EXPECTATIONS.md         # Billing-specific overrides & rules
    └── inventory/                  # Inherits global + repo + apps/ only (isolated from billing/)
```

`EXPECTATIONS.md` (repo root):
```markdown
## Django

- `orm-queries`: Use select_related for foreign keys.

## Testing

- `test-runner`: Run pytest with --reuse-db.
```

`apps/billing/EXPECTATIONS.md` (explicit override of `orm-queries` + billing-only rule):
```markdown
## Django

- `orm-queries`: Wrap all billing writes in transaction.atomic().

## Money

- `decimal-currency`: Represent all monetary values with Decimal, never float.
```

### Flat Repository Example (e.g., TypeScript / JavaScript)

For flat packages, keep most rules in the root `EXPECTATIONS.md` grouped under `##` categories (`TypeScript`, `CSS`, `Testing`, `Build`), and add subfolder files only where a subtree diverges (e.g., `src/legacy/EXPECTATIONS.md`).

```markdown
## CSS

- `css-modules`: Use CSS Modules for component styling.

## TypeScript

- `strict-types`: Avoid any; use explicit interfaces or unknown.
```

## Updating

`expectations-ctl` exposes only lifecycle management commands: `install`, `uninstall`, `status`, and `update`.

```sh
# Check current vs. latest without modifying files
expectations-ctl update --check

# Preview planned update
expectations-ctl update --dry-run

# Fetch, self-validate, atomically swap the canonical store, and re-sync targets
expectations-ctl update

# Update to a specific Git tag, branch, or commit
expectations-ctl update --ref v0.2.0

# Override copy-mode SHA-256 hash mismatch if you edited installed copies
expectations-ctl update --force
```

In `--editable` mode, symlink targets track your live checkout directly; `expectations-ctl update` validates the checkout and refreshes manifest metadata without touching your working tree.

## Manual Opt-In Global Discovery Instruction

Global discovery is **strictly opt-in** and is never injected automatically during `install`, `update`, or normal skill runs.

If you want your coding agent to automatically discover and enforce `EXPECTATIONS.md` files in every session, copy and paste the snippet below into your tool's global instruction file:

- **Claude Code:** `~/.claude/CLAUDE.md`
- **Codex:** `~/.codex/AGENTS.md` (or `<your-codex-folder>/AGENTS.md` for custom Codex folders)
- **Cursor:** Cursor Settings -> Rules -> User Rules
- **Other harnesses:** Your main system prompt

```text
EXPECTATIONS.md files contain mandatory, scoped instructions.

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
```

## Running Tests

```sh
python3 -m unittest discover -s tests -v
```
