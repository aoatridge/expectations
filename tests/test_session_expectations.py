"""Verify multi-harness session discovery, reading, candidate suggestion, and accept/reject flow."""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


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


if __name__ == "__main__":
    unittest.main()
