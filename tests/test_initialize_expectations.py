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


SKILL_DIR = Path(__file__).parents[1] / "skills" / "initialize-expectations"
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


if __name__ == "__main__":
    unittest.main()
