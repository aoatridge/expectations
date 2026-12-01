"""Verify multi-harness session discovery, reading, candidate suggestion, and accept/reject flow."""

import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock


def _load_session_module():
    spec = importlib.util.spec_from_file_location("session_expectations", SESSION_SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


SKILL_DIR = Path(__file__).parents[1] / "skills" / "expectations"
SESSION_SCRIPT = SKILL_DIR / "scripts" / "session_expectations.py"
INIT_SCRIPT = SKILL_DIR / "scripts" / "initialize_expectations.py"


class SessionExpectationsTests(unittest.TestCase):
    def make_sandbox(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()
        home = root / "home"
        home.mkdir()
        repo = root / "workspace" / "demo-app"
        repo.mkdir(parents=True)
        subprocess.run(["git", "init", "--quiet", str(repo)], check=True)
        other_repo = root / "workspace" / "other-app"
        other_repo.mkdir(parents=True)

        env = os.environ.copy()
        env["HOME"] = str(home)
        env.pop("CODEX_HOME", None)
        env.pop("CLAUDE_CONFIG_DIR", None)
        env.pop("CURSOR_DATA_DIR", None)
        return root, home, repo, other_repo, env

    def run_session_cli(self, *args: str, env: dict[str, str], stdin_text: str | None = None):
        return subprocess.run(
            [sys.executable, str(SESSION_SCRIPT), *args],
            env=env,
            input=stdin_text,
            check=False,
            capture_output=True,
            text=True,
        )

    def run_init_cli(self, *args: str, env: dict[str, str]):
        return subprocess.run(
            [sys.executable, str(INIT_SCRIPT), *args],
            env=env,
            check=False,
            capture_output=True,
            text=True,
        )

    # --- Multi-harness discovery & reading ---

    def test_discover_and_read_claude_code_sessions_with_project_scoping(self):
        _, home, repo, other_repo, env = self.make_sandbox()

        encoded_repo = str(repo).replace("/", "-")
        encoded_other = str(other_repo).replace("/", "-")
        claude_proj = home / ".claude" / "projects" / encoded_repo
        claude_other = home / ".claude" / "projects" / encoded_other
        claude_proj.mkdir(parents=True)
        claude_other.mkdir(parents=True)

        matching_session = claude_proj / "sess-claude-1.jsonl"
        matching_session.write_text(
            "\n".join(
                [
                    json.dumps(
                        {
                            "type": "user",
                            "isMeta": True,
                            "cwd": str(repo),
                            "sessionId": "claude-abc",
                            "message": {"role": "user", "content": "internal meta wrapper"},
                        }
                    ),
                    json.dumps(
                        {
                            "type": "user",
                            "cwd": str(repo),
                            "sessionId": "claude-abc",
                            "message": {
                                "role": "user",
                                "content": "Always run pytest with --reuse-db in this repo.",
                            },
                        }
                    ),
                    json.dumps(
                        {
                            "type": "assistant",
                            "cwd": str(repo),
                            "sessionId": "claude-abc",
                            "message": {
                                "role": "assistant",
                                "content": [
                                    {"type": "tool_use", "name": "Bash", "input": {}},
                                    {"type": "text", "text": "Got it, using --reuse-db."},
                                ],
                            },
                        }
                    ),
                ]
            )
            + "\n",
            encoding="utf-8",
        )

        other_session = claude_other / "sess-claude-other.jsonl"
        other_session.write_text(
            json.dumps(
                {
                    "type": "user",
                    "cwd": str(other_repo),
                    "sessionId": "claude-other",
                    "message": {"role": "user", "content": "Never use tabs in other-app."},
                }
            )
            + "\n",
            encoding="utf-8",
        )

        disc = self.run_session_cli(
            "discover", "--project", str(repo), "--harness", "claude", "--format", "json", env=env
        )
        self.assertEqual(disc.returncode, 0, disc.stderr)
        data = json.loads(disc.stdout)
        self.assertEqual(len(data["sessions"]), 1)
        self.assertEqual(data["sessions"][0]["harness"], "claude")
        self.assertEqual(data["sessions"][0]["path"], str(matching_session))

        # --all-projects includes both
        disc_all = self.run_session_cli(
            "discover", "--all-projects", "--harness", "claude", "--format", "json", env=env
        )
        self.assertEqual(disc_all.returncode, 0, disc_all.stderr)
        self.assertEqual(len(json.loads(disc_all.stdout)["sessions"]), 2)

        # read skips isMeta and tool_use noise
        read_proc = self.run_session_cli(
            "read", "--project", str(repo), "--harness", "claude", "--format", "json", env=env
        )
        self.assertEqual(read_proc.returncode, 0, read_proc.stderr)
        read_data = json.loads(read_proc.stdout)
        self.assertEqual(len(read_data["sessions"]), 1)
        sess = read_data["sessions"][0]
        self.assertEqual(sess["session_id"], "claude-abc")
        self.assertEqual(len(sess["turns"]), 2)
        self.assertEqual(sess["turns"][0]["role"], "user")
        self.assertIn("--reuse-db", sess["turns"][0]["text"])
        self.assertEqual(sess["turns"][1]["role"], "assistant")
        self.assertEqual(sess["turns"][1]["text"], "Got it, using --reuse-db.")

    def test_discover_and_read_codex_across_codex_home_and_multiple_dot_folders(self):
        root, home, repo, other_repo, env = self.make_sandbox()

        # Standard ~/.codex (work), custom ~/.codex-personal, and custom $CODEX_HOME
        work_sess_dir = home / ".codex" / "sessions" / "2026" / "11" / "30"
        personal_sess_dir = home / ".codex-personal" / "sessions" / "2026" / "11" / "30"
        custom_codex_home = root / "custom-codex-home"
        custom_sess_dir = custom_codex_home / "sessions"
        for d in (work_sess_dir, personal_sess_dir, custom_sess_dir):
            d.mkdir(parents=True)
        env["CODEX_HOME"] = str(custom_codex_home)

        sub_dir = repo / "apps" / "billing"
        sub_dir.mkdir(parents=True)

        # Work session in repo root (response_item + duplicate event_msg)
        work_file = work_sess_dir / "rollout-work.jsonl"
        work_file.write_text(
            "\n".join(
                [
                    json.dumps({"type": "session_meta", "payload": {"id": "codex-work-1", "cwd": str(repo)}}),
                    json.dumps(
                        {
                            "type": "response_item",
                            "payload": {
                                "type": "message",
                                "role": "user",
                                "content": [
                                    {"type": "input_text", "text": "Never use float for money; always use Decimal."}
                                ],
                            },
                        }
                    ),
                    json.dumps(
                        {
                            "type": "event_msg",
                            "payload": {
                                "type": "user_message",
                                "message": "Never use float for money; always use Decimal.",
                            },
                        }
                    ),
                ]
            )
            + "\n",
            encoding="utf-8",
        )

        # Personal session inside repo subdirectory (apps/billing) -> must match repo filter
        personal_file = personal_sess_dir / "rollout-personal.jsonl"
        personal_file.write_text(
            "\n".join(
                [
                    json.dumps({"type": "session_meta", "payload": {"id": "codex-personal-1", "cwd": str(sub_dir)}}),
                    json.dumps(
                        {
                            "type": "event_msg",
                            "payload": {
                                "type": "user_message",
                                "message": "Always wrap billing writes in transaction.atomic().",
                            },
                        }
                    ),
                ]
            )
            + "\n",
            encoding="utf-8",
        )

        # Custom CODEX_HOME session matching repo, plus one unrelated session
        custom_match = custom_sess_dir / "rollout-custom.jsonl"
        custom_match.write_text(
            "\n".join(
                [
                    json.dumps({"type": "session_meta", "payload": {"id": "codex-custom-1", "cwd": str(repo)}}),
                    json.dumps(
                        {
                            "type": "response_item",
                            "payload": {
                                "type": "message",
                                "role": "user",
                                "content": [{"type": "input_text", "text": "Avoid any in TypeScript files."}],
                            },
                        }
                    ),
                ]
            )
            + "\n",
            encoding="utf-8",
        )
        unrelated = custom_sess_dir / "rollout-other.jsonl"
        unrelated.write_text(
            json.dumps({"type": "session_meta", "payload": {"id": "codex-other", "cwd": str(other_repo)}}) + "\n",
            encoding="utf-8",
        )

        read_proc = self.run_session_cli(
            "read", "--project", str(repo), "--harness", "codex", "--format", "json", env=env
        )
        self.assertEqual(read_proc.returncode, 0, read_proc.stderr)
        data = json.loads(read_proc.stdout)
        found_ids = {s["session_id"] for s in data["sessions"]}
        self.assertEqual(found_ids, {"codex-work-1", "codex-personal-1", "codex-custom-1"})

        # Verify duplicate consecutive event_msg was deduplicated in codex-work-1
        work_sess = next(s for s in data["sessions"] if s["session_id"] == "codex-work-1")
        self.assertEqual(len(work_sess["turns"]), 1)

    def test_discover_and_read_cursor_and_generic_explicit_paths(self):
        root, home, repo, _, env = self.make_sandbox()

        # Cursor agent-transcripts (.txt) + JSON chat
        encoded_repo = str(repo).replace("/", "-")
        cursor_dir = home / ".cursor" / "projects" / encoded_repo / "agent-transcripts"
        cursor_dir.mkdir(parents=True)
        cursor_txt = cursor_dir / "transcript-1.txt"
        cursor_txt.write_text(
            "User: Always use CSS Modules for component styling.\n"
            "Assistant: Understood.\n",
            encoding="utf-8",
        )

        # Explicit generic JSON and Markdown files
        notes_dir = root / "exported_sessions"
        notes_dir.mkdir()
        generic_json = notes_dir / "session.json"
        generic_json.write_text(
            json.dumps(
                {
                    "id": "export-42",
                    "cwd": str(repo),
                    "messages": [
                        {"role": "user", "content": "Never commit API secrets or tokens to git."},
                        {"role": "assistant", "content": "Will do."},
                    ],
                }
            ),
            encoding="utf-8",
        )
        generic_md = notes_dir / "notes.md"
        generic_md.write_text(
            "### User\nPrefer Python stdlib over third-party packages.\n",
            encoding="utf-8",
        )

        read_proc = self.run_session_cli(
            "read",
            "--project",
            str(repo),
            "--harness",
            "cursor",
            "--path",
            str(notes_dir),
            "--format",
            "json",
            env=env,
        )
        self.assertEqual(read_proc.returncode, 0, read_proc.stderr)
        data = json.loads(read_proc.stdout)
        harnesses = {s["harness"] for s in data["sessions"]}
        self.assertEqual(harnesses, {"cursor", "generic"})
        all_texts = [t["text"] for s in data["sessions"] for t in s["turns"]]
        self.assertTrue(any("CSS Modules" in text for text in all_texts))
        self.assertTrue(any("API secrets" in text for text in all_texts))
        self.assertTrue(any("Python stdlib" in text for text in all_texts))

    def test_graceful_handling_of_missing_and_malformed_session_files(self):
        root, _, repo, _, env = self.make_sandbox()
        bad_dir = root / "bad_sessions"
        bad_dir.mkdir()

        mixed_jsonl = bad_dir / "mixed.jsonl"
        mixed_jsonl.write_text(
            "{not valid json\n"
            "42\n"
            + json.dumps({"role": "user", "content": "Always run ruff before committing."})
            + "\n",
            encoding="utf-8",
        )
        broken_json = bad_dir / "broken.json"
        broken_json.write_text("{broken json", encoding="utf-8")
        missing_path = bad_dir / "does-not-exist.jsonl"

        read_proc = self.run_session_cli(
            "read",
            "--harness",
            "generic",
            "--path",
            str(mixed_jsonl),
            "--path",
            str(broken_json),
            "--path",
            str(missing_path),
            "--format",
            "json",
            env=env,
        )
        self.assertEqual(read_proc.returncode, 0, read_proc.stderr)
        data = json.loads(read_proc.stdout)
        self.assertTrue(any("does not exist" in w for w in data["warnings"]))
        self.assertTrue(any("Malformed JSON" in w for w in data["warnings"]))
        self.assertTrue(any("Skipped 2 malformed record(s)" in w for w in data["warnings"]))

        mixed_sess = next(s for s in data["sessions"] if s["path"] == str(mixed_jsonl))
        self.assertEqual(mixed_sess["malformed_lines"], 2)
        self.assertEqual(len(mixed_sess["turns"]), 1)
        self.assertIn("ruff", mixed_sess["turns"][0]["text"])

    # --- Suggestion, deduplication, override detection & read-only accept/reject flow ---

    def test_suggest_deduplicates_flags_overrides_and_never_auto_writes(self):
        _, home, repo, _, env = self.make_sandbox()
        billing_dir = repo / "apps" / "billing"
        billing_dir.mkdir(parents=True)

        # Seed existing root EXPECTATIONS.md
        self.assertEqual(
            self.run_init_cli(
                str(repo),
                "--category", "Testing",
                "--subject", "pytest-reuse-db",
                "--expectation", "Run pytest with --reuse-db.",
                env=env,
            ).returncode,
            0,
        )
        self.assertEqual(
            self.run_init_cli(
                str(repo),
                "--category", "Django",
                "--subject", "orm-queries",
                "--expectation", "Use select_related for foreign keys.",
                env=env,
            ).returncode,
            0,
        )
        root_exp = repo / "EXPECTATIONS.md"
        original_root_content = root_exp.read_text(encoding="utf-8")

        # Past Codex session containing:
        # 1) a duplicate of pytest-reuse-db
        # 2) an override of orm-queries scoped to apps/billing
        # 3) a brand-new CSS rule
        # 4) a question (should be ignored)
        codex_dir = home / ".codex" / "sessions"
        codex_dir.mkdir(parents=True)
        (codex_dir / "rollout-1.jsonl").write_text(
            "\n".join(
                [
                    json.dumps({"type": "session_meta", "payload": {"id": "codex-99", "cwd": str(repo)}}),
                    json.dumps(
                        {
                            "type": "event_msg",
                            "payload": {
                                "type": "user_message",
                                "message": "Please always run pytest with --reuse-db.",
                            },
                        }
                    ),
                    json.dumps(
                        {
                            "type": "event_msg",
                            "payload": {
                                "type": "user_message",
                                "message": (
                                    "In apps/billing, always wrap orm queries in transaction.atomic()."
                                ),
                            },
                        }
                    ),
                    json.dumps(
                        {
                            "type": "event_msg",
                            "payload": {
                                "type": "user_message",
                                "message": "Never use inline styles; prefer CSS Modules for styling.",
                            },
                        }
                    ),
                    json.dumps(
                        {
                            "type": "event_msg",
                            "payload": {
                                "type": "user_message",
                                "message": "Should we always use TypeScript?",
                            },
                        }
                    ),
                ]
            )
            + "\n",
            encoding="utf-8",
        )

        # Also pass a current-session rule via --text
        suggest_proc = self.run_session_cli(
            "suggest",
            "--target",
            str(repo),
            "--text",
            "From now on, never commit secrets or credentials to git.",
            "--format",
            "json",
            env=env,
        )
        self.assertEqual(suggest_proc.returncode, 0, suggest_proc.stderr)
        result = json.loads(suggest_proc.stdout)

        self.assertTrue(result["requires_confirmation"])
        self.assertEqual(result["sessions_analyzed"], 2)

        # 1. Duplicate of pytest-reuse-db was filtered out into skipped_duplicates
        self.assertTrue(
            any(d["existing_subject"] == "pytest-reuse-db" for d in result["skipped_duplicates"])
        )
        self.assertFalse(
            any(c["subject"] == "pytest-reuse-db" for c in result["candidates"])
        )

        # 2. Override of orm-queries in apps/billing is flagged with existing rule metadata
        override_cand = next(
            (c for c in result["candidates"] if c["subject"] == "orm-queries"), None
        )
        self.assertIsNotNone(override_cand)
        self.assertEqual(override_cand["status"], "override")
        self.assertEqual(override_cand["scope"], "apps/billing")
        self.assertEqual(override_cand["target_file"], "apps/billing/EXPECTATIONS.md")
        self.assertEqual(override_cand["existing"]["source"], "EXPECTATIONS.md")
        self.assertEqual(override_cand["provenance"]["harness"], "codex")
        self.assertEqual(override_cand["provenance"]["session_id"], "codex-99")

        # 3. New candidates from both current session and past session are surfaced
        new_cands = [c for c in result["candidates"] if c["status"] == "new"]
        self.assertGreaterEqual(len(new_cands), 2)
        self.assertTrue(any(c["category"] == "CSS" for c in new_cands))
        self.assertTrue(
            any(
                c["category"] == "Security"
                and c["provenance"]["harness"] == "current-session"
                for c in new_cands
            )
        )

        # 4. Question was ignored
        self.assertFalse(
            any("Should we always use TypeScript" in c["expectation"] for c in result["candidates"])
        )

        # 5. Strictly read-only: NO files were created or modified by `suggest`
        self.assertEqual(root_exp.read_text(encoding="utf-8"), original_root_content)
        self.assertFalse((billing_dir / "EXPECTATIONS.md").exists())

        # Markdown output also includes explicit confirmation notice and provenance
        md_proc = self.run_session_cli(
            "suggest",
            "--target",
            str(repo),
            "--text",
            "From now on, never commit secrets or credentials to git.",
            env=env,
        )
        self.assertEqual(md_proc.returncode, 0, md_proc.stderr)
        self.assertIn("No `EXPECTATIONS.md` files were modified.", md_proc.stdout)
        self.assertIn("potential override of `EXPECTATIONS.md`", md_proc.stdout)
        self.assertIn("Skipped Duplicates", md_proc.stdout)

        # 6. Explicit accept/reject flow: accept only the billing override, reject the CSS candidate
        accepted = override_cand
        rejected = next(c for c in new_cands if c["category"] == "CSS")

        apply_proc = self.run_init_cli(
            str(repo / accepted["scope"]),
            "--category", accepted["category"],
            "--subject", accepted["subject"],
            "--expectation", accepted["expectation"],
            env=env,
        )
        self.assertEqual(apply_proc.returncode, 0, apply_proc.stderr)

        # Accepted candidate was written; rejected candidate was never written
        self.assertTrue((billing_dir / "EXPECTATIONS.md").is_file())
        billing_text = (billing_dir / "EXPECTATIONS.md").read_text(encoding="utf-8")
        self.assertIn(f"- `{accepted['subject']}`: {accepted['expectation']}", billing_text)
        self.assertNotIn(rejected["subject"], billing_text)
        self.assertNotIn(rejected["subject"], root_exp.read_text(encoding="utf-8"))

    def test_suggest_uses_nearest_app_placement_and_requires_scope_confirmation(self):
        _, home, repo, _, env = self.make_sandbox()
        billing_services = repo / "apps" / "billing" / "services"
        billing_services.mkdir(parents=True)
        (repo / "apps" / "billing" / "apps.py").write_text("# billing\n", encoding="utf-8")
        invoice_file = billing_services / "invoices.py"
        invoice_file.write_text("# invoices\n", encoding="utf-8")
        global_file = home / ".expectations" / "EXPECTATIONS.md"

        suggest_proc = self.run_session_cli(
            "suggest",
            "--target", str(repo),
            "--no-discover",
            "--global-file", str(global_file),
            "--text", "In billing, always use Decimal for currency values.",
            "--text", "In apps/billing/services/invoices.py, always wrap writes in transaction.atomic().",
            "--text", "Never zip or compress files.",
            "--format", "json",
            env=env,
        )
        self.assertEqual(suggest_proc.returncode, 0, suggest_proc.stderr)
        data = json.loads(suggest_proc.stdout)

        # Must require BOTH accept/reject and global-vs-per-app scope confirmation, and write nothing
        self.assertTrue(data["requires_confirmation"])
        self.assertTrue(data["requires_scope_confirmation"])
        self.assertFalse(global_file.exists())
        self.assertFalse((repo / "EXPECTATIONS.md").exists())
        self.assertFalse((repo / "apps" / "billing" / "EXPECTATIONS.md").exists())

        by_text = {c["expectation"]: c for c in data["candidates"]}
        billing_name_cand = next(v for k, v in by_text.items() if "Decimal" in k)
        billing_path_cand = next(v for k, v in by_text.items() if "transaction.atomic" in k)
        zip_cand = next(v for k, v in by_text.items() if "zip" in k.lower())

        # Both app-specific rules placed in nearest owning app apps/billing (not root or deep subfolder)
        self.assertEqual(billing_name_cand["scope"], "apps/billing")
        self.assertEqual(billing_path_cand["scope"], "apps/billing")
        self.assertIn("global", billing_name_cand["scope_options"])
        self.assertIn("apps/billing", billing_name_cand["scope_options"])
        self.assertIn("global", zip_cand["scope_options"])

        # Markdown output explicitly reminds the user to confirm global vs per-app/per-project scope
        md_proc = self.run_session_cli(
            "suggest",
            "--target", str(repo),
            "--no-discover",
            "--global-file", str(global_file),
            "--text", "Never zip or compress files.",
            env=env,
        )
        self.assertEqual(md_proc.returncode, 0, md_proc.stderr)
        self.assertIn("globally", md_proc.stdout)
        self.assertIn("Scope choices (ask user before writing)", md_proc.stdout)

    def test_skill_markdown_documents_session_suggestion_and_explicit_confirmation(self):
        skill_text = (SKILL_DIR / "SKILL.md").read_text(encoding="utf-8")
        self.assertIn("session_expectations.py", skill_text)
        self.assertIn("Suggest Expectations from Current or Past Sessions", skill_text)
        self.assertIn("explicit user accept/reject", skill_text)
        self.assertIn("Never silently auto-write", skill_text)

    # --- Regression tests for H3, H4, H7 ---

    def test_h3_suggest_discovers_boundaries_once_and_memoizes_placement(self):
        _, home, repo, _, _ = self.make_sandbox()
        for app_name in ("billing", "inventory", "shipping"):
            app_dir = repo / "apps" / app_name
            app_dir.mkdir(parents=True)
            (app_dir / "apps.py").write_text(f"# {app_name}\n", encoding="utf-8")

        sess_mod = _load_session_module()
        init_mod = sess_mod._load_initialize_module()

        transcripts = [
            {
                "harness": "claude",
                "session_id": f"s-{idx}",
                "path": f"/tmp/s-{idx}.jsonl",
                "project_cwd": str(repo),
                "turns": [
                    {
                        "turn_index": 1,
                        "role": "user",
                        "text": (
                            "Always use Decimal in billing.\n"
                            "Never skip SKU checks in inventory.\n"
                            "Always cache shipping quotes.\n"
                            "Always use Decimal in billing.\n"
                        ),
                    }
                ],
            }
            for idx in range(5)
        ]

        global_file = home / ".expectations" / "EXPECTATIONS.md"
        with mock.patch.object(
            init_mod, "discover_app_boundaries", wraps=init_mod.discover_app_boundaries
        ) as discover_spy, mock.patch.object(
            init_mod, "recommend_placement", wraps=init_mod.recommend_placement
        ) as recommend_spy:
            result = sess_mod.extract_candidates_from_transcripts(
                transcripts=transcripts,
                target_dir=repo,
                repo_root=repo,
                global_file=global_file,
                init_mod=init_mod,
            )

        # discover_app_boundaries MUST be called only ONCE across all 20 directive clauses
        self.assertEqual(discover_spy.call_count, 1)
        # 3 distinct clauses repeated across 5 sessions -> memoized to only 3 recommend_placement calls
        self.assertEqual(recommend_spy.call_count, 3)
        self.assertEqual(len(result["candidates"]), 3)

    def test_h4_discovery_filters_dirs_skips_subagents_stops_at_limit_and_streams_turns(self):
        _, home, repo, other_repo, env = self.make_sandbox()
        sess_mod = _load_session_module()

        # 1. Claude: matching project dir with 5 sessions + subagents/*.jsonl, plus unrelated project dir
        encoded_repo = str(repo).replace("/", "-")
        encoded_other = str(other_repo).replace("/", "-")
        claude_proj = home / ".claude" / "projects" / encoded_repo
        claude_subagents = claude_proj / "subagents"
        claude_other = home / ".claude" / "projects" / encoded_other
        claude_subagents.mkdir(parents=True)
        claude_other.mkdir(parents=True)

        # Unrelated project session (must NEVER be opened/peeked)
        other_file = claude_other / "other.jsonl"
        other_file.write_text(
            json.dumps({"type": "user", "cwd": str(other_repo), "message": {"role": "user", "content": "hi"}}) + "\n",
            encoding="utf-8",
        )

        # Subagent session inside matching project dir (must NEVER be returned as top-level session)
        subagent_file = claude_subagents / "sub-1.jsonl"
        subagent_file.write_text(
            json.dumps({"type": "user", "cwd": str(repo), "message": {"role": "user", "content": "subagent"}}) + "\n",
            encoding="utf-8",
        )

        # 5 matching sessions with distinct mtimes (newest is sess-4)
        for idx in range(5):
            fpath = claude_proj / f"sess-{idx}.jsonl"
            fpath.write_text(
                json.dumps({"type": "user", "cwd": str(repo), "message": {"role": "user", "content": f"turn {idx}"}})
                + "\n",
                encoding="utf-8",
            )
            os.utime(fpath, (1_700_000_000 + idx * 100, 1_700_000_000 + idx * 100))
        # Give subagent an even newer mtime to ensure it is excluded by directory skipping, not limit
        os.utime(subagent_file, (1_700_010_000, 1_700_010_000))

        peeked_paths: list[Path] = []
        orig_peek = sess_mod._peek_session_cwd

        def _spy_peek(path: Path, max_lines: int = 30):
            peeked_paths.append(path)
            return orig_peek(path, max_lines=max_lines)

        old_home = os.environ.get("HOME")
        os.environ["HOME"] = str(home)
        try:
            with mock.patch.object(sess_mod, "_peek_session_cwd", side_effect=_spy_peek):
                disc = sess_mod.discover_sessions(
                    project=repo,
                    harness="claude",
                    limit=2,
                )
        finally:
            if old_home is not None:
                os.environ["HOME"] = old_home

        # Only 2 newest sessions returned, only 2 peeked (stopped at limit),
        # unrelated project dir and subagents/*.jsonl never peeked
        self.assertEqual(len(disc["sessions"]), 2)
        self.assertEqual([Path(s["path"]).name for s in disc["sessions"]], ["sess-4.jsonl", "sess-3.jsonl"])
        self.assertEqual(len(peeked_paths), 2)
        self.assertNotIn(other_file, peeked_paths)
        self.assertNotIn(subagent_file, peeked_paths)

        # 2. Codex YYYY/MM/DD pruning by max_age_days
        old_codex_dir = home / ".codex" / "sessions" / "2020" / "01" / "01"
        old_codex_dir.mkdir(parents=True)
        old_codex_file = old_codex_dir / "old.jsonl"
        old_codex_file.write_text(
            json.dumps({"type": "session_meta", "payload": {"id": "old-1", "cwd": str(repo)}}) + "\n",
            encoding="utf-8",
        )
        pruned_files = sess_mod._iter_codex_session_files(home / ".codex" / "sessions", max_age_days=30)
        self.assertEqual(pruned_files, [])

        # 3. parse_session_file streams, caps bytes, and keeps the LAST N turns
        big_jsonl = claude_proj / "big-stream.jsonl"
        lines = [
            json.dumps(
                {
                    "type": "user",
                    "cwd": str(repo),
                    "message": {"role": "user", "content": f"Rule number {i}: always keep turn {i}."},
                }
            )
            for i in range(1, 31)
        ]
        big_jsonl.write_text("\n".join(lines) + "\n", encoding="utf-8")

        # Keep last 5 turns
        parsed_last = sess_mod.parse_session_file(big_jsonl, harness="claude", max_turns=5)
        self.assertEqual(len(parsed_last["turns"]), 5)
        self.assertEqual([t["turn_index"] for t in parsed_last["turns"]], [26, 27, 28, 29, 30])

        # Cap bytes so only a small prefix is read and warning is emitted
        parsed_capped = sess_mod.parse_session_file(big_jsonl, harness="claude", max_turns=80, max_bytes=450)
        self.assertLess(len(parsed_capped["turns"]), 10)
        self.assertTrue(any("byte read cap" in w for w in parsed_capped["warnings"]))

    def test_h7_secret_redaction_strict_project_isolation_and_all_projects_warning(self):
        root, home, _, _, env = self.make_sandbox()
        sess_mod = _load_session_module()

        # 1. /Code/api MUST NOT match /Code/api-v2 or /Code/api-old
        api_repo = root / "Code" / "api"
        api_v2 = root / "Code" / "api-v2"
        api_old = root / "Code" / "api-old"
        for d in (api_repo, api_v2, api_old):
            d.mkdir(parents=True)
        subprocess.run(["git", "init", "--quiet", str(api_repo)], check=True)

        self.assertTrue(sess_mod._encoded_dir_matches_project(str(api_repo).replace("/", "-"), api_repo))
        self.assertFalse(sess_mod._encoded_dir_matches_project(str(api_v2).replace("/", "-"), api_repo))
        self.assertFalse(sess_mod._encoded_dir_matches_project(str(api_old).replace("/", "-"), api_repo))

        # 2. Session whose recorded cwd points at another project is excluded even inside matching dir
        claude_api_dir = home / ".claude" / "projects" / str(api_repo).replace("/", "-")
        claude_api_v2_dir = home / ".claude" / "projects" / str(api_v2).replace("/", "-")
        claude_api_dir.mkdir(parents=True)
        claude_api_v2_dir.mkdir(parents=True)

        wrong_cwd_session = claude_api_dir / "wrong-cwd.jsonl"
        wrong_cwd_session.write_text(
            json.dumps(
                {
                    "type": "user",
                    "cwd": str(api_v2),
                    "message": {"role": "user", "content": "Always use tabs in api-v2."},
                }
            )
            + "\n",
            encoding="utf-8",
        )
        v2_session = claude_api_v2_dir / "v2.jsonl"
        v2_session.write_text(
            json.dumps(
                {
                    "type": "user",
                    "cwd": str(api_v2),
                    "message": {"role": "user", "content": "Always use graphql in api-v2."},
                }
            )
            + "\n",
            encoding="utf-8",
        )

        # Matching session containing synthetic secrets of every pattern (assembled at runtime)
        secret_samples = [
            "sk-proj-" + "AbCdEfGhIjKlMnOpQrStUvWxYz123456",
            "ghp_" + "1234567890abcdef1234567890abcdef1234",
            "AKIA" + "IOSFODNN7EXAMPLE",
            "-".join(["xoxb", "123456789012", "123456789012", "abcdefghijklmnop"]),
            ".".join(
                [
                    "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9",
                    "eyJzdWIiOiIxMjM0NTY3ODkwIn0",
                    "dozjgNryP4J3jVmNHl0w5N_XgL0n3I9PlFUP0THsR8U",
                ]
            ),
            "SuperSecretPass123",
            "MIIEowIBAAKCAQEAnFakeKeyBody123456",
        ]
        secret_session = claude_api_dir / "real-api.jsonl"
        secret_session.write_text(
            json.dumps(
                {
                    "type": "user",
                    "cwd": str(api_repo),
                    "sessionId": "api-sec-1",
                    "message": {
                        "role": "user",
                        "content": (
                            f"Always rotate keys like {secret_samples[0]} and {secret_samples[1]}.\n"
                            f"Never hardcode {secret_samples[2]} or {secret_samples[3]} or {secret_samples[4]}.\n"
                            f"Never commit password={secret_samples[5]} to git.\n"
                            f"-----BEGIN RSA PRIVATE KEY-----\n{secret_samples[6]}\n-----END RSA PRIVATE KEY-----\n"
                        ),
                    },
                }
            )
            + "\n",
            encoding="utf-8",
        )

        # Discover for api_repo excludes wrong_cwd_session and v2_session
        disc = self.run_session_cli(
            "discover", "--project", str(api_repo), "--harness", "claude", "--format", "json", env=env
        )
        self.assertEqual(disc.returncode, 0, disc.stderr)
        disc_data = json.loads(disc.stdout)
        self.assertEqual([Path(s["path"]).name for s in disc_data["sessions"]], ["real-api.jsonl"])

        # Read output must redact ALL secrets
        read_proc = self.run_session_cli(
            "read", "--project", str(api_repo), "--harness", "claude", "--format", "json", env=env
        )
        self.assertEqual(read_proc.returncode, 0, read_proc.stderr)
        for secret in secret_samples:
            self.assertNotIn(secret, read_proc.stdout)
        self.assertIn("[REDACTED", read_proc.stdout)

        # Suggest output (both candidate expectation and provenance snippet) must redact ALL secrets
        suggest_proc = self.run_session_cli(
            "suggest",
            "--target", str(api_repo),
            "--project", str(api_repo),
            "--harness", "claude",
            "--text", f"Never commit token={secret_samples[1]} or {secret_samples[0]} in code.",
            "--format", "json",
            env=env,
        )
        self.assertEqual(suggest_proc.returncode, 0, suggest_proc.stderr)
        for secret in secret_samples:
            self.assertNotIn(secret, suggest_proc.stdout)
        self.assertIn("[REDACTED", suggest_proc.stdout)

        # 3. --all-projects emits an explicit warning in both stderr and JSON warnings
        all_proc = self.run_session_cli(
            "discover", "--all-projects", "--harness", "claude", "--format", "json", env=env
        )
        self.assertEqual(all_proc.returncode, 0, all_proc.stderr)
        self.assertIn("--all-projects", all_proc.stderr)
        all_data = json.loads(all_proc.stdout)
        self.assertTrue(any("--all-projects" in w for w in all_data["warnings"]))


if __name__ == "__main__":
    unittest.main()
