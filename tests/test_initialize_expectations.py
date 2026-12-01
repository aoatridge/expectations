"""Verify internal library behavior for scoped expectations and absence of non-setup CLI commands."""

import importlib.util
import subprocess
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest import mock


REPO_ROOT = Path(__file__).parents[1].resolve()
SKILL_DIR = REPO_ROOT / "skills" / "expectations"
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

    # --- Internal write, grouping & malformed-file protection ---

    def test_initialize_creates_file_with_header(self):
        module = load_script()
        repository = self.make_repository()

        exp_file = module.initialize(
            repository,
            subject="comments",
            expectation="Document current behavior only.",
        )

        self.assertEqual(exp_file, repository / "EXPECTATIONS.md")
        self.assertEqual(
            exp_file.read_text(encoding="utf-8"),
            EXPECTED_FILE_HEADER
            + "## General\n\n"
            + "- `comments`: Document current behavior only.\n",
        )

    def test_initialize_groups_and_sorts_expectations(self):
        module = load_script()
        repository = self.make_repository()
        module.initialize(
            repository,
            subject="redux-state",
            expectation="Store only shared application state in Redux.",
            category="Redux",
        )
        module.initialize(
            repository,
            subject="css-scoping",
            expectation="Keep styles scoped to the component being changed.",
            category="CSS",
        )

        self.assertEqual(
            (repository / "EXPECTATIONS.md").read_text(encoding="utf-8"),
            EXPECTED_FILE_HEADER
            + "## CSS\n\n"
            + "- `css-scoping`: Keep styles scoped to the component being changed.\n\n"
            + "## Redux\n\n"
            + "- `redux-state`: Store only shared application state in Redux.\n",
        )

    def test_initialize_rejects_malformed_file_without_modifying_it(self):
        module = load_script()
        repository = self.make_repository()
        expectations_file = repository / "EXPECTATIONS.md"
        expectations_file.write_text("not a valid expectation\n", encoding="utf-8")
        original_bytes = expectations_file.read_bytes()

        with self.assertRaises(ValueError):
            module.initialize(
                repository,
                subject="comments",
                expectation="Document current behavior only.",
            )

        self.assertEqual(expectations_file.read_bytes(), original_bytes)

    # --- Multi-app (Django-style) & flat (JS-style) trees, precedence, sibling isolation ---

    def test_multi_app_django_tree_resolve_precedence_and_sibling_isolation(self):
        module = load_script()
        repo = self.make_repository()
        global_file = self.make_non_git_workspace() / "global_expectations.md"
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
        module.initialize(repo, "orm-queries", "Use select_related for foreign keys.", "Django")
        module.initialize(repo, "test-runner", "Run pytest with --reuse-db.", "Testing")
        # apps/ intermediate rule + override of orm-queries
        module.initialize(apps_dir, "orm-queries", "Use QuerySet managers for all app queries.", "Django")
        module.initialize(apps_dir, "serializers", "Validate all request payloads with DRF serializers.", "API")
        # apps/billing/ app-specific override of orm-queries + billing-only rule
        module.initialize(billing_dir, "orm-queries", "Wrap all billing writes in transaction.atomic().", "Django")
        module.initialize(
            billing_dir,
            "decimal-currency",
            "Represent all monetary values with Decimal, never float.",
            "Money",
        )

        # Resolve for a nested file inside apps/billing/services/invoices.py
        billing_data = module.resolve_expectations(invoice_file, global_file=global_file)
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

        # Markdown formatting includes provenance and overrides
        res_md = module.format_resolved_markdown(billing_data)
        self.assertIn(
            "source: `apps/billing/EXPECTATIONS.md`; overrides: `EXPECTATIONS.md`, `apps/EXPECTATIONS.md`",
            res_md,
        )

        # Sibling isolation: apps/inventory/models.py must NOT see billing rules or billing override
        inv_data = module.resolve_expectations(stock_file, global_file=global_file)
        self.assertEqual(inv_data["sources"], ["EXPECTATIONS.md", "apps/EXPECTATIONS.md"])
        inv_by_subject = {item["subject"]: item for item in inv_data["expectations"]}
        self.assertNotIn("decimal-currency", inv_by_subject)
        self.assertEqual(
            inv_by_subject["orm-queries"]["expectation"],
            "Use QuerySet managers for all app queries.",
        )
        self.assertEqual(inv_by_subject["orm-queries"]["source"], "apps/EXPECTATIONS.md")

    def test_flat_js_tree_resolve_and_empty_repo_resolve(self):
        module = load_script()
        repo = self.make_repository()
        global_file = self.make_non_git_workspace() / "global_expectations.md"
        src_dir = repo / "src"
        src_dir.mkdir()
        index_ts = src_dir / "index.ts"
        index_ts.write_text("export const x = 1;\n", encoding="utf-8")

        # No EXPECTATIONS.md yet -> succeeds cleanly with empty list
        empty_res = module.resolve_expectations(index_ts, global_file=global_file)
        self.assertEqual(empty_res["expectations"], [])

        # Add categorized root rules (typical flat JS repo)
        module.initialize(repo, "strict-types", "Avoid any; use explicit interfaces or unknown.", "TypeScript")
        module.initialize(repo, "css-modules", "Use CSS Modules for component styling.", "CSS")

        data = module.resolve_expectations(index_ts, global_file=global_file)
        self.assertEqual(data["sources"], ["EXPECTATIONS.md"])
        self.assertEqual([e["subject"] for e in data["expectations"]], ["css-modules", "strict-types"])

    # --- validate, remove, list, and explicit root boundary ---

    def test_validate_succeeds_and_fails_closed_on_corrupt_subtree_file(self):
        module = load_script()
        repo = self.make_repository()
        global_file = self.make_non_git_workspace() / "global_expectations.md"
        sub = repo / "packages" / "web"
        sub.mkdir(parents=True)
        module.initialize(repo, "linting", "Pass ruff before committing.", "General")
        module.initialize(sub, "a11y", "Provide aria labels on icon buttons.", "Frontend")

        validated = module.validate_tree(repo, global_file=global_file)
        self.assertEqual(len(validated), 2)

        # Corrupt subfolder file with stray ### heading
        (sub / "EXPECTATIONS.md").write_text(
            EXPECTED_FILE_HEADER + "### Invalid\n\n- `a11y`: Broken.\n",
            encoding="utf-8",
        )
        with self.assertRaisesRegex(ValueError, "Unexpected heading"):
            module.validate_tree(repo, global_file=global_file)

    def test_remove_prunes_empty_categories_and_fails_on_missing_subject(self):
        module = load_script()
        repo = self.make_repository()
        module.initialize(repo, "css-scoping", "Scope styles to components.", "CSS")
        module.initialize(repo, "unit-tests", "Add unit tests for every bug fix.", "Testing")

        _, remaining = module.remove_subject(repo, "css-scoping")
        self.assertEqual(remaining, 1)
        text = (repo / "EXPECTATIONS.md").read_text(encoding="utf-8")
        self.assertNotIn("## CSS", text)
        self.assertNotIn("css-scoping", text)
        self.assertIn("## Testing", text)
        self.assertIn("unit-tests", text)

        # Removing a nonexistent subject fails closed
        with self.assertRaisesRegex(ValueError, "not found"):
            module.remove_subject(repo, "css-scoping")

    def test_list_reports_all_files_and_rule_counts(self):
        module = load_script()
        repo = self.make_repository()
        global_file = self.make_non_git_workspace() / "global_expectations.md"
        app_a = repo / "apps" / "a"
        app_b = repo / "apps" / "b"
        app_a.mkdir(parents=True)
        app_b.mkdir(parents=True)

        module.initialize(repo, "r1", "Rule 1.")
        module.initialize(app_a, "a1", "Rule A1.")
        module.initialize(app_a, "a2", "Rule A2.")
        module.initialize(app_b, "b1", "Rule B1.")

        payload = module.list_expectations(repo, global_file=global_file)
        self.assertEqual(payload["file_count"], 3)
        self.assertEqual(payload["total_rules"], 4)
        counts_by_file = {entry["file"]: entry["rule_count"] for entry in payload["files"]}
        self.assertEqual(
            counts_by_file,
            {
                "EXPECTATIONS.md": 1,
                "apps/a/EXPECTATIONS.md": 2,
                "apps/b/EXPECTATIONS.md": 1,
            },
        )

    def test_explicit_root_supports_non_git_workspaces_and_rejects_outside_targets(self):
        module = load_script()
        workspace = self.make_non_git_workspace()
        global_file = self.make_non_git_workspace() / "global_expectations.md"
        sub = workspace / "service"
        sub.mkdir()
        outside = self.make_non_git_workspace()

        # Without root, non-git workspace fails closed
        with self.assertRaisesRegex(ValueError, "not inside a Git repository"):
            module.initialize(sub, "logs", "Use structured JSON logs.")

        # With explicit root, initialize, resolve, validate, and list all work
        module.initialize(sub, "logs", "Use structured JSON logs.", "Observability", root=workspace)
        resolved = module.resolve_expectations(sub, root=workspace, global_file=global_file)
        self.assertEqual(resolved["expectations"][0]["subject"], "logs")

        validated = module.validate_tree(workspace, root=workspace, global_file=global_file)
        self.assertEqual(len(validated), 1)

        listed = module.list_expectations(workspace, root=workspace, global_file=global_file)
        self.assertEqual(listed["files"][0]["file"], "service/EXPECTATIONS.md")

        # Target outside root fails closed
        with self.assertRaisesRegex(ValueError, "outside root"):
            module.resolve_expectations(outside, root=workspace, global_file=global_file)

    # --- Global instruction helper & skill/README contract ---

    def test_format_global_instruction_harness_specific_hints(self):
        module = load_script()
        expectations = {
            "claude": ("~/.claude/CLAUDE.md", "~/.codex/AGENTS.md"),
            "codex": ("~/.codex/AGENTS.md", "~/.claude/CLAUDE.md"),
            "cursor": ("Cursor User Rules", "~/.claude/CLAUDE.md"),
            "generic": ("main system prompt", None),
        }
        for harness, (must_contain, must_not_contain) in expectations.items():
            with self.subTest(harness=harness):
                rendered = module.format_global_instruction(harness)
                self.assertIn(module.GLOBAL_DISCOVERY_INSTRUCTION, rendered)
                self.assertIn(must_contain, rendered)
                if must_not_contain:
                    self.assertNotIn(must_not_contain, rendered)

    def test_skill_markdown_is_harness_agnostic_and_ai_focused(self):
        skill_text = (SKILL_DIR / "SKILL.md").read_text(encoding="utf-8")
        self.assertIn("~/.claude/CLAUDE.md", skill_text)
        self.assertIn("~/.codex/AGENTS.md", skill_text)
        self.assertIn("Cursor User Rules", skill_text)
        self.assertIn("Never modify global instructions automatically.", skill_text)
        self.assertIn("Per-session manual trigger", skill_text)
        self.assertIn("One-time manual global setup", skill_text)
        self.assertNotIn("expectations-ctl print-global-instruction", skill_text)

    def test_skill_markdown_enforces_all_five_additions(self):
        skill_text = (SKILL_DIR / "SKILL.md").read_text(encoding="utf-8")
        # 1. Hierarchical placement (nearest app, never root dumping)
        self.assertIn("Hierarchical Placement Rule", skill_text)
        self.assertIn("NEVER the repository root", skill_text)
        # 2. Startup index once per session load
        self.assertIn("Startup Index", skill_text)
        self.assertIn("once per session load", skill_text)
        # 3. Active maintenance / scoping pass & splitting
        self.assertIn("Active Maintenance", skill_text)
        self.assertIn("relocate", skill_text)
        # 4. Global-versus-per-app hierarchy
        self.assertIn("~/.expectations/EXPECTATIONS.md", skill_text)
        self.assertIn("global base", skill_text)
        # 5. Mandatory ask-before-write scope decision (HARD REQUIREMENT)
        self.assertIn("HARD REQUIREMENT", skill_text)
        self.assertIn("NEVER silently choose a level", skill_text)
        self.assertIn("never zip or compress a file", skill_text)
        self.assertIn(
            "Do you want that global so no project on your machine can zip files, or just for this project?",
            skill_text,
        )

    # --- Addition 1: 35-app hierarchical placement & nearest-app routing ---

    def _make_large_multi_app_repo(self) -> Path:
        repo = self.make_repository()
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

    def test_hierarchical_placement_in_35_app_repo_prevents_root_dumping(self):
        module = load_script()
        repo = self._make_large_multi_app_repo()
        invoice_file = repo / "apps" / "billing" / "services" / "invoices.py"
        invoice_file.write_text("# invoices\n", encoding="utf-8")
        global_file = self.make_non_git_workspace() / "global_expectations.md"

        # 1. Deep file inside apps/billing/services/invoices.py -> recommends apps/billing
        deep_data = module.recommend_placement(invoice_file, global_file=global_file)
        self.assertEqual(deep_data["recommended_scope"], "apps/billing")
        self.assertEqual(deep_data["app_count"], 35)
        self.assertTrue(deep_data["is_multi_app_repo"])
        self.assertTrue(deep_data["requires_scope_confirmation"])
        self.assertIn("global", deep_data["scope_options"])
        self.assertIn("apps/billing", deep_data["scope_options"])

        # 2. Targeting repo root with billing context -> redirects to apps/billing
        root_data = module.recommend_placement(
            repo,
            subject="billing-decimal",
            text="Use Decimal for all billing currency values.",
            global_file=global_file,
        )
        self.assertEqual(root_data["recommended_scope"], "apps/billing")
        self.assertTrue(root_data["root_dump_prevented"])

        # 3. auto_scope routes cleanly to apps/billing/EXPECTATIONS.md without touching root
        routed = module.initialize(
            repo,
            subject="billing-decimal",
            expectation="Use Decimal for all billing currency values.",
            category="Money",
            global_file=global_file,
            auto_scope=True,
        )
        self.assertEqual(routed, repo / "apps" / "billing" / "EXPECTATIONS.md")
        self.assertFalse((repo / "EXPECTATIONS.md").exists())
        self.assertTrue(routed.is_file())

        # 4. Context mentioning multiple apps is flagged as ambiguous
        multi_data = module.recommend_placement(
            repo,
            subject="sync-rule",
            text="Keep billing and inventory totals synchronized.",
            global_file=global_file,
        )
        self.assertEqual(set(multi_data["ambiguous_apps"]), {"apps/billing", "apps/inventory"})

    # --- Addition 2 & 4: Startup index + global-vs-per-app hierarchy ---

    def test_global_base_repo_root_and_app_override_resolution_order(self):
        module = load_script()
        repo = self._make_large_multi_app_repo()
        global_dir = self.make_non_git_workspace()
        global_file = global_dir / "EXPECTATIONS.md"

        # Global base rules
        module.initialize(None, "no-zip", "Never zip or compress files.", "Files", is_global=True, global_file=global_file)
        module.initialize(None, "orm-queries", "Avoid N+1 queries globally.", "Django", is_global=True, global_file=global_file)
        # Repo root overrides orm-queries and adds test-runner
        module.initialize(repo, "orm-queries", "Use select_related for foreign keys.", "Django", global_file=global_file)
        module.initialize(repo, "test-runner", "Run pytest with --reuse-db.", "Testing", global_file=global_file)
        # apps/billing overrides orm-queries again and adds billing-only decimal-currency
        module.initialize(
            repo / "apps" / "billing",
            "orm-queries",
            "Wrap all billing writes in transaction.atomic().",
            "Django",
            global_file=global_file,
        )
        module.initialize(
            repo / "apps" / "billing",
            "decimal-currency",
            "Use Decimal for all monetary amounts.",
            "Money",
            global_file=global_file,
        )

        # Resolve inside apps/billing/services -> global -> root -> apps/billing
        b_data = module.resolve_expectations(repo / "apps" / "billing" / "services", global_file=global_file)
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
        inv_data = module.resolve_expectations(repo / "apps" / "inventory", global_file=global_file)
        inv_by_subj = {item["subject"]: item for item in inv_data["expectations"]}
        self.assertEqual(set(inv_by_subj), {"no-zip", "orm-queries", "test-runner"})
        self.assertEqual(inv_by_subj["orm-queries"]["source"], "EXPECTATIONS.md")
        self.assertEqual(
            [o["source"] for o in inv_by_subj["orm-queries"]["overrides"]],
            ["global"],
        )

        # Startup index enumerates BOTH global and per-app EXPECTATIONS.md files + all 35 app boundaries
        idx_data = module.build_startup_index(repo, global_file=global_file)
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

        idx_md = module.format_startup_index_markdown(idx_data)
        self.assertIn("# Expectations Startup Index", idx_md)
        self.assertIn("no-zip", idx_md)
        self.assertIn("apps/billing/EXPECTATIONS.md", idx_md)

    # --- Addition 3: Active maintenance / scoping pass (audit + atomic split/relocate) ---

    def test_audit_and_atomic_relocate_split_mixed_root_into_app_directories(self):
        module = load_script()
        repo = self._make_large_multi_app_repo()
        global_file = self.make_non_git_workspace() / "global_expectations.md"

        # Seed a mixed root EXPECTATIONS.md containing rules for 3 apps + 1 truly repo-wide rule
        for cat, subj, exp in (
            ("Money", "billing-decimal", "Represent billing amounts with Decimal, never float."),
            ("Inventory", "inventory-sku", "Validate inventory SKU uniqueness before stock mutations."),
            ("Shipping", "shipping-rates", "Cache shipping carrier quotes for at most 15 minutes."),
            ("Testing", "test-runner", "Run pytest with --reuse-db."),
        ):
            module.initialize(repo, subj, exp, cat, global_file=global_file)

        # Audit detects mixed-app root file and all 3 misplaced app-specific rules
        audit_data = module.audit_expectations(repo, global_file=global_file)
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
        split_data = module.relocate_expectations(
            source=repo,
            moves={
                "billing-decimal": repo / "apps" / "billing",
                "inventory-sku": repo / "apps" / "inventory",
                "shipping-rates": repo / "apps" / "shipping",
            },
            global_file=global_file,
        )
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
        clean_audit = module.audit_expectations(repo, global_file=global_file)
        self.assertTrue(clean_audit["clean"])

        # Relocating the final remaining rule from root to global removes the empty root file cleanly
        final_move = module.relocate_expectations(
            source=repo,
            moves={"test-runner": "global"},
            global_file=global_file,
        )
        self.assertTrue(final_move["source_removed"])
        self.assertFalse((repo / "EXPECTATIONS.md").exists())
        self.assertIn("test-runner", global_file.read_text(encoding="utf-8"))

    def test_relocate_fails_closed_without_losing_source_rules_on_corrupt_target(self):
        module = load_script()
        repo = self._make_large_multi_app_repo()
        global_file = self.make_non_git_workspace() / "global_expectations.md"
        module.initialize(repo, "billing-decimal", "Use Decimal for billing.", "Money", global_file=global_file)
        bad_target = repo / "apps" / "billing" / "EXPECTATIONS.md"
        bad_target.write_text("### Corrupt Heading\n\nnot valid\n", encoding="utf-8")
        original_root = (repo / "EXPECTATIONS.md").read_text(encoding="utf-8")

        with self.assertRaises(ValueError):
            module.relocate_expectations(
                source=repo,
                moves={"billing-decimal": repo / "apps" / "billing"},
                global_file=global_file,
            )
        self.assertEqual((repo / "EXPECTATIONS.md").read_text(encoding="utf-8"), original_root)

    # --- Regression tests for H1, H2, H5 ---

    def test_h1_generic_app_names_and_in_app_dependencies_do_not_false_positive(self):
        module = load_script()
        repo = self._make_large_multi_app_repo()
        for common_app in ("logging", "users", "search", "orders", "events", "tasks", "auth", "admin", "reports"):
            d = repo / "apps" / common_app
            d.mkdir(parents=True)
            (d / "apps.py").write_text(f"# {common_app}\n", encoding="utf-8")
        custom_app = repo / "apps" / "telemetryhub"
        custom_app.mkdir(parents=True)
        (custom_app / "apps.py").write_text("# telemetryhub\n", encoding="utf-8")
        (repo / ".expectations.toml").write_text(
            'generic_app_names = ["telemetryhub"]\n',
            encoding="utf-8",
        )
        global_file = self.make_non_git_workspace() / "global_expectations.md"

        # 1. Root rule "Use structured logging everywhere." is NOT forced into apps/logging
        loc_log = module.recommend_placement(
            repo,
            subject="structured-logging",
            text="Use structured logging everywhere.",
            global_file=global_file,
        )
        self.assertEqual(loc_log["recommended_scope"], ".")
        self.assertFalse(loc_log["root_dump_prevented"])

        module.initialize(repo, "structured-logging", "Use structured logging everywhere.", "Observability", global_file=global_file)
        module.initialize(repo, "telemetry-events", "Emit telemetryhub metrics for all requests.", "Observability", global_file=global_file)

        # 2. Billing rule mentioning inventory is NOT redirected out of apps/billing
        billing_dir = repo / "apps" / "billing"
        loc_dep = module.recommend_placement(
            billing_dir,
            subject="no-inventory-imports",
            text="Never import inventory models.",
            global_file=global_file,
        )
        self.assertEqual(loc_dep["recommended_scope"], "apps/billing")
        self.assertFalse(loc_dep["root_dump_prevented"])

        module.initialize(billing_dir, "no-inventory-imports", "Never import inventory models.", "Architecture", global_file=global_file)
        module.initialize(
            billing_dir,
            "no-cross-app-imports",
            "Never import inventory or shipping models directly.",
            "Architecture",
            global_file=global_file,
        )

        # 3. Audit does NOT flag any of those as misplaced
        audit_data = module.audit_expectations(repo, global_file=global_file)
        self.assertTrue(audit_data["clean"], audit_data)
        self.assertEqual(audit_data["misplaced_rules"], [])

        # 4. Name-only match at root has low confidence, path match has high confidence
        loc_name = module.recommend_placement(
            repo,
            text="Use Decimal for billing totals.",
            global_file=global_file,
        )
        self.assertEqual(loc_name["confidence"], "low")
        self.assertIn("Low-confidence", loc_name["warning"])

        loc_path = module.recommend_placement(
            repo,
            text="In apps/billing/apps.py, keep config minimal.",
            global_file=global_file,
        )
        self.assertEqual(loc_path["confidence"], "high")

    def test_h2_utf8_bom_accepted_and_malformed_file_isolated_in_index_list_audit(self):
        module = load_script()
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
        module.initialize(billing, "decimal-currency", "Use Decimal for money.", "Money", global_file=global_file)

        self.assertEqual(len(module.validate_tree(repo, global_file=global_file)), 2)

        # 2. Introduce one malformed file in apps/users/EXPECTATIONS.md (extra prose sentence)
        (users / "EXPECTATIONS.md").write_text(
            EXPECTED_FILE_HEADER
            + "## Auth\n\n"
            + "This is an accidental prose note added by a teammate.\n"
            + "- `user-emails`: Normalize emails to lowercase.\n",
            encoding="utf-8",
        )

        # index, list, and audit MUST NOT crash; they report per-file errors and keep valid files
        idx_data = module.build_startup_index(repo, global_file=global_file)
        self.assertEqual(idx_data["file_count"], 2)
        self.assertEqual(len(idx_data["errors"]), 1)
        self.assertEqual(idx_data["errors"][0]["file"], "apps/users/EXPECTATIONS.md")
        self.assertIn("line", idx_data["errors"][0]["error"].lower())
        self.assertEqual(idx_data["health"]["parse_error_count"], 1)

        list_data = module.list_expectations(repo, global_file=global_file)
        self.assertEqual(list_data["file_count"], 2)
        self.assertEqual(len(list_data["errors"]), 1)
        self.assertEqual(list_data["errors"][0]["file"], "apps/users/EXPECTATIONS.md")

        audit_data = module.audit_expectations(repo, global_file=global_file)
        self.assertFalse(audit_data["clean"])
        self.assertEqual(len(audit_data["errors"]), 1)
        self.assertEqual(audit_data["errors"][0]["file"], "apps/users/EXPECTATIONS.md")

        # 3. resolve fails closed for malformed file in target's chain, but succeeds for unaffected sibling
        with self.assertRaisesRegex(ValueError, "apps/users/EXPECTATIONS.md"):
            module.resolve_expectations(users, global_file=global_file)

        res_billing = module.resolve_expectations(billing, global_file=global_file)
        billing_subjects = {e["subject"] for e in res_billing["expectations"]}
        self.assertEqual(billing_subjects, {"test-runner", "decimal-currency"})

        # validate still fails closed on the repo containing the malformed file
        with self.assertRaisesRegex(ValueError, "apps/users/EXPECTATIONS.md"):
            module.validate_tree(repo, global_file=global_file)

    def test_h5_relocate_refuses_silent_overwrite_and_reports_collision_and_inheritance_impact(self):
        module = load_script()
        repo = self.make_repository()
        billing = repo / "apps" / "billing"
        inventory = repo / "apps" / "inventory"
        billing.mkdir(parents=True)
        inventory.mkdir(parents=True)
        (billing / "apps.py").write_text("# billing\n", encoding="utf-8")
        (inventory / "apps.py").write_text("# inventory\n", encoding="utf-8")
        global_file = self.make_non_git_workspace() / "global_expectations.md"

        module.initialize(repo, "orm-queries", "Use select_related.", "Django", global_file=global_file)
        module.initialize(
            billing,
            "orm-queries",
            "Wrap all billing writes in transaction.atomic().",
            "Django",
            global_file=global_file,
        )
        original_root = (repo / "EXPECTATIONS.md").read_text(encoding="utf-8")
        original_billing = (billing / "EXPECTATIONS.md").read_text(encoding="utf-8")

        # Without overwrite=True, relocate refuses and preserves destination override
        with self.assertRaisesRegex(ValueError, "orm-queries"):
            module.relocate_expectations(
                source=repo,
                moves={"orm-queries": billing},
                global_file=global_file,
            )
        self.assertEqual((repo / "EXPECTATIONS.md").read_text(encoding="utf-8"), original_root)
        self.assertEqual((billing / "EXPECTATIONS.md").read_text(encoding="utf-8"), original_billing)

        # With overwrite=True, relocate replaces destination and reports collision + inheritance impact
        data = module.relocate_expectations(
            source=repo,
            moves={"orm-queries": billing},
            global_file=global_file,
            overwrite=True,
        )
        self.assertEqual(len(data["collisions"]), 1)
        self.assertEqual(data["collisions"][0]["subject"], "orm-queries")
        self.assertTrue(data["collisions"][0]["overwritten"])
        self.assertEqual(
            data["collisions"][0]["existing_expectation"],
            "Wrap all billing writes in transaction.atomic().",
        )
        self.assertEqual(data["collisions"][0]["incoming_expectation"], "Use select_related.")
        self.assertIn("Use select_related.", (billing / "EXPECTATIONS.md").read_text(encoding="utf-8"))
        self.assertEqual(len(data["inheritance_impact"]), 1)
        self.assertIn("apps/inventory", data["inheritance_impact"][0]["scopes_losing_inheritance"])

    # --- Short-lived / expiring expectations (internal evaluation only, zero CLI surface) ---

    def test_expiry_tag_preserved_in_internal_write(self):
        module = load_script()
        repo = self.make_repository()
        global_file = self.make_non_git_workspace() / "global_expectations.md"

        module.initialize(
            repo,
            subject="v1-fallback",
            expectation="Keep v1 fallback enabled for BILL-42. [expires: 2026-06-15]",
            category="Migrations",
            global_file=global_file,
        )
        content = (repo / "EXPECTATIONS.md").read_text(encoding="utf-8")
        self.assertIn(
            "- `v1-fallback`: Keep v1 fallback enabled for BILL-42. [expires: 2026-06-15]",
            content,
        )

    def test_expiry_backwards_compatibility_and_malformed_tag_graceful_handling(self):
        module = load_script()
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
        today = date(2026, 6, 10)

        # validate must NOT crash on malformed expiry tags
        self.assertEqual(len(module.validate_tree(repo, global_file=global_file)), 1)

        # resolve returns plain rule with status 'none' and surfaces warnings without crashing
        res_data = module.resolve_expectations(repo, global_file=global_file, today=today)
        by_subj = {item["subject"]: item for item in res_data["expectations"]}
        self.assertEqual(by_subj["plain-rule"]["expires"], None)
        self.assertEqual(by_subj["plain-rule"]["expiry_status"], "none")
        self.assertEqual(by_subj["plain-rule"]["days_remaining"], None)
        self.assertEqual(by_subj["plain-rule"]["days_overdue"], None)
        self.assertIn("expiry_warning", by_subj["bad-tag"])
        self.assertIn("expiry_warning", by_subj["bad-format"])

        # audit and index report malformed expiry tags as findings without crashing
        aud_data = module.audit_expectations(repo, global_file=global_file, today=today)
        self.assertFalse(aud_data["clean"])
        malformed_subjs = {item["subject"] for item in aud_data["malformed_expiry_tags"]}
        self.assertEqual(malformed_subjs, {"bad-tag", "bad-format"})

        idx_data = module.build_startup_index(repo, global_file=global_file, today=today)
        self.assertEqual(idx_data["health"]["malformed_expiry_count"], 2)

    def test_expiry_evaluation_in_index_audit_list_and_resolve_using_today_default_and_injectable_date(self):
        module = load_script()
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
        fixed_today = date(2026, 6, 10)

        class _FixedDate(date):
            @classmethod
            def today(cls) -> date:
                return fixed_today

        # Verify default date.today() + default 3-day threshold works automatically with no args
        with mock.patch.object(module, "date", _FixedDate):
            rdata = module.resolve_expectations(repo, global_file=global_file)
            self.assertEqual(rdata["as_of"], "2026-06-10")
            self.assertEqual(rdata["expiring_within_days"], 3)
            self.assertEqual(rdata["expired_count"], 1)
            self.assertEqual(rdata["expiring_soon_count"], 2)

        # 1. resolve (dict + Markdown)
        rdata = module.resolve_expectations(repo, global_file=global_file, today=fixed_today)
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

        res_md = module.format_resolved_markdown(rdata)
        self.assertIn("EXPIRED: 3 days overdue", res_md)
        self.assertIn("expires today (2026-06-10), 0 days remaining", res_md)
        self.assertIn("2 days remaining", res_md)

        # 2. list
        ldata = module.list_expectations(repo, global_file=global_file, today=fixed_today)
        self.assertEqual(ldata["expired_count"], 1)
        self.assertEqual(ldata["expiring_soon_count"], 2)
        lmap = {r["subject"]: r for r in ldata["files"][0]["rules"]}
        self.assertEqual(lmap["expired-rule"]["expiry_status"], "expired")
        self.assertEqual(lmap["expired-rule"]["days_overdue"], 3)
        self.assertEqual(lmap["today-rule"]["expiry_status"], "expiring_soon")
        self.assertEqual(lmap["today-rule"]["days_remaining"], 0)
        self.assertEqual(lmap["valid-rule"]["expiry_status"], "valid")
        self.assertEqual(lmap["plain-rule"]["expiry_status"], "none")

        # 3. audit (default 3-day horizon + injectable internal threshold)
        adata = module.audit_expectations(repo, global_file=global_file, today=fixed_today)
        self.assertFalse(adata["clean"])
        self.assertEqual(len(adata["expired_rules"]), 1)
        self.assertEqual(adata["expired_rules"][0]["subject"], "expired-rule")
        self.assertEqual(adata["expired_rules"][0]["days_overdue"], 3)
        self.assertEqual(
            {r["subject"]: r["days_remaining"] for r in adata["expiring_soon_rules"]},
            {"soon-rule": 2, "today-rule": 0},
        )
        adata_tight = module.audit_expectations(
            repo, global_file=global_file, today=fixed_today, expiring_within_days=1
        )
        self.assertEqual([r["subject"] for r in adata_tight["expiring_soon_rules"]], ["today-rule"])

        aud_md = module.format_audit_markdown(adata)
        self.assertIn("## Expired Expectations", aud_md)
        self.assertIn("3 days overdue", aud_md)
        self.assertIn("## Expiring Soon Expectations", aud_md)

        # 4. index (dict + Markdown)
        idata = module.build_startup_index(repo, global_file=global_file, today=fixed_today)
        self.assertEqual(idata["health"]["expired_rule_count"], 1)
        self.assertEqual(idata["health"]["expiring_soon_rule_count"], 2)
        self.assertEqual(idata["expired_rules"][0]["days_overdue"], 3)

        idx_md = module.format_startup_index_markdown(idata)
        self.assertIn("## Expiring & Expired Expectations", idx_md)
        self.assertIn("EXPIRED: `expired-rule`", idx_md)
        self.assertIn("3 days overdue", idx_md)
        self.assertIn("EXPIRING SOON: `today-rule`", idx_md)

    def test_expired_entries_never_auto_pruned_or_silently_dropped(self):
        module = load_script()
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
        fixed_today = date(2026, 6, 10)

        idx = module.build_startup_index(repo, global_file=global_file, today=fixed_today)
        self.assertEqual(exp_file.read_bytes(), original_bytes)
        self.assertEqual(idx["expired_rules"][0]["subject"], "old-ticket-guard")

        aud = module.audit_expectations(repo, global_file=global_file, today=fixed_today)
        self.assertEqual(exp_file.read_bytes(), original_bytes)
        self.assertEqual(aud["expired_rules"][0]["subject"], "old-ticket-guard")

        lst = module.list_expectations(repo, global_file=global_file, today=fixed_today)
        self.assertEqual(exp_file.read_bytes(), original_bytes)
        self.assertEqual(lst["files"][0]["rules"][0]["subject"], "old-ticket-guard")

        res = module.resolve_expectations(repo, global_file=global_file, today=fixed_today)
        self.assertEqual(exp_file.read_bytes(), original_bytes)
        self.assertEqual(res["expectations"][0]["subject"], "old-ticket-guard")

        module.validate_tree(repo, global_file=global_file)
        self.assertEqual(exp_file.read_bytes(), original_bytes)

    # --- Negative CLI & documentation assertions ---

    def test_removed_cli_commands_and_flags_are_rejected(self):
        repo = self.make_repository()
        global_file = self.make_non_git_workspace() / "global_expectations.md"

        rejected_invocations = [
            ("index", ["index", str(repo)]),
            ("index --today", ["index", str(repo), "--today", "2026-06-10"]),
            ("index --expiring-within-days", ["index", str(repo), "--expiring-within-days", "3"]),
            ("audit", ["audit", str(repo)]),
            ("audit --today", ["audit", str(repo), "--today", "2026-06-10"]),
            ("audit --expiring-within-days", ["audit", str(repo), "--expiring-within-days", "5"]),
            ("list", ["list", str(repo)]),
            ("list --today", ["list", str(repo), "--today", "2026-06-10"]),
            ("list --expiring-within-days", ["list", str(repo), "--expiring-within-days", "2"]),
            ("resolve", ["resolve", str(repo)]),
            ("resolve --today", ["resolve", str(repo), "--today", "2026-06-10"]),
            ("resolve --expiring-within-days", ["resolve", str(repo), "--expiring-within-days", "1"]),
            ("locate", ["locate", str(repo)]),
            ("relocate", ["relocate", "--from", str(repo), "--to", "global", "--subject", "a"]),
            ("relocate --overwrite", ["relocate", "--from", str(repo), "--to", "global", "--subject", "a", "--overwrite"]),
            ("validate", ["validate", str(repo)]),
            ("remove", ["remove", str(repo), "--subject", "a"]),
            ("--expires", [str(repo), "--subject", "a", "--expectation", "b", "--expires", "2026-06-15"]),
            ("--expires-in", [str(repo), "--subject", "a", "--expectation", "b", "--expires-in", "1w"]),
            ("--today", [str(repo), "--subject", "a", "--expectation", "b", "--today", "2026-06-01"]),
            ("--strict-scope", [str(repo), "--subject", "a", "--expectation", "b", "--strict-scope"]),
            ("--scope-confirmed", [str(repo), "--subject", "a", "--expectation", "b", "--scope-confirmed"]),
            ("--allow-root", [str(repo), "--subject", "a", "--expectation", "b", "--allow-root"]),
            ("--print-global-instruction", ["--print-global-instruction"]),
            ("--global-file", [str(repo), "--global-file", str(global_file)]),
            ("--help", ["--help"]),
        ]
        for label, args in rejected_invocations:
            with self.subTest(invocation=label):
                proc = self.run_cli(*args)
                self.assertNotEqual(proc.returncode, 0, f"Expected {label} to be rejected")
                self.assertIn("no CLI interface", proc.stderr)

    def test_docs_have_zero_non_setup_cli_commands_flags_or_privileged_instructions(self):
        readme_text = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
        skill_text = (SKILL_DIR / "SKILL.md").read_text(encoding="utf-8")

        forbidden_tokens = [
            "--today",
            "--expiring-within-days",
            "--expires-in",
            "--expires",
            "--strict-scope",
            "--scope-confirmed",
            "--allow-root",
            "--overwrite",
            "--print-global-instruction",
            "--harness",
            "--auto-scope",
            "--keep-empty-source",
            "--prune-empty",
            "--no-global",
            "--all-projects",
            "--no-discover",
            "expectations-ctl status",
            "initialize_expectations.py index",
            "initialize_expectations.py audit",
            "initialize_expectations.py list",
            "initialize_expectations.py resolve",
            "initialize_expectations.py locate",
            "initialize_expectations.py relocate",
            "initialize_expectations.py validate",
            "initialize_expectations.py remove",
            "session_expectations.py discover",
            "session_expectations.py read",
            "session_expectations.py suggest",
            "sudo ",
        ]
        for doc_name, doc_text in (("README.md", readme_text), ("SKILL.md", skill_text)):
            for token in forbidden_tokens:
                with self.subTest(doc=doc_name, token=token):
                    self.assertNotIn(token, doc_text)

        # README.md must not ask the user to manually create .expectations.toml
        self.assertNotIn(".expectations.toml", readme_text)

    def test_skill_markdown_documents_short_lived_expectations_and_no_auto_prune(self):
        skill_text = (SKILL_DIR / "SKILL.md").read_text(encoding="utf-8")
        lowered = skill_text.lower()

        self.assertIn("[expires: YYYY-MM-DD]", skill_text)
        self.assertIn("short-lived", lowered)
        self.assertIn("natural-language creation", lowered)
        self.assertIn("want to remove it", lowered)
        self.assertIn("never auto-prune", lowered)
        self.assertIn("sibling ticket", lowered)
        self.assertIn("human decides", lowered)


if __name__ == "__main__":
    unittest.main()
