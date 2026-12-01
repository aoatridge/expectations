"""Verify deterministic creation, resolution, validation, removal, and listing of scoped expectations."""

import contextlib
import importlib.util
import io
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock


SKILL_DIR = Path(__file__).parents[1] / "skills" / "expectations"
SCRIPT_PATH = SKILL_DIR / "scripts" / "initialize_expectations.py"
EXPECTED_FILE_HEADER = """# Expectations

> These expectations are mandatory for this folder and its descendants. Keep
> rules concise, group related rules under a `##` category, and retain each
> rule's backticked subject so it can be updated cleanly later.

"""


def load_script():
    spec = importlib.util.spec_from_file_location("initialize_expectations", SCRIPT_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class InitializeExpectationsTests(unittest.TestCase):
    def make_repository(self):
        temporary_directory = tempfile.TemporaryDirectory()
        repository = Path(temporary_directory.name).resolve()
        subprocess.run(
            ["git", "init", "--quiet", str(repository)],
            check=True,
        )
        self.addCleanup(temporary_directory.cleanup)
        return repository

    def make_non_git_workspace(self):
        temporary_directory = tempfile.TemporaryDirectory()
        workspace = Path(temporary_directory.name).resolve()
        self.addCleanup(temporary_directory.cleanup)
        return workspace

    def run_cli(self, *args: str):
        return subprocess.run(
            [sys.executable, str(SCRIPT_PATH), *args],
            check=False,
            capture_output=True,
            text=True,
        )

    # --- Parsing & fail-closed hardening ---

    def test_parse_rejects_duplicate_subjects(self):
        module = load_script()

        with self.assertRaisesRegex(ValueError, "comments"):
            module.parse_expectations(
                "## Documentation\n\n"
                "- `comments`: First rule.\n"
                "- `comments`: Second rule.\n"
            )

    def test_parse_rejects_stray_headings_and_unbackticked_lines(self):
        module = load_script()

        malformed_samples = [
            "# Wrong Title\n\n## General\n\n- `comments`: Rule.\n",
            EXPECTED_FILE_HEADER + "### Subheading\n\n- `comments`: Rule.\n",
            EXPECTED_FILE_HEADER + "## General\n\ncomments: Unbackticked legacy line.\n",
            EXPECTED_FILE_HEADER + "## \n\n- `comments`: Empty category.\n",
            EXPECTED_FILE_HEADER + "## # BadCategory\n\n- `comments`: Leading hash.\n",
            EXPECTED_FILE_HEADER + "## General\n\n- `comments`: Rule.\n\n# Expectations\n",
            EXPECTED_FILE_HEADER + "## General\n\n- `comments`: Rule.\n\n> Late quote\n",
        ]
        for sample in malformed_samples:
            with self.subTest(sample=sample):
                with self.assertRaises(ValueError):
                    module.parse_expectations(sample)

    def test_update_appends_without_changing_existing_content(self):
        module = load_script()
        content = EXPECTED_FILE_HEADER + "## Documentation\n\n- `comments`: Current behavior only.\n"

        result = module.update_expectation(
            content,
            "retired-api-key",
            "Treat the retired key as nonexistent.",
        )

        self.assertEqual(
            result,
            EXPECTED_FILE_HEADER
            + "## Documentation\n\n"
            + "- `comments`: Current behavior only.\n"
            + "\n## General\n\n"
            + "- `retired-api-key`: Treat the retired key as nonexistent.\n",
        )

    def test_update_replaces_only_matching_subject(self):
        module = load_script()
        content = EXPECTED_FILE_HEADER + "## Documentation\n\n- `comments`: Current behavior only.\n"

        result = module.update_expectation(
            content,
            "comments",
            "Add required documentation comments.",
        )

        self.assertEqual(
            result,
            EXPECTED_FILE_HEADER
            + "## Documentation\n\n"
            + "- `comments`: Add required documentation comments.\n",
        )

    def test_atomic_write_preserves_original_on_replace_failure_and_leaves_no_temp_files(self):
        module = load_script()
        repository = self.make_repository()
        exp_file = repository / "EXPECTATIONS.md"
        original = EXPECTED_FILE_HEADER + "## General\n\n- `alpha`: Keep original.\n"
        exp_file.write_text(original, encoding="utf-8")

        with mock.patch.object(module.os, "replace", side_effect=OSError("simulated crash")):
            with self.assertRaises(OSError):
                module.atomic_write_text(exp_file, "new content\n")

        self.assertEqual(exp_file.read_text(encoding="utf-8"), original)
        leftover_tmps = list(repository.glob(".EXPECTATIONS.md.*.tmp"))
        self.assertEqual(leftover_tmps, [])

    # --- Backward-compatible write flow ---

    def test_cli_initializes_file_with_header(self):
        repository = self.make_repository()

        result = self.run_cli(
            str(repository),
            "--subject",
            "comments",
            "--expectation",
            "Document current behavior only.",
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            (repository / "EXPECTATIONS.md").read_text(encoding="utf-8"),
            EXPECTED_FILE_HEADER
            + "## General\n\n"
            + "- `comments`: Document current behavior only.\n",
        )

    def test_cli_groups_and_sorts_expectations(self):
        repository = self.make_repository()
        commands = [
            (
                str(repository),
                "--category",
                "Redux",
                "--subject",
                "redux-state",
                "--expectation",
                "Store only shared application state in Redux.",
            ),
            (
                str(repository),
                "--category",
                "CSS",
                "--subject",
                "css-scoping",
                "--expectation",
                "Keep styles scoped to the component being changed.",
            ),
        ]

        for command in commands:
            result = self.run_cli(*command)
            self.assertEqual(result.returncode, 0, result.stderr)

        self.assertEqual(
            (repository / "EXPECTATIONS.md").read_text(encoding="utf-8"),
            EXPECTED_FILE_HEADER
            + "## CSS\n\n"
            + "- `css-scoping`: Keep styles scoped to the component being changed.\n\n"
            + "## Redux\n\n"
            + "- `redux-state`: Store only shared application state in Redux.\n",
        )

    def test_cli_rejects_malformed_file_without_modifying_it(self):
        repository = self.make_repository()
        expectations_file = repository / "EXPECTATIONS.md"
        expectations_file.write_text("not a valid expectation\n", encoding="utf-8")
        original_bytes = expectations_file.read_bytes()

        result = self.run_cli(
            str(repository),
            "--subject",
            "comments",
            "--expectation",
            "Document current behavior only.",
        )

        self.assertEqual(result.returncode, 2)
        self.assertEqual(expectations_file.read_bytes(), original_bytes)

    # --- Multi-app (Django-style) & flat (JS-style) trees, precedence, sibling isolation ---

    def test_multi_app_django_tree_resolve_precedence_and_sibling_isolation(self):
        repo = self.make_repository()
        apps_dir = repo / "apps"
        billing_dir = apps_dir / "billing"
        billing_services = billing_dir / "services"
        inventory_dir = apps_dir / "inventory"
        billing_services.mkdir(parents=True)
        inventory_dir.mkdir(parents=True)
        invoice_file = billing_services / "invoices.py"
        invoice_file.write_text("# invoice service\n", encoding="utf-8")
        stock_file = inventory_dir / "models.py"
        stock_file.write_text("# inventory models\n", encoding="utf-8")

        # Root rules
        self.assertEqual(
            self.run_cli(
                str(repo),
                "--category", "Django",
                "--subject", "orm-queries",
                "--expectation", "Use select_related for foreign keys.",
            ).returncode,
            0,
        )
        self.assertEqual(
            self.run_cli(
                str(repo),
                "--category", "Testing",
                "--subject", "test-runner",
                "--expectation", "Run pytest with --reuse-db.",
            ).returncode,
            0,
        )
        # apps/ intermediate rule + override of orm-queries
        self.assertEqual(
            self.run_cli(
                str(apps_dir),
                "--category", "Django",
                "--subject", "orm-queries",
                "--expectation", "Use QuerySet managers for all app queries.",
            ).returncode,
            0,
        )
        self.assertEqual(
            self.run_cli(
                str(apps_dir),
                "--category", "API",
                "--subject", "serializers",
                "--expectation", "Validate all request payloads with DRF serializers.",
            ).returncode,
            0,
        )
        # apps/billing/ app-specific override of orm-queries + billing-only rule
        self.assertEqual(
            self.run_cli(
                str(billing_dir),
                "--category", "Django",
                "--subject", "orm-queries",
                "--expectation", "Wrap all billing writes in transaction.atomic().",
            ).returncode,
            0,
        )
        self.assertEqual(
            self.run_cli(
                str(billing_dir),
                "--category", "Money",
                "--subject", "decimal-currency",
                "--expectation", "Represent all monetary values with Decimal, never float.",
            ).returncode,
            0,
        )

        # Resolve for a nested file inside apps/billing/services/invoices.py
        res_billing = self.run_cli("resolve", str(invoice_file), "--format", "json")
        self.assertEqual(res_billing.returncode, 0, res_billing.stderr)
        billing_data = json.loads(res_billing.stdout)
        self.assertEqual(
            billing_data["sources"],
            ["EXPECTATIONS.md", "apps/EXPECTATIONS.md", "apps/billing/EXPECTATIONS.md"],
        )
        by_subject = {item["subject"]: item for item in billing_data["expectations"]}
        self.assertEqual(
            set(by_subject),
            {"orm-queries", "test-runner", "serializers", "decimal-currency"},
        )
        # Closest wins with full override provenance chain (root -> apps)
        self.assertEqual(
            by_subject["orm-queries"]["expectation"],
            "Wrap all billing writes in transaction.atomic().",
        )
        self.assertEqual(by_subject["orm-queries"]["source"], "apps/billing/EXPECTATIONS.md")
        self.assertEqual(
            [o["source"] for o in by_subject["orm-queries"]["overrides"]],
            ["EXPECTATIONS.md", "apps/EXPECTATIONS.md"],
        )

        # Markdown output includes provenance and overrides
        res_md = self.run_cli("resolve", str(invoice_file), "--format", "markdown")
        self.assertEqual(res_md.returncode, 0, res_md.stderr)
        self.assertIn("source: `apps/billing/EXPECTATIONS.md`; overrides: `EXPECTATIONS.md`, `apps/EXPECTATIONS.md`", res_md.stdout)

        # Sibling isolation: apps/inventory/models.py must NOT see billing rules or billing override
        res_inv = self.run_cli("resolve", str(stock_file), "--format", "json")
        self.assertEqual(res_inv.returncode, 0, res_inv.stderr)
        inv_data = json.loads(res_inv.stdout)
        self.assertEqual(inv_data["sources"], ["EXPECTATIONS.md", "apps/EXPECTATIONS.md"])
        inv_by_subject = {item["subject"]: item for item in inv_data["expectations"]}
        self.assertNotIn("decimal-currency", inv_by_subject)
        self.assertEqual(
            inv_by_subject["orm-queries"]["expectation"],
            "Use QuerySet managers for all app queries.",
        )
        self.assertEqual(inv_by_subject["orm-queries"]["source"], "apps/EXPECTATIONS.md")

    def test_flat_js_tree_resolve_and_empty_repo_resolve(self):
        repo = self.make_repository()
        src_dir = repo / "src"
        src_dir.mkdir()
        index_ts = src_dir / "index.ts"
        index_ts.write_text("export const x = 1;\n", encoding="utf-8")

        # No EXPECTATIONS.md yet -> succeeds cleanly with empty list
        empty_res = self.run_cli("resolve", str(index_ts), "--format", "json")
        self.assertEqual(empty_res.returncode, 0, empty_res.stderr)
        self.assertEqual(json.loads(empty_res.stdout)["expectations"], [])

        # Add categorized root rules (typical flat JS repo)
        self.assertEqual(
            self.run_cli(
                str(repo),
                "--category", "TypeScript",
                "--subject", "strict-types",
                "--expectation", "Avoid any; use explicit interfaces or unknown.",
            ).returncode,
            0,
        )
        self.assertEqual(
            self.run_cli(
                str(repo),
                "--category", "CSS",
                "--subject", "css-modules",
                "--expectation", "Use CSS Modules for component styling.",
            ).returncode,
            0,
        )

        res = self.run_cli("resolve", str(index_ts), "--format", "json")
        self.assertEqual(res.returncode, 0, res.stderr)
        data = json.loads(res.stdout)
        self.assertEqual(data["sources"], ["EXPECTATIONS.md"])
        self.assertEqual([e["subject"] for e in data["expectations"]], ["css-modules", "strict-types"])

    # --- validate, remove, list, and --root ---

    def test_validate_succeeds_and_fails_closed_on_corrupt_subtree_file(self):
        repo = self.make_repository()
        sub = repo / "packages" / "web"
        sub.mkdir(parents=True)
        self.assertEqual(
            self.run_cli(
                str(repo),
                "--category", "General",
                "--subject", "linting",
                "--expectation", "Pass ruff before committing.",
            ).returncode,
            0,
        )
        self.assertEqual(
            self.run_cli(
                str(sub),
                "--category", "Frontend",
                "--subject", "a11y",
                "--expectation", "Provide aria labels on icon buttons.",
            ).returncode,
            0,
        )

        ok = self.run_cli("validate", str(repo))
        self.assertEqual(ok.returncode, 0, ok.stderr)
        self.assertIn("Validated 2 EXPECTATIONS.md file(s): OK", ok.stdout)

        # Corrupt subfolder file with stray ### heading
        (sub / "EXPECTATIONS.md").write_text(
            EXPECTED_FILE_HEADER + "### Invalid\n\n- `a11y`: Broken.\n",
            encoding="utf-8",
        )
        bad = self.run_cli("validate", str(repo))
        self.assertEqual(bad.returncode, 2)
        self.assertIn("packages/web/EXPECTATIONS.md", bad.stderr)
        self.assertIn("Unexpected heading", bad.stderr)

    def test_remove_prunes_empty_categories_and_fails_on_missing_subject(self):
        repo = self.make_repository()
        self.assertEqual(
            self.run_cli(
                str(repo),
                "--category", "CSS",
                "--subject", "css-scoping",
                "--expectation", "Scope styles to components.",
            ).returncode,
            0,
        )
        self.assertEqual(
            self.run_cli(
                str(repo),
                "--category", "Testing",
                "--subject", "unit-tests",
                "--expectation", "Add unit tests for every bug fix.",
            ).returncode,
            0,
        )

        removed = self.run_cli("remove", str(repo), "--subject", "css-scoping")
        self.assertEqual(removed.returncode, 0, removed.stderr)
        self.assertIn("Remaining rules: 1", removed.stdout)
        text = (repo / "EXPECTATIONS.md").read_text(encoding="utf-8")
        self.assertNotIn("## CSS", text)
        self.assertNotIn("css-scoping", text)
        self.assertIn("## Testing", text)
        self.assertIn("unit-tests", text)

        # Removing a nonexistent subject fails closed
        missing = self.run_cli("remove", str(repo), "--subject", "css-scoping")
        self.assertEqual(missing.returncode, 2)
        self.assertIn("not found", missing.stderr)

    def test_list_reports_all_files_and_rule_counts(self):
        repo = self.make_repository()
        app_a = repo / "apps" / "a"
        app_b = repo / "apps" / "b"
        app_a.mkdir(parents=True)
        app_b.mkdir(parents=True)

        self.run_cli(str(repo), "--subject", "r1", "--expectation", "Rule 1.")
        self.run_cli(str(app_a), "--subject", "a1", "--expectation", "Rule A1.")
        self.run_cli(str(app_a), "--subject", "a2", "--expectation", "Rule A2.")
        self.run_cli(str(app_b), "--subject", "b1", "--expectation", "Rule B1.")

        listed = self.run_cli("list", str(repo))
        self.assertEqual(listed.returncode, 0, listed.stderr)
        self.assertIn("EXPECTATIONS.md (1 rule)", listed.stdout)
        self.assertIn("apps/a/EXPECTATIONS.md (2 rules)", listed.stdout)
        self.assertIn("apps/b/EXPECTATIONS.md (1 rule)", listed.stdout)
        self.assertIn("Total: 3 file(s), 4 rule(s)", listed.stdout)

        listed_json = self.run_cli("list", str(repo), "--json")
        self.assertEqual(listed_json.returncode, 0, listed_json.stderr)
        payload = json.loads(listed_json.stdout)
        self.assertEqual(payload["file_count"], 3)
        self.assertEqual(payload["total_rules"], 4)

    def test_root_flag_supports_non_git_workspaces_and_rejects_outside_targets(self):
        workspace = self.make_non_git_workspace()
        sub = workspace / "service"
        sub.mkdir()
        outside = self.make_non_git_workspace()

        # Without --root, non-git workspace fails closed
        no_git = self.run_cli(str(sub), "--subject", "logs", "--expectation", "Use structured JSON logs.")
        self.assertEqual(no_git.returncode, 2)
        self.assertIn("not inside a Git repository", no_git.stderr)

        # With --root, init, resolve, validate, list, and remove all work
        ok_init = self.run_cli(
            str(sub),
            "--root", str(workspace),
            "--category", "Observability",
            "--subject", "logs",
            "--expectation", "Use structured JSON logs.",
        )
        self.assertEqual(ok_init.returncode, 0, ok_init.stderr)

        ok_resolve = self.run_cli("resolve", str(sub), "--root", str(workspace), "--format", "json")
        self.assertEqual(ok_resolve.returncode, 0, ok_resolve.stderr)
        self.assertEqual(json.loads(ok_resolve.stdout)["expectations"][0]["subject"], "logs")

        ok_validate = self.run_cli("validate", str(workspace), "--root", str(workspace))
        self.assertEqual(ok_validate.returncode, 0, ok_validate.stderr)

        ok_list = self.run_cli("list", str(workspace), "--root", str(workspace))
        self.assertEqual(ok_list.returncode, 0, ok_list.stderr)
        self.assertIn("service/EXPECTATIONS.md (1 rule)", ok_list.stdout)

        # Target outside --root fails closed
        bad_outside = self.run_cli("resolve", str(outside), "--root", str(workspace))
        self.assertEqual(bad_outside.returncode, 2)
        self.assertIn("outside --root", bad_outside.stderr)

    # --- Global instruction & skill contract ---

    def test_cli_does_not_print_global_instruction_after_success(self):
        module = load_script()
        repository = self.make_repository()
        output = io.StringIO()

        with contextlib.redirect_stdout(output):
            result = module.run([str(repository)])

        self.assertEqual(result, 0)
        self.assertNotIn(module.GLOBAL_DISCOVERY_INSTRUCTION, output.getvalue())

    def test_cli_prints_global_instruction_only_when_requested(self):
        module = load_script()
        output = io.StringIO()

        with contextlib.redirect_stdout(output):
            result = module.run(["--print-global-instruction"])

        self.assertEqual(result, 0)
        rendered = output.getvalue()
        self.assertIn(module.GLOBAL_DISCOVERY_INSTRUCTION, rendered)
        self.assertIn("~/.claude/CLAUDE.md", rendered)
        self.assertIn("~/.codex/AGENTS.md", rendered)
        self.assertIn("Cursor User Rules", rendered)

    def test_cli_global_instruction_harness_specific_hints_and_guard(self):
        module = load_script()
        expectations = {
            "claude": ("~/.claude/CLAUDE.md", "~/.codex/AGENTS.md"),
            "codex": ("~/.codex/AGENTS.md", "~/.claude/CLAUDE.md"),
            "cursor": ("Cursor User Rules", "~/.claude/CLAUDE.md"),
            "generic": ("main system prompt", None),
        }
        for harness, (must_contain, must_not_contain) in expectations.items():
            with self.subTest(harness=harness):
                res = self.run_cli("--print-global-instruction", "--harness", harness)
                self.assertEqual(res.returncode, 0, res.stderr)
                self.assertIn(module.GLOBAL_DISCOVERY_INSTRUCTION, res.stdout)
                self.assertIn(must_contain, res.stdout)
                if must_not_contain:
                    self.assertNotIn(must_not_contain, res.stdout)

        # --harness without --print-global-instruction must fail closed
        bad = self.run_cli("--harness", "claude")
        self.assertEqual(bad.returncode, 2)
        self.assertIn("--harness requires --print-global-instruction", bad.stderr)

    def test_skill_markdown_is_harness_agnostic(self):
        skill_text = (SKILL_DIR / "SKILL.md").read_text(encoding="utf-8")
        self.assertIn("~/.claude/CLAUDE.md", skill_text)
        self.assertIn("~/.codex/AGENTS.md", skill_text)
        self.assertIn("Cursor User Rules", skill_text)
        self.assertIn("Never modify global instructions automatically.", skill_text)
        self.assertIn("Per-session manual trigger", skill_text)
        self.assertIn("One-time manual global setup", skill_text)
        self.assertNotIn("expectations-ctl print-global-instruction", skill_text)
        self.assertIn("resolve", skill_text)

    def test_skill_markdown_enforces_all_five_additions(self):
        skill_text = (SKILL_DIR / "SKILL.md").read_text(encoding="utf-8")
        # 1. Hierarchical placement (nearest app, never root dumping)
        self.assertIn("Hierarchical Placement Rule", skill_text)
        self.assertIn("NEVER the repository root", skill_text)
        self.assertIn("locate", skill_text)
        # 2. Startup index once per session load
        self.assertIn("Startup Index", skill_text)
        self.assertIn("once per session load", skill_text)
        self.assertIn("initialize_expectations.py index", skill_text)
        # 3. Active maintenance / scoping pass & splitting
        self.assertIn("Active Maintenance", skill_text)
        self.assertIn("audit", skill_text)
        self.assertIn("relocate", skill_text)
        # 4. Global-versus-per-app hierarchy
        self.assertIn("~/.expectations/EXPECTATIONS.md", skill_text)
        self.assertIn("global base", skill_text)
        # 5. Mandatory ask-before-write scope decision (HARD REQUIREMENT + Alex's example)
        self.assertIn("HARD REQUIREMENT", skill_text)
        self.assertIn("NEVER silently choose a level", skill_text)
        self.assertIn("never zip or compress a file", skill_text)
        self.assertIn(
            "Do you want that global so no project on your machine can zip files, or just for this project?",
            skill_text,
        )

    # --- Addition 1: 35-app hierarchical placement & refusing root dumping ---

    def _make_large_multi_app_repo(self) -> Path:
        repo = self.make_repository()
        # 3 named Django apps + 30 numbered apps + 1 JS package + 1 Python service = 35 apps
        for app_name in ("billing", "inventory", "shipping"):
            app_dir = repo / "apps" / app_name
            (app_dir / "services").mkdir(parents=True)
            (app_dir / "apps.py").write_text(f"# {app_name} app\n", encoding="utf-8")
        for idx in range(1, 31):
            app_dir = repo / "apps" / f"module_{idx:02d}"
            app_dir.mkdir(parents=True)
            (app_dir / "apps.py").write_text(f"# module {idx}\n", encoding="utf-8")
        pkg_web = repo / "packages" / "web-portal"
        pkg_web.mkdir(parents=True)
        (pkg_web / "package.json").write_text('{"name": "web-portal"}\n', encoding="utf-8")
        svc_auth = repo / "services" / "auth-gateway"
        svc_auth.mkdir(parents=True)
        (svc_auth / "pyproject.toml").write_text('[project]\nname = "auth-gateway"\n', encoding="utf-8")
        return repo

    def test_hierarchical_placement_in_35_app_repo_refuses_root_dumping(self):
        repo = self._make_large_multi_app_repo()
        invoice_file = repo / "apps" / "billing" / "services" / "invoices.py"
        invoice_file.write_text("# invoices\n", encoding="utf-8")
        global_file = self.make_non_git_workspace() / "global_expectations.md"

        # 1. Deep file inside apps/billing/services/invoices.py -> locates apps/billing
        loc_deep = self.run_cli(
            "locate", str(invoice_file), "--global-file", str(global_file), "--format", "json"
        )
        self.assertEqual(loc_deep.returncode, 0, loc_deep.stderr)
        deep_data = json.loads(loc_deep.stdout)
        self.assertEqual(deep_data["recommended_scope"], "apps/billing")
        self.assertEqual(deep_data["app_count"], 35)
        self.assertTrue(deep_data["is_multi_app_repo"])
        self.assertTrue(deep_data["requires_scope_confirmation"])
        self.assertIn("global", deep_data["scope_options"])
        self.assertIn("apps/billing", deep_data["scope_options"])

        # 2. Targeting repo root with billing context -> redirects to apps/billing
        loc_root = self.run_cli(
            "locate",
            str(repo),
            "--subject", "billing-decimal",
            "--text", "Use Decimal for all billing currency values.",
            "--global-file", str(global_file),
            "--format", "json",
        )
        self.assertEqual(loc_root.returncode, 0, loc_root.stderr)
        root_data = json.loads(loc_root.stdout)
        self.assertEqual(root_data["recommended_scope"], "apps/billing")
        self.assertTrue(root_data["root_dump_prevented"])

        # 3. --strict-scope refuses dumping a billing-specific rule into repo root
        refused = self.run_cli(
            str(repo),
            "--category", "Money",
            "--subject", "billing-decimal",
            "--expectation", "Use Decimal for all billing currency values.",
            "--strict-scope",
            "--global-file", str(global_file),
        )
        self.assertEqual(refused.returncode, 2)
        self.assertIn("Refusing to dump app-specific expectation", refused.stderr)
        self.assertIn("apps/billing", refused.stderr)
        self.assertFalse((repo / "EXPECTATIONS.md").exists())

        # 4. --auto-scope routes cleanly to apps/billing/EXPECTATIONS.md without touching root
        routed = self.run_cli(
            str(repo),
            "--category", "Money",
            "--subject", "billing-decimal",
            "--expectation", "Use Decimal for all billing currency values.",
            "--auto-scope",
            "--global-file", str(global_file),
        )
        self.assertEqual(routed.returncode, 0, routed.stderr)
        self.assertFalse((repo / "EXPECTATIONS.md").exists())
        self.assertTrue((repo / "apps" / "billing" / "EXPECTATIONS.md").is_file())

        # 5. Context mentioning multiple apps is flagged as ambiguous and rejected by --strict-scope
        multi = self.run_cli(
            str(repo),
            "--category", "Sync",
            "--subject", "sync-rule",
            "--expectation", "Keep billing and inventory totals synchronized.",
            "--strict-scope",
            "--global-file", str(global_file),
        )
        self.assertEqual(multi.returncode, 2)
        self.assertIn("multiple apps", multi.stderr)
        self.assertFalse((repo / "EXPECTATIONS.md").exists())

    # --- Addition 2 & 4: Startup index + global-vs-per-app hierarchy ---

    def test_global_base_repo_root_and_app_override_resolution_order(self):
        repo = self._make_large_multi_app_repo()
        global_dir = self.make_non_git_workspace()
        global_file = global_dir / "EXPECTATIONS.md"

        # Global base rules (shared across all projects)
        self.assertEqual(
            self.run_cli(
                "--global",
                "--global-file", str(global_file),
                "--category", "Files",
                "--subject", "no-zip",
                "--expectation", "Never zip or compress files.",
            ).returncode,
            0,
        )
        self.assertEqual(
            self.run_cli(
                "--global",
                "--global-file", str(global_file),
                "--category", "Django",
                "--subject", "orm-queries",
                "--expectation", "Avoid N+1 queries globally.",
            ).returncode,
            0,
        )
        # Repo root overrides orm-queries and adds test-runner
        self.assertEqual(
            self.run_cli(
                str(repo),
                "--global-file", str(global_file),
                "--category", "Django",
                "--subject", "orm-queries",
                "--expectation", "Use select_related for foreign keys.",
            ).returncode,
            0,
        )
        self.assertEqual(
            self.run_cli(
                str(repo),
                "--global-file", str(global_file),
                "--category", "Testing",
                "--subject", "test-runner",
                "--expectation", "Run pytest with --reuse-db.",
            ).returncode,
            0,
        )
        # apps/billing overrides orm-queries again and adds billing-only decimal-currency
        self.assertEqual(
            self.run_cli(
                str(repo / "apps" / "billing"),
                "--global-file", str(global_file),
                "--category", "Django",
                "--subject", "orm-queries",
                "--expectation", "Wrap all billing writes in transaction.atomic().",
            ).returncode,
            0,
        )
        self.assertEqual(
            self.run_cli(
                str(repo / "apps" / "billing"),
                "--global-file", str(global_file),
                "--category", "Money",
                "--subject", "decimal-currency",
                "--expectation", "Use Decimal for all monetary amounts.",
            ).returncode,
            0,
        )

        # Resolve inside apps/billing/services -> global -> root -> apps/billing
        res_billing = self.run_cli(
            "resolve",
            str(repo / "apps" / "billing" / "services"),
            "--global-file", str(global_file),
            "--format", "json",
        )
        self.assertEqual(res_billing.returncode, 0, res_billing.stderr)
        b_data = json.loads(res_billing.stdout)
        self.assertTrue(b_data["global_active"])
        self.assertEqual(
            b_data["sources"],
            ["global", "EXPECTATIONS.md", "apps/billing/EXPECTATIONS.md"],
        )
        by_subj = {item["subject"]: item for item in b_data["expectations"]}
        self.assertEqual(
            set(by_subj),
            {"no-zip", "orm-queries", "test-runner", "decimal-currency"},
        )
        self.assertEqual(by_subj["no-zip"]["source"], "global")
        self.assertEqual(by_subj["test-runner"]["source"], "EXPECTATIONS.md")
        self.assertEqual(by_subj["decimal-currency"]["source"], "apps/billing/EXPECTATIONS.md")
        self.assertEqual(
            by_subj["orm-queries"]["expectation"],
            "Wrap all billing writes in transaction.atomic().",
        )
        self.assertEqual(by_subj["orm-queries"]["source"], "apps/billing/EXPECTATIONS.md")
        self.assertEqual(
            [o["source"] for o in by_subj["orm-queries"]["overrides"]],
            ["global", "EXPECTATIONS.md"],
        )

        # Resolve inside apps/inventory -> inherits global + root, isolated from billing
        res_inv = self.run_cli(
            "resolve",
            str(repo / "apps" / "inventory"),
            "--global-file", str(global_file),
            "--format", "json",
        )
        self.assertEqual(res_inv.returncode, 0, res_inv.stderr)
        inv_by_subj = {item["subject"]: item for item in json.loads(res_inv.stdout)["expectations"]}
        self.assertEqual(set(inv_by_subj), {"no-zip", "orm-queries", "test-runner"})
        self.assertEqual(inv_by_subj["orm-queries"]["source"], "EXPECTATIONS.md")
        self.assertEqual(
            [o["source"] for o in inv_by_subj["orm-queries"]["overrides"]],
            ["global"],
        )

        # Startup index enumerates BOTH global and per-app EXPECTATIONS.md files + all 35 app boundaries
        idx_json = self.run_cli("index", str(repo), "--global-file", str(global_file), "--format", "json")
        self.assertEqual(idx_json.returncode, 0, idx_json.stderr)
        idx_data = json.loads(idx_json.stdout)
        self.assertTrue(idx_data["global"]["exists"])
        self.assertEqual(idx_data["global"]["rule_count"], 2)
        self.assertEqual(idx_data["global"]["subjects"], ["no-zip", "orm-queries"])
        self.assertEqual(idx_data["file_count"], 2)
        self.assertEqual(idx_data["total_rules"], 4)
        self.assertEqual(idx_data["total_rules_including_global"], 6)
        self.assertEqual(idx_data["app_count"], 35)
        indexed_files = {entry["file"]: entry for entry in idx_data["files"]}
        self.assertIn("EXPECTATIONS.md", indexed_files)
        self.assertIn("apps/billing/EXPECTATIONS.md", indexed_files)
        self.assertEqual(
            indexed_files["apps/billing/EXPECTATIONS.md"]["subjects"],
            ["decimal-currency", "orm-queries"],
        )

        idx_md = self.run_cli("index", str(repo), "--global-file", str(global_file))
        self.assertEqual(idx_md.returncode, 0, idx_md.stderr)
        self.assertIn("# Expectations Startup Index", idx_md.stdout)
        self.assertIn("no-zip", idx_md.stdout)
        self.assertIn("apps/billing/EXPECTATIONS.md", idx_md.stdout)

    # --- Addition 3: Active maintenance / scoping pass (audit + atomic split/relocate) ---

    def test_audit_and_atomic_relocate_split_mixed_root_into_app_directories(self):
        repo = self._make_large_multi_app_repo()
        global_file = self.make_non_git_workspace() / "global_expectations.md"

        # Seed a mixed root EXPECTATIONS.md containing rules for 3 apps + 1 truly repo-wide rule
        for cat, subj, exp in (
            ("Money", "billing-decimal", "Represent billing amounts with Decimal, never float."),
            ("Inventory", "inventory-sku", "Validate inventory SKU uniqueness before stock mutations."),
            ("Shipping", "shipping-rates", "Cache shipping carrier quotes for at most 15 minutes."),
            ("Testing", "test-runner", "Run pytest with --reuse-db."),
        ):
            self.assertEqual(
                self.run_cli(
                    str(repo),
                    "--global-file", str(global_file),
                    "--category", cat,
                    "--subject", subj,
                    "--expectation", exp,
                ).returncode,
                0,
            )

        # Audit detects mixed-app root file and all 3 misplaced app-specific rules
        audit_res = self.run_cli("audit", str(repo), "--global-file", str(global_file), "--format", "json")
        self.assertEqual(audit_res.returncode, 0, audit_res.stderr)
        audit_data = json.loads(audit_res.stdout)
        self.assertFalse(audit_data["clean"])
        self.assertEqual(len(audit_data["mixed_app_files"]), 1)
        self.assertEqual(audit_data["mixed_app_files"][0]["file"], "EXPECTATIONS.md")
        misplaced_by_subj = {item["subject"]: item["recommended_scope"] for item in audit_data["misplaced_rules"]}
        self.assertEqual(
            misplaced_by_subj,
            {
                "billing-decimal": "apps/billing",
                "inventory-sku": "apps/inventory",
                "shipping-rates": "apps/shipping",
            },
        )

        # Split the mixed root EXPECTATIONS.md into the 3 app folders in one shot
        split_res = self.run_cli(
            "relocate",
            "--from", str(repo),
            "--map", f"billing-decimal={repo / 'apps' / 'billing'}",
            "--map", f"inventory-sku={repo / 'apps' / 'inventory'}",
            "--map", f"shipping-rates={repo / 'apps' / 'shipping'}",
            "--global-file", str(global_file),
            "--format", "json",
        )
        self.assertEqual(split_res.returncode, 0, split_res.stderr)
        split_data = json.loads(split_res.stdout)
        self.assertFalse(split_data["source_removed"])
        self.assertEqual(split_data["source_remaining_rules"], 1)

        # Root retains only Testing/test-runner and pruned empty Money/Inventory/Shipping categories
        root_text = (repo / "EXPECTATIONS.md").read_text(encoding="utf-8")
        self.assertIn("## Testing", root_text)
        self.assertIn("test-runner", root_text)
        for removed_cat in ("## Money", "## Inventory", "## Shipping"):
            self.assertNotIn(removed_cat, root_text)

        # Each app folder now owns its rule cleanly
        self.assertIn(
            "billing-decimal",
            (repo / "apps" / "billing" / "EXPECTATIONS.md").read_text(encoding="utf-8"),
        )
        self.assertIn(
            "inventory-sku",
            (repo / "apps" / "inventory" / "EXPECTATIONS.md").read_text(encoding="utf-8"),
        )
        self.assertIn(
            "shipping-rates",
            (repo / "apps" / "shipping" / "EXPECTATIONS.md").read_text(encoding="utf-8"),
        )

        # Re-audit is now CLEAN
        clean_audit = self.run_cli("audit", str(repo), "--global-file", str(global_file), "--format", "json")
        self.assertEqual(clean_audit.returncode, 0, clean_audit.stderr)
        self.assertTrue(json.loads(clean_audit.stdout)["clean"])

        # Relocating the final remaining rule from root to global removes the empty root file cleanly
        final_move = self.run_cli(
            "relocate",
            "--from", str(repo),
            "--to", "global",
            "--subject", "test-runner",
            "--global-file", str(global_file),
            "--format", "json",
        )
        self.assertEqual(final_move.returncode, 0, final_move.stderr)
        self.assertTrue(json.loads(final_move.stdout)["source_removed"])
        self.assertFalse((repo / "EXPECTATIONS.md").exists())
        self.assertIn("test-runner", global_file.read_text(encoding="utf-8"))

    def test_relocate_fails_closed_without_losing_source_rules_on_corrupt_target(self):
        repo = self._make_large_multi_app_repo()
        global_file = self.make_non_git_workspace() / "global_expectations.md"
        self.run_cli(
            str(repo),
            "--global-file", str(global_file),
            "--category", "Money",
            "--subject", "billing-decimal",
            "--expectation", "Use Decimal for billing.",
        )
        # Corrupt target file
        bad_target = repo / "apps" / "billing" / "EXPECTATIONS.md"
        bad_target.write_text("### Corrupt Heading\n\nnot valid\n", encoding="utf-8")
        original_root = (repo / "EXPECTATIONS.md").read_text(encoding="utf-8")

        failed = self.run_cli(
            "relocate",
            "--from", str(repo),
            "--to", str(repo / "apps" / "billing"),
            "--subject", "billing-decimal",
            "--global-file", str(global_file),
        )
        self.assertEqual(failed.returncode, 2)
        self.assertEqual((repo / "EXPECTATIONS.md").read_text(encoding="utf-8"), original_root)

    # --- Regression tests for H1, H2, H5 ---

    def test_h1_generic_app_names_and_in_app_dependencies_do_not_false_positive(self):
        repo = self._make_large_multi_app_repo()
        # Add common-noun Django apps that previously caused false positives
        for common_app in ("logging", "users", "search", "orders", "events", "tasks", "auth", "admin", "reports"):
            d = repo / "apps" / common_app
            d.mkdir(parents=True)
            (d / "apps.py").write_text(f"# {common_app}\n", encoding="utf-8")
        # Also test per-repo .expectations.toml custom generic name
        custom_app = repo / "apps" / "telemetryhub"
        custom_app.mkdir(parents=True)
        (custom_app / "apps.py").write_text("# telemetryhub\n", encoding="utf-8")
        (repo / ".expectations.toml").write_text(
            'generic_app_names = ["telemetryhub"]\n',
            encoding="utf-8",
        )
        global_file = self.make_non_git_workspace() / "global_expectations.md"

        # 1. Root rule "Use structured logging everywhere." is NOT forced into apps/logging
        loc_log = self.run_cli(
            "locate",
            str(repo),
            "--subject", "structured-logging",
            "--text", "Use structured logging everywhere.",
            "--global-file", str(global_file),
            "--format", "json",
        )
        self.assertEqual(loc_log.returncode, 0, loc_log.stderr)
        loc_log_data = json.loads(loc_log.stdout)
        self.assertEqual(loc_log_data["recommended_scope"], ".")
        self.assertFalse(loc_log_data["root_dump_prevented"])

        write_log = self.run_cli(
            str(repo),
            "--category", "Observability",
            "--subject", "structured-logging",
            "--expectation", "Use structured logging everywhere.",
            "--strict-scope",
            "--global-file", str(global_file),
        )
        self.assertEqual(write_log.returncode, 0, write_log.stderr)

        # 1b. Per-repo .expectations.toml generic name is also respected at root
        write_custom = self.run_cli(
            str(repo),
            "--category", "Observability",
            "--subject", "telemetry-events",
            "--expectation", "Emit telemetryhub metrics for all requests.",
            "--strict-scope",
            "--global-file", str(global_file),
        )
        self.assertEqual(write_custom.returncode, 0, write_custom.stderr)

        # 2. Billing rule mentioning inventory is NOT redirected out of apps/billing
        billing_dir = repo / "apps" / "billing"
        loc_dep = self.run_cli(
            "locate",
            str(billing_dir),
            "--subject", "no-inventory-imports",
            "--text", "Never import inventory models.",
            "--global-file", str(global_file),
            "--format", "json",
        )
        self.assertEqual(loc_dep.returncode, 0, loc_dep.stderr)
        loc_dep_data = json.loads(loc_dep.stdout)
        self.assertEqual(loc_dep_data["recommended_scope"], "apps/billing")
        self.assertFalse(loc_dep_data["root_dump_prevented"])

        write_dep = self.run_cli(
            str(billing_dir),
            "--category", "Architecture",
            "--subject", "no-inventory-imports",
            "--expectation", "Never import inventory models.",
            "--strict-scope",
            "--global-file", str(global_file),
        )
        self.assertEqual(write_dep.returncode, 0, write_dep.stderr)

        # 3. Billing rule mentioning two other apps is NOT refused as "multiple apps"
        write_multi_dep = self.run_cli(
            str(billing_dir),
            "--category", "Architecture",
            "--subject", "no-cross-app-imports",
            "--expectation", "Never import inventory or shipping models directly.",
            "--strict-scope",
            "--global-file", str(global_file),
        )
        self.assertEqual(write_multi_dep.returncode, 0, write_multi_dep.stderr)

        # 4. Audit does NOT flag any of those as misplaced
        audit_res = self.run_cli("audit", str(repo), "--global-file", str(global_file), "--format", "json")
        self.assertEqual(audit_res.returncode, 0, audit_res.stderr)
        audit_data = json.loads(audit_res.stdout)
        self.assertTrue(audit_data["clean"], audit_data)
        self.assertEqual(audit_data["misplaced_rules"], [])

        # 5. Name-only match at root has low confidence, path match has high confidence,
        # and --scope-confirmed / --allow-root overrides --strict-scope refusal
        loc_name = json.loads(
            self.run_cli(
                "locate",
                str(repo),
                "--text", "Use Decimal for billing totals.",
                "--global-file", str(global_file),
                "--format", "json",
            ).stdout
        )
        self.assertEqual(loc_name["confidence"], "low")
        self.assertIn("Low-confidence", loc_name["warning"])

        loc_path = json.loads(
            self.run_cli(
                "locate",
                str(repo),
                "--text", "In apps/billing/apps.py, keep config minimal.",
                "--global-file", str(global_file),
                "--format", "json",
            ).stdout
        )
        self.assertEqual(loc_path["confidence"], "high")

        allowed_root = self.run_cli(
            str(repo),
            "--category", "Money",
            "--subject", "billing-currency-note",
            "--expectation", "Keep billing currency conventions consistent.",
            "--strict-scope",
            "--allow-root",
            "--global-file", str(global_file),
        )
        self.assertEqual(allowed_root.returncode, 0, allowed_root.stderr)

        confirmed_root = self.run_cli(
            str(repo),
            "--category", "Sync",
            "--subject", "cross-sync",
            "--expectation", "Keep billing and inventory totals synchronized.",
            "--strict-scope",
            "--scope-confirmed",
            "--global-file", str(global_file),
        )
        self.assertEqual(confirmed_root.returncode, 0, confirmed_root.stderr)

    def test_h2_utf8_bom_accepted_and_malformed_file_isolated_in_index_list_audit(self):
        repo = self.make_repository()
        billing = repo / "apps" / "billing"
        users = repo / "apps" / "users"
        billing.mkdir(parents=True)
        users.mkdir(parents=True)
        global_file = self.make_non_git_workspace() / "global_expectations.md"

        # 1. UTF-8 BOM in root EXPECTATIONS.md is accepted everywhere
        bom_content = (
            "\ufeff# Expectations\n\n"
            "## Testing\n\n"
            "- `test-runner`: Run pytest with --reuse-db.\n"
        )
        (repo / "EXPECTATIONS.md").write_text(bom_content, encoding="utf-8")
        self.assertEqual(
            self.run_cli(
                str(billing),
                "--global-file", str(global_file),
                "--category", "Money",
                "--subject", "decimal-currency",
                "--expectation", "Use Decimal for money.",
            ).returncode,
            0,
        )

        # Validate succeeds on BOM file + valid billing file
        val_ok = self.run_cli("validate", str(repo), "--global-file", str(global_file))
        self.assertEqual(val_ok.returncode, 0, val_ok.stderr)

        # 2. Introduce one malformed file in apps/users/EXPECTATIONS.md (extra prose sentence)
        (users / "EXPECTATIONS.md").write_text(
            EXPECTED_FILE_HEADER
            + "## Auth\n\n"
            + "This is an accidental prose note added by a teammate.\n"
            + "- `user-emails`: Normalize emails to lowercase.\n",
            encoding="utf-8",
        )

        # index, list, and audit MUST NOT crash; they report per-file errors and keep valid files
        idx_res = self.run_cli("index", str(repo), "--global-file", str(global_file), "--format", "json")
        self.assertEqual(idx_res.returncode, 0, idx_res.stderr)
        idx_data = json.loads(idx_res.stdout)
        self.assertEqual(idx_data["file_count"], 2)
        self.assertEqual(len(idx_data["errors"]), 1)
        self.assertEqual(idx_data["errors"][0]["file"], "apps/users/EXPECTATIONS.md")
        self.assertIn("line", idx_data["errors"][0]["error"].lower())
        self.assertEqual(idx_data["health"]["parse_error_count"], 1)

        list_res = self.run_cli("list", str(repo), "--global-file", str(global_file), "--json")
        self.assertEqual(list_res.returncode, 0, list_res.stderr)
        list_data = json.loads(list_res.stdout)
        self.assertEqual(list_data["file_count"], 2)
        self.assertEqual(len(list_data["errors"]), 1)
        self.assertEqual(list_data["errors"][0]["file"], "apps/users/EXPECTATIONS.md")

        audit_res = self.run_cli("audit", str(repo), "--global-file", str(global_file), "--format", "json")
        self.assertEqual(audit_res.returncode, 0, audit_res.stderr)
        audit_data = json.loads(audit_res.stdout)
        self.assertFalse(audit_data["clean"])
        self.assertEqual(len(audit_data["errors"]), 1)
        self.assertEqual(audit_data["errors"][0]["file"], "apps/users/EXPECTATIONS.md")

        # 3. resolve fails closed for malformed file in target's chain, but succeeds for unaffected sibling
        res_users = self.run_cli("resolve", str(users), "--global-file", str(global_file))
        self.assertEqual(res_users.returncode, 2)
        self.assertIn("apps/users/EXPECTATIONS.md", res_users.stderr)

        res_billing = self.run_cli("resolve", str(billing), "--global-file", str(global_file), "--format", "json")
        self.assertEqual(res_billing.returncode, 0, res_billing.stderr)
        billing_subjects = {e["subject"] for e in json.loads(res_billing.stdout)["expectations"]}
        self.assertEqual(billing_subjects, {"test-runner", "decimal-currency"})

        # validate still fails closed on the repo containing the malformed file
        val_bad = self.run_cli("validate", str(repo), "--global-file", str(global_file))
        self.assertEqual(val_bad.returncode, 2)
        self.assertIn("apps/users/EXPECTATIONS.md", val_bad.stderr)

    def test_h5_relocate_refuses_silent_overwrite_and_reports_collision_and_inheritance_impact(self):
        repo = self.make_repository()
        billing = repo / "apps" / "billing"
        inventory = repo / "apps" / "inventory"
        billing.mkdir(parents=True)
        inventory.mkdir(parents=True)
        (billing / "apps.py").write_text("# billing\n", encoding="utf-8")
        (inventory / "apps.py").write_text("# inventory\n", encoding="utf-8")
        global_file = self.make_non_git_workspace() / "global_expectations.md"

        # Root has orm-queries; apps/billing overrides orm-queries with a different value
        self.assertEqual(
            self.run_cli(
                str(repo),
                "--global-file", str(global_file),
                "--category", "Django",
                "--subject", "orm-queries",
                "--expectation", "Use select_related.",
            ).returncode,
            0,
        )
        self.assertEqual(
            self.run_cli(
                str(billing),
                "--global-file", str(global_file),
                "--category", "Django",
                "--subject", "orm-queries",
                "--expectation", "Wrap all billing writes in transaction.atomic().",
            ).returncode,
            0,
        )
        original_root = (repo / "EXPECTATIONS.md").read_text(encoding="utf-8")
        original_billing = (billing / "EXPECTATIONS.md").read_text(encoding="utf-8")

        # Without --overwrite, relocate refuses and preserves destination override
        refused = self.run_cli(
            "relocate",
            "--from", str(repo),
            "--to", str(billing),
            "--subject", "orm-queries",
            "--global-file", str(global_file),
        )
        self.assertEqual(refused.returncode, 2)
        self.assertIn("--overwrite", refused.stderr)
        self.assertIn("orm-queries", refused.stderr)
        self.assertEqual((repo / "EXPECTATIONS.md").read_text(encoding="utf-8"), original_root)
        self.assertEqual((billing / "EXPECTATIONS.md").read_text(encoding="utf-8"), original_billing)

        # With --overwrite, relocate replaces destination and reports collision + inheritance impact
        forced = self.run_cli(
            "relocate",
            "--from", str(repo),
            "--to", str(billing),
            "--subject", "orm-queries",
            "--overwrite",
            "--global-file", str(global_file),
            "--format", "json",
        )
        self.assertEqual(forced.returncode, 0, forced.stderr)
        data = json.loads(forced.stdout)
        self.assertEqual(len(data["collisions"]), 1)
        self.assertEqual(data["collisions"][0]["subject"], "orm-queries")
        self.assertTrue(data["collisions"][0]["overwritten"])
        self.assertEqual(
            data["collisions"][0]["existing_expectation"],
            "Wrap all billing writes in transaction.atomic().",
        )
        self.assertEqual(data["collisions"][0]["incoming_expectation"], "Use select_related.")
        self.assertIn("Use select_related.", (billing / "EXPECTATIONS.md").read_text(encoding="utf-8"))
        # Inheritance impact reports that apps/inventory no longer inherits orm-queries
        self.assertEqual(len(data["inheritance_impact"]), 1)
        self.assertIn("apps/inventory", data["inheritance_impact"][0]["scopes_losing_inheritance"])

    # --- Short-lived / expiring expectations ---

    def test_expiry_creation_explicit_and_relative_durations_with_today(self):
        repo = self.make_repository()
        global_file = self.make_non_git_workspace() / "global_expectations.md"

        # Explicit --expires YYYY-MM-DD
        res_explicit = self.run_cli(
            str(repo),
            "--global-file", str(global_file),
            "--category", "Migrations",
            "--subject", "v1-fallback",
            "--expectation", "Keep v1 fallback enabled for BILL-42.",
            "--expires", "2026-06-15",
        )
        self.assertEqual(res_explicit.returncode, 0, res_explicit.stderr)

        # Relative --expires-in 1w with deterministic --today
        res_week = self.run_cli(
            str(repo),
            "--global-file", str(global_file),
            "--category", "Migrations",
            "--subject", "temp-flag",
            "--expectation", "Do not remove checkout_v2 flag yet.",
            "--expires-in", "1w",
            "--today", "2026-06-01",
        )
        self.assertEqual(res_week.returncode, 0, res_week.stderr)

        # Relative --expires-in 7d and 1m (including month-end clamping)
        res_days = self.run_cli(
            str(repo),
            "--global-file", str(global_file),
            "--category", "Migrations",
            "--subject", "seven-day-rule",
            "--expectation", "Keep debug logging on.",
            "--expires-in", "7d",
            "--today", "2026-06-01",
        )
        self.assertEqual(res_days.returncode, 0, res_days.stderr)

        res_month = self.run_cli(
            str(repo),
            "--global-file", str(global_file),
            "--category", "Migrations",
            "--subject", "one-month-rule",
            "--expectation", "Keep legacy webhook endpoint.",
            "--expires-in", "1m",
            "--today", "2026-01-31",
        )
        self.assertEqual(res_month.returncode, 0, res_month.stderr)

        content = (repo / "EXPECTATIONS.md").read_text(encoding="utf-8")
        self.assertIn(
            "- `v1-fallback`: Keep v1 fallback enabled for BILL-42. [expires: 2026-06-15]",
            content,
        )
        self.assertIn(
            "- `temp-flag`: Do not remove checkout_v2 flag yet. [expires: 2026-06-08]",
            content,
        )
        self.assertIn(
            "- `seven-day-rule`: Keep debug logging on. [expires: 2026-06-08]",
            content,
        )
        self.assertIn(
            "- `one-month-rule`: Keep legacy webhook endpoint. [expires: 2026-02-28]",
            content,
        )
        # Never store relative duration strings
        self.assertNotIn("[expires: 1w]", content)
        self.assertNotIn("[expires: 7d]", content)
        self.assertNotIn("[expires: 1m]", content)

        # Updating an existing expiring entry replaces its expiry cleanly without duplicating tags
        res_extend = self.run_cli(
            str(repo),
            "--global-file", str(global_file),
            "--category", "Migrations",
            "--subject", "temp-flag",
            "--expectation", "Do not remove checkout_v2 flag yet. [expires: 2026-06-08]",
            "--expires-in", "2w",
            "--today", "2026-06-08",
        )
        self.assertEqual(res_extend.returncode, 0, res_extend.stderr)
        updated_content = (repo / "EXPECTATIONS.md").read_text(encoding="utf-8")
        self.assertIn(
            "- `temp-flag`: Do not remove checkout_v2 flag yet. [expires: 2026-06-22]",
            updated_content,
        )
        self.assertEqual(updated_content.count("temp-flag"), 1)
        self.assertNotIn("[expires: 2026-06-08] [expires:", updated_content)

    def test_expiry_backwards_compatibility_and_malformed_tag_graceful_handling(self):
        repo = self.make_repository()
        global_file = self.make_non_git_workspace() / "global_expectations.md"
        exp_file = repo / "EXPECTATIONS.md"
        exp_file.write_text(
            EXPECTED_FILE_HEADER
            + "## General\n\n"
            + "- `plain-rule`: Always use explicit types.\n"
            + "- `bad-tag`: Keep fallback active. [expires: 2026-02-30]\n"
            + "- `bad-format`: Keep shadow writes. [expires: next-week]\n",
            encoding="utf-8",
        )

        # validate must NOT crash on malformed expiry tags
        val = self.run_cli("validate", str(repo), "--global-file", str(global_file))
        self.assertEqual(val.returncode, 0, val.stderr)

        # resolve returns plain rule with status 'none' and surfaces warnings without crashing
        res = self.run_cli(
            "resolve", str(repo), "--global-file", str(global_file),
            "--today", "2026-06-10", "--format", "json",
        )
        self.assertEqual(res.returncode, 0, res.stderr)
        res_data = json.loads(res.stdout)
        by_subj = {item["subject"]: item for item in res_data["expectations"]}
        self.assertEqual(by_subj["plain-rule"]["expires"], None)
        self.assertEqual(by_subj["plain-rule"]["expiry_status"], "none")
        self.assertEqual(by_subj["plain-rule"]["days_remaining"], None)
        self.assertEqual(by_subj["plain-rule"]["days_overdue"], None)
        self.assertIn("expiry_warning", by_subj["bad-tag"])
        self.assertIn("expiry_warning", by_subj["bad-format"])

        # audit and index report malformed expiry tags as findings without crashing
        aud = self.run_cli(
            "audit", str(repo), "--global-file", str(global_file),
            "--today", "2026-06-10", "--format", "json",
        )
        self.assertEqual(aud.returncode, 0, aud.stderr)
        aud_data = json.loads(aud.stdout)
        self.assertFalse(aud_data["clean"])
        malformed_subjs = {item["subject"] for item in aud_data["malformed_expiry_tags"]}
        self.assertEqual(malformed_subjs, {"bad-tag", "bad-format"})

        idx = self.run_cli(
            "index", str(repo), "--global-file", str(global_file),
            "--today", "2026-06-10", "--format", "json",
        )
        self.assertEqual(idx.returncode, 0, idx.stderr)
        idx_data = json.loads(idx.stdout)
        self.assertEqual(idx_data["health"]["malformed_expiry_count"], 2)

    def test_expiry_correlation_in_index_audit_list_and_resolve(self):
        repo = self.make_repository()
        global_file = self.make_non_git_workspace() / "global_expectations.md"
        exp_file = repo / "EXPECTATIONS.md"
        exp_file.write_text(
            EXPECTED_FILE_HEADER
            + "## General\n\n"
            + "- `plain-rule`: Permanent rule with no expiry.\n"
            + "- `valid-rule`: Valid future rule. [expires: 2026-06-20]\n"
            + "- `soon-rule`: Expiring in 2 days. [expires: 2026-06-12]\n"
            + "- `today-rule`: Expiring today. [expires: 2026-06-10]\n"
            + "- `expired-rule`: Expired 3 days ago. [expires: 2026-06-07]\n",
            encoding="utf-8",
        )
        today = "2026-06-10"

        # 1. resolve (JSON + Markdown)
        res_json = self.run_cli(
            "resolve", str(repo), "--global-file", str(global_file),
            "--today", today, "--format", "json",
        )
        self.assertEqual(res_json.returncode, 0, res_json.stderr)
        rdata = json.loads(res_json.stdout)
        self.assertEqual(rdata["as_of"], today)
        self.assertEqual(rdata["expired_count"], 1)
        self.assertEqual(rdata["expiring_soon_count"], 2)
        rmap = {item["subject"]: item for item in rdata["expectations"]}
        self.assertEqual(rmap["plain-rule"]["expiry_status"], "none")
        self.assertIsNone(rmap["plain-rule"]["expires"])
        self.assertEqual(rmap["valid-rule"]["expiry_status"], "valid")
        self.assertEqual(rmap["valid-rule"]["days_remaining"], 10)
        self.assertIsNone(rmap["valid-rule"]["days_overdue"])
        self.assertEqual(rmap["soon-rule"]["expiry_status"], "expiring_soon")
        self.assertEqual(rmap["soon-rule"]["days_remaining"], 2)
        self.assertEqual(rmap["today-rule"]["expiry_status"], "expiring_soon")
        self.assertEqual(rmap["today-rule"]["days_remaining"], 0)
        self.assertIsNone(rmap["today-rule"]["days_overdue"])
        self.assertEqual(rmap["expired-rule"]["expiry_status"], "expired")
        self.assertEqual(rmap["expired-rule"]["days_overdue"], 3)
        self.assertIsNone(rmap["expired-rule"]["days_remaining"])

        res_md = self.run_cli(
            "resolve", str(repo), "--global-file", str(global_file), "--today", today,
        )
        self.assertEqual(res_md.returncode, 0, res_md.stderr)
        self.assertIn("EXPIRED: 3 days overdue", res_md.stdout)
        self.assertIn("expires today (2026-06-10), 0 days remaining", res_md.stdout)
        self.assertIn("2 days remaining", res_md.stdout)

        # 2. list (JSON + text)
        lst_json = self.run_cli(
            "list", str(repo), "--global-file", str(global_file),
            "--today", today, "--json",
        )
        self.assertEqual(lst_json.returncode, 0, lst_json.stderr)
        ldata = json.loads(lst_json.stdout)
        self.assertEqual(ldata["expired_count"], 1)
        self.assertEqual(ldata["expiring_soon_count"], 2)
        lmap = {r["subject"]: r for r in ldata["files"][0]["rules"]}
        self.assertEqual(lmap["expired-rule"]["expiry_status"], "expired")
        self.assertEqual(lmap["expired-rule"]["days_overdue"], 3)
        self.assertEqual(lmap["today-rule"]["expiry_status"], "expiring_soon")
        self.assertEqual(lmap["today-rule"]["days_remaining"], 0)
        self.assertEqual(lmap["valid-rule"]["expiry_status"], "valid")
        self.assertEqual(lmap["plain-rule"]["expiry_status"], "none")

        lst_txt = self.run_cli(
            "list", str(repo), "--global-file", str(global_file), "--today", today,
        )
        self.assertEqual(lst_txt.returncode, 0, lst_txt.stderr)
        self.assertIn("[1 expired, 2 expiring soon]", lst_txt.stdout)
        self.assertIn("[EXPIRED] `expired-rule`", lst_txt.stdout)
        self.assertIn("[EXPIRING SOON] `today-rule`", lst_txt.stdout)

        # 3. audit (JSON + Markdown) + configurable --expiring-within-days
        aud_json = self.run_cli(
            "audit", str(repo), "--global-file", str(global_file),
            "--today", today, "--format", "json",
        )
        self.assertEqual(aud_json.returncode, 0, aud_json.stderr)
        adata = json.loads(aud_json.stdout)
        self.assertFalse(adata["clean"])
        self.assertEqual(len(adata["expired_rules"]), 1)
        self.assertEqual(adata["expired_rules"][0]["subject"], "expired-rule")
        self.assertEqual(adata["expired_rules"][0]["days_overdue"], 3)
        self.assertEqual(
            {r["subject"]: r["days_remaining"] for r in adata["expiring_soon_rules"]},
            {"soon-rule": 2, "today-rule": 0},
        )

        # With --expiring-within-days 1, soon-rule (2 days away) becomes valid
        aud_tight = self.run_cli(
            "audit", str(repo), "--global-file", str(global_file),
            "--today", today, "--expiring-within-days", "1", "--format", "json",
        )
        self.assertEqual(aud_tight.returncode, 0, aud_tight.stderr)
        adata_tight = json.loads(aud_tight.stdout)
        self.assertEqual(
            [r["subject"] for r in adata_tight["expiring_soon_rules"]],
            ["today-rule"],
        )

        aud_md = self.run_cli(
            "audit", str(repo), "--global-file", str(global_file), "--today", today,
        )
        self.assertEqual(aud_md.returncode, 0, aud_md.stderr)
        self.assertIn("## Expired Expectations", aud_md.stdout)
        self.assertIn("3 days overdue", aud_md.stdout)
        self.assertIn("## Expiring Soon Expectations", aud_md.stdout)

        # 4. index (JSON + Markdown)
        idx_json = self.run_cli(
            "index", str(repo), "--global-file", str(global_file),
            "--today", today, "--format", "json",
        )
        self.assertEqual(idx_json.returncode, 0, idx_json.stderr)
        idata = json.loads(idx_json.stdout)
        self.assertEqual(idata["health"]["expired_rule_count"], 1)
        self.assertEqual(idata["health"]["expiring_soon_rule_count"], 2)
        self.assertEqual(idata["expired_rules"][0]["days_overdue"], 3)

        idx_md = self.run_cli(
            "index", str(repo), "--global-file", str(global_file), "--today", today,
        )
        self.assertEqual(idx_md.returncode, 0, idx_md.stderr)
        self.assertIn("## Expiring & Expired Expectations", idx_md.stdout)
        self.assertIn("EXPIRED: `expired-rule`", idx_md.stdout)
        self.assertIn("3 days overdue", idx_md.stdout)
        self.assertIn("EXPIRING SOON: `today-rule`", idx_md.stdout)

    def test_expired_entries_never_auto_pruned_or_silently_dropped(self):
        repo = self.make_repository()
        global_file = self.make_non_git_workspace() / "global_expectations.md"
        exp_file = repo / "EXPECTATIONS.md"
        original_text = (
            EXPECTED_FILE_HEADER
            + "## Temporary\n\n"
            + "- `old-ticket-guard`: Keep legacy parser until TICKET-99 lands. [expires: 2025-01-01]\n"
        )
        exp_file.write_text(original_text, encoding="utf-8")
        original_bytes = exp_file.read_bytes()

        commands = [
            ("index", str(repo), "--global-file", str(global_file), "--today", "2026-06-10"),
            ("index", str(repo), "--global-file", str(global_file), "--today", "2026-06-10", "--format", "json"),
            ("audit", str(repo), "--global-file", str(global_file), "--today", "2026-06-10"),
            ("audit", str(repo), "--global-file", str(global_file), "--today", "2026-06-10", "--format", "json"),
            ("list", str(repo), "--global-file", str(global_file), "--today", "2026-06-10"),
            ("list", str(repo), "--global-file", str(global_file), "--today", "2026-06-10", "--json"),
            ("resolve", str(repo), "--global-file", str(global_file), "--today", "2026-06-10"),
            ("resolve", str(repo), "--global-file", str(global_file), "--today", "2026-06-10", "--format", "json"),
            ("validate", str(repo), "--global-file", str(global_file)),
        ]
        for cmd in commands:
            with self.subTest(cmd=cmd):
                proc = self.run_cli(*cmd)
                self.assertEqual(proc.returncode, 0, proc.stderr)
                # File bytes must be completely unchanged — never auto-pruned
                self.assertEqual(exp_file.read_bytes(), original_bytes)
                if cmd[0] in ("index", "audit", "list", "resolve"):
                    self.assertIn("old-ticket-guard", proc.stdout)

    def test_expiry_invalid_inputs_rejected(self):
        repo = self.make_repository()
        global_file = self.make_non_git_workspace() / "global_expectations.md"

        invalid_cases = [
            (
                "invalid calendar date",
                [
                    str(repo), "--global-file", str(global_file),
                    "--subject", "rule-a", "--expectation", "Keep rule.",
                    "--expires", "2026-02-30",
                ],
            ),
            (
                "non-iso date",
                [
                    str(repo), "--global-file", str(global_file),
                    "--subject", "rule-a", "--expectation", "Keep rule.",
                    "--expires", "next-week",
                ],
            ),
            (
                "invalid relative duration unit",
                [
                    str(repo), "--global-file", str(global_file),
                    "--subject", "rule-a", "--expectation", "Keep rule.",
                    "--expires-in", "1y",
                ],
            ),
            (
                "zero relative duration",
                [
                    str(repo), "--global-file", str(global_file),
                    "--subject", "rule-a", "--expectation", "Keep rule.",
                    "--expires-in", "0d",
                ],
            ),
            (
                "both --expires and --expires-in",
                [
                    str(repo), "--global-file", str(global_file),
                    "--subject", "rule-a", "--expectation", "Keep rule.",
                    "--expires", "2026-06-15", "--expires-in", "1w",
                ],
            ),
            (
                "invalid --today",
                [
                    str(repo), "--global-file", str(global_file),
                    "--subject", "rule-a", "--expectation", "Keep rule.",
                    "--expires-in", "1w", "--today", "2026-99-99",
                ],
            ),
            (
                "--expires without --subject",
                [
                    str(repo), "--global-file", str(global_file),
                    "--expires", "2026-06-15",
                ],
            ),
            (
                "negative --expiring-within-days",
                [
                    "audit", str(repo), "--global-file", str(global_file),
                    "--expiring-within-days", "-1",
                ],
            ),
        ]
        for label, args in invalid_cases:
            with self.subTest(case=label):
                proc = self.run_cli(*args)
                self.assertNotEqual(proc.returncode, 0, f"Expected failure for {label}")
                self.assertTrue(proc.stderr.strip(), f"Expected clear error message for {label}")

    def test_skill_markdown_documents_short_lived_expectations_and_no_auto_prune(self):
        skill_text = (SKILL_DIR / "SKILL.md").read_text(encoding="utf-8")
        lowered = skill_text.lower()

        self.assertIn("[expires: YYYY-MM-DD]", skill_text)
        self.assertIn("--expires-in", skill_text)
        self.assertIn("--expires", skill_text)
        self.assertIn("short-lived", lowered)
        # Conversational review guidance
        self.assertIn("want to remove it", lowered)
        # Explicit no-auto-prune rule and sibling-ticket rationale
        self.assertIn("never auto-prune", lowered)
        self.assertIn("sibling ticket", lowered)
        self.assertIn("human decides", lowered)


if __name__ == "__main__":
    unittest.main()
