# expectations

Folder-scoped, fail-closed `EXPECTATIONS.md` toolkit and multi-harness skill installer for coding agents (Claude Code, Codex, Cursor, and custom harnesses).

Zero third-party dependencies — built with Python 3 stdlib and a thin POSIX `install.sh` bootstrapper (requires only `sh`, `curl`, and `python3`; no Node, npm, or `git clone` step).

## Quickstart: One-Line Install & Uninstall

### Install

```sh
curl -sSL https://raw.githubusercontent.com/aoatridge/expectations/main/install.sh | sh
```

By default, the installer auto-detects installed harnesses (`~/.claude`, `~/.codex`, `~/.cursor`), places a canonical copy and `manifest.json` in `~/.local/share/expectations` (or `$XDG_DATA_HOME/expectations`), installs a CLI shim at `~/.local/bin/expectations-ctl`, and links `initialize-expectations` into each detected harness.

Pass installer flags through `sh -s --` to customize targets or mode:

```sh
# Target specific harnesses, all harnesses, or a custom directory
curl -sSL https://raw.githubusercontent.com/aoatridge/expectations/main/install.sh | sh -s -- --harnesses claude,codex
curl -sSL https://raw.githubusercontent.com/aoatridge/expectations/main/install.sh | sh -s -- --all
curl -sSL https://raw.githubusercontent.com/aoatridge/expectations/main/install.sh | sh -s -- --target my-agent=/path/to/my-agent/skills

# Preview without modifying any files
curl -sSL https://raw.githubusercontent.com/aoatridge/expectations/main/install.sh | sh -s -- --dry-run

# Copy files instead of symlinking from the canonical store
curl -sSL https://raw.githubusercontent.com/aoatridge/expectations/main/install.sh | sh -s -- --mode copy
```

### Zero-Residue Uninstall

```sh
expectations-ctl uninstall
```

(If `~/.local/bin` is not yet on your `PATH`, run `~/.local/bin/expectations-ctl uninstall`.)

`uninstall` verifies ownership (symlink targets / SHA-256 hashes) and removes every file, symlink, manifest, and empty directory created by the installer in one command. It fails closed if a managed target was repointed or edited by hand (pass `--force` to override), and never modifies user prompt files (`CLAUDE.md`, `AGENTS.md`, etc.) or project `EXPECTATIONS.md` files.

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

Expectations accumulate from the repository root down to the target file's directory. Rules with different `kebab-case` subjects accumulate; when the same subject appears deeper in the tree, the closest expectation wins.

### Multi-App Repository Example (e.g., Django)

```text
repo/
├── EXPECTATIONS.md                 # Repo-wide defaults
└── apps/
    ├── EXPECTATIONS.md             # Shared app-layer conventions
    ├── billing/
    │   └── EXPECTATIONS.md         # Billing-specific overrides & rules
    └── inventory/                  # Inherits repo + apps/ only (isolated from billing/)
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

## CLI Subcommands

Invoke `initialize_expectations.py` from the installed skill directory (all commands support optional `--root <dir>` for non-Git workspaces):

```sh
SCRIPT=~/.local/share/expectations/skills/initialize-expectations/scripts/initialize_expectations.py

# Create or surgically update a rule (atomic UTF-8 write, canonical sorting)
python3 "$SCRIPT" apps/billing \
  --category Money \
  --subject decimal-currency \
  --expectation "Represent all monetary values with Decimal, never float."

# Resolve effective merged expectations with provenance & override chains
python3 "$SCRIPT" resolve apps/billing/services/invoices.py
python3 "$SCRIPT" resolve apps/billing/services/invoices.py --format json

# Validate all EXPECTATIONS.md files in a repo or subtree (fails closed)
python3 "$SCRIPT" validate .

# Surgically remove a subject and prune empty categories
python3 "$SCRIPT" remove apps/billing --subject decimal-currency

# List all EXPECTATIONS.md files and rule counts across a repo
python3 "$SCRIPT" list .
python3 "$SCRIPT" list . --json
```

## Updating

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

1. **Per-session opt-in (no global config edits):** Ask your agent to *"load the expectations discovery instruction"* so it runs `--print-global-instruction` and follows the contract for that session only.
2. **One-time print-only global setup:** Print the verbatim instruction block with a harness-specific placement hint and paste it manually:

```sh
expectations-ctl print-global-instruction --harness claude   # ~/.claude/CLAUDE.md
expectations-ctl print-global-instruction --harness codex    # ~/.codex/AGENTS.md
expectations-ctl print-global-instruction --harness cursor   # Cursor User Rules
expectations-ctl print-global-instruction --harness generic  # Main system prompt
```

## Running Tests

```sh
python3 -m unittest discover -s tests -v
```
