"""End-to-end tests for bin/expectations-ctl and install.sh in isolated homes."""

import functools
import http.server
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path


REPO_ROOT = Path(__file__).parents[1].resolve()
CTL_PATH = REPO_ROOT / "bin" / "expectations-ctl"
INSTALL_SH_PATH = REPO_ROOT / "install.sh"


def snapshot_tree(root: Path) -> set[str]:
    """Return all relative paths (files, symlinks, dirs) under root."""
    entries: set[str] = set()
    if not root.exists():
        return entries
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        current = Path(dirpath)
        for name in dirnames:
            entries.add((current / name).relative_to(root).as_posix() + "/")
        for name in filenames:
            entries.add((current / name).relative_to(root).as_posix())
    return entries


class InstallerTests(unittest.TestCase):
    def make_sandbox(self, use_xdg: bool = False):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()
        home = root / "home"
        home.mkdir()
        env = os.environ.copy()
        env["HOME"] = str(home)
        if use_xdg:
            xdg = root / "xdg_data"
            xdg.mkdir()
            env["XDG_DATA_HOME"] = str(xdg)
        else:
            env.pop("XDG_DATA_HOME", None)
        return root, home, env

    def run_ctl(self, args: list[str], env: dict[str, str]):
        return subprocess.run(
            [sys.executable, str(CTL_PATH), *args],
            env=env,
            check=False,
            capture_output=True,
            text=True,
        )

    def test_auto_detection_symlink_and_zero_residue_uninstall(self):
        _, home, env = self.make_sandbox()
        # Only ~/.claude and ~/.codex exist; ~/.cursor does not.
        (home / ".claude").mkdir()
        (home / ".claude" / "CLAUDE.md").write_text("# user claude prompt\n", encoding="utf-8")
        (home / ".codex").mkdir()
        (home / ".codex" / "AGENTS.md").write_text("# user codex prompt\n", encoding="utf-8")

        before = snapshot_tree(home)

        install = self.run_ctl(["install"], env)
        self.assertEqual(install.returncode, 0, install.stderr)

        # Auto-detected harnesses installed; cursor not touched
        claude_target = home / ".claude" / "skills" / "initialize-expectations"
        codex_target = home / ".codex" / "skills" / "initialize-expectations"
        cursor_home = home / ".cursor"
        self.assertTrue(claude_target.is_symlink())
        self.assertTrue(codex_target.is_symlink())
        self.assertFalse(cursor_home.exists())
        self.assertTrue((claude_target / "SKILL.md").is_file())
        self.assertTrue((codex_target / "agents" / "openai.yaml").is_file())

        # Canonical store and CLI shim exist and work
        store = home / ".local" / "share" / "expectations"
        manifest_path = store / "manifest.json"
        shim = home / ".local" / "bin" / "expectations-ctl"
        self.assertTrue(manifest_path.is_file())
        self.assertTrue(shim.is_symlink())

        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        self.assertEqual(manifest["mode"], "symlink")
        self.assertEqual(manifest["version"], (REPO_ROOT / "VERSION").read_text(encoding="utf-8").strip())
        self.assertFalse(manifest["editable"])
        self.assertEqual(manifest["source"]["path"], str(REPO_ROOT))

        # Status via installed CLI shim reports ok
        status = subprocess.run(
            [str(shim), "status", "--json"],
            env=env,
            check=False,
            capture_output=True,
            text=True,
        )
        self.assertEqual(status.returncode, 0, status.stderr)
        status_data = json.loads(status.stdout)
        self.assertTrue(status_data["installed"])
        self.assertEqual(status_data["cli_shim"]["status"], "ok")
        self.assertEqual({t["harness"] for t in status_data["targets"]}, {"claude", "codex"})
        self.assertTrue(all(t["status"] == "ok" for t in status_data["targets"]))

        # Global prompt files untouched
        self.assertEqual((home / ".claude" / "CLAUDE.md").read_text(encoding="utf-8"), "# user claude prompt\n")
        self.assertEqual((home / ".codex" / "AGENTS.md").read_text(encoding="utf-8"), "# user codex prompt\n")

        # Zero-residue uninstall
        uninstall = self.run_ctl(["uninstall"], env)
        self.assertEqual(uninstall.returncode, 0, uninstall.stderr)

        after = snapshot_tree(home)
        self.assertEqual(after, before)
        self.assertEqual((home / ".claude" / "CLAUDE.md").read_text(encoding="utf-8"), "# user claude prompt\n")
        self.assertEqual((home / ".codex" / "AGENTS.md").read_text(encoding="utf-8"), "# user codex prompt\n")

    def test_auto_detection_fails_cleanly_when_no_harnesses_exist(self):
        _, home, env = self.make_sandbox()
        before = snapshot_tree(home)

        install = self.run_ctl(["install"], env)
        self.assertEqual(install.returncode, 2)
        self.assertIn("No supported harness directories detected", install.stderr)
        self.assertEqual(snapshot_tree(home), before)

    def test_dry_run_makes_no_changes_on_install_and_uninstall(self):
        _, home, env = self.make_sandbox()
        (home / ".claude").mkdir()
        before_install = snapshot_tree(home)

        dry_install = self.run_ctl(["install", "--dry-run"], env)
        self.assertEqual(dry_install.returncode, 0, dry_install.stderr)
        self.assertIn("[dry-run]", dry_install.stdout)
        self.assertEqual(snapshot_tree(home), before_install)

        # Real install, then dry-run uninstall
        real_install = self.run_ctl(["install"], env)
        self.assertEqual(real_install.returncode, 0, real_install.stderr)
        after_install = snapshot_tree(home)

        dry_uninstall = self.run_ctl(["uninstall", "--dry-run"], env)
        self.assertEqual(dry_uninstall.returncode, 0, dry_uninstall.stderr)
        self.assertIn("[dry-run]", dry_uninstall.stdout)
        self.assertEqual(snapshot_tree(home), after_install)

    def test_copy_mode_hashes_and_ownership_protection_with_force(self):
        root, home, env = self.make_sandbox(use_xdg=True)
        (home / ".claude").mkdir()
        before_home = snapshot_tree(home)
        xdg_dir = root / "xdg_data"
        before_xdg = snapshot_tree(xdg_dir)

        install = self.run_ctl(["install", "--mode", "copy", "--harnesses", "claude"], env)
        self.assertEqual(install.returncode, 0, install.stderr)

        target = home / ".claude" / "skills" / "initialize-expectations"
        self.assertTrue(target.is_dir())
        self.assertFalse(target.is_symlink())

        manifest_path = xdg_dir / "expectations" / "manifest.json"
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        self.assertEqual(manifest["mode"], "copy")
        self.assertIn("SKILL.md", manifest["targets"][0]["files"])
        self.assertIsNotNone(manifest["cli_shim"]["sha256"])

        # User modifies a copied file -> uninstall MUST fail closed without --force
        skill_md = target / "SKILL.md"
        skill_md.write_text(skill_md.read_text(encoding="utf-8") + "\n<!-- user edit -->\n", encoding="utf-8")

        refused = self.run_ctl(["uninstall"], env)
        self.assertEqual(refused.returncode, 2)
        self.assertIn("SKILL.md", refused.stderr)
        self.assertTrue(target.exists())
        self.assertTrue(manifest_path.exists())

        # With --force, uninstall succeeds and leaves zero residue
        forced = self.run_ctl(["uninstall", "--force"], env)
        self.assertEqual(forced.returncode, 0, forced.stderr)
        self.assertEqual(snapshot_tree(home), before_home)
        self.assertEqual(snapshot_tree(xdg_dir), before_xdg)

    def test_symlink_ownership_check_refuses_repointed_symlink_without_force(self):
        root, home, env = self.make_sandbox()
        (home / ".claude").mkdir()
        decoy = root / "decoy_skill"
        decoy.mkdir()

        install = self.run_ctl(["install", "--harnesses", "claude"], env)
        self.assertEqual(install.returncode, 0, install.stderr)

        target = home / ".claude" / "skills" / "initialize-expectations"
        target.unlink()
        os.symlink(str(decoy), str(target))

        refused = self.run_ctl(["uninstall"], env)
        self.assertEqual(refused.returncode, 2)
        self.assertIn("points to", refused.stderr)
        self.assertTrue(target.is_symlink())
        self.assertTrue((home / ".local" / "share" / "expectations" / "manifest.json").exists())

        forced = self.run_ctl(["uninstall", "--force"], env)
        self.assertEqual(forced.returncode, 0, forced.stderr)
        self.assertFalse(target.exists() or target.is_symlink())
        self.assertTrue(decoy.is_dir())

    def test_editable_all_and_custom_target_zero_residue(self):
        root, home, env = self.make_sandbox()
        custom_skills = root / "custom_harness" / "skills"
        before_home = snapshot_tree(home)

        install = self.run_ctl(
            [
                "install",
                "--all",
                "--target",
                f"grok-bot={custom_skills}",
                "--editable",
                str(REPO_ROOT),
            ],
            env,
        )
        self.assertEqual(install.returncode, 0, install.stderr)

        # All 3 known harnesses + custom target point directly to REPO_ROOT
        expected_skill = str(REPO_ROOT / "skills" / "initialize-expectations")
        for sub in (".claude", ".codex", ".cursor"):
            link = home / sub / "skills" / "initialize-expectations"
            self.assertTrue(link.is_symlink())
            self.assertEqual(os.readlink(link), expected_skill)

        custom_link = custom_skills / "initialize-expectations"
        self.assertTrue(custom_link.is_symlink())
        self.assertEqual(os.readlink(custom_link), expected_skill)

        shim = home / ".local" / "bin" / "expectations-ctl"
        self.assertEqual(os.readlink(shim), str(REPO_ROOT / "bin" / "expectations-ctl"))

        # Uninstall cleans up everything including installer-created harness dirs & custom dir
        uninstall = self.run_ctl(["uninstall"], env)
        self.assertEqual(uninstall.returncode, 0, uninstall.stderr)
        self.assertEqual(snapshot_tree(home), before_home)
        self.assertFalse((root / "custom_harness").exists())

    def test_install_sh_bootstrapper(self):
        _, home, env = self.make_sandbox()
        (home / ".cursor").mkdir()
        before = snapshot_tree(home)

        proc = subprocess.run(
            ["sh", str(INSTALL_SH_PATH), "--mode", "copy"],
            env=env,
            check=False,
            capture_output=True,
            text=True,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertTrue((home / ".cursor" / "skills" / "initialize-expectations" / "SKILL.md").is_file())

        uninstall = self.run_ctl(["uninstall"], env)
        self.assertEqual(uninstall.returncode, 0, uninstall.stderr)
        self.assertEqual(snapshot_tree(home), before)

    def test_print_global_instruction_via_ctl_and_never_auto_injected(self):
        _, home, env = self.make_sandbox()
        (home / ".claude").mkdir()
        (home / ".codex").mkdir()
        claude_md = home / ".claude" / "CLAUDE.md"
        codex_md = home / ".codex" / "AGENTS.md"
        claude_md.write_text("# existing claude\n", encoding="utf-8")
        codex_md.write_text("# existing codex\n", encoding="utf-8")

        # Install in copy mode so the installed shim itself is tested too
        install = self.run_ctl(["install", "--mode", "copy"], env)
        self.assertEqual(install.returncode, 0, install.stderr)
        self.assertNotIn("EXPECTATIONS.md files contain mandatory", install.stdout)

        shim = home / ".local" / "bin" / "expectations-ctl"
        for harness, expected_hint in (
            ("claude", "~/.claude/CLAUDE.md"),
            ("codex", "~/.codex/AGENTS.md"),
            ("cursor", "Cursor User Rules"),
            ("generic", "main system prompt"),
        ):
            with self.subTest(harness=harness):
                proc = subprocess.run(
                    [str(shim), "print-global-instruction", "--harness", harness],
                    env=env,
                    check=False,
                    capture_output=True,
                    text=True,
                )
                self.assertEqual(proc.returncode, 0, proc.stderr)
                self.assertIn("EXPECTATIONS.md files contain mandatory", proc.stdout)
                self.assertIn(expected_hint, proc.stdout)

        # Global prompt files must remain completely untouched
        self.assertEqual(claude_md.read_text(encoding="utf-8"), "# existing claude\n")
        self.assertEqual(codex_md.read_text(encoding="utf-8"), "# existing codex\n")

    def test_incremental_harnesses_unmanaged_conflict_and_sibling_preservation(self):
        _, home, env = self.make_sandbox()
        # Pre-populate user files in ~/.local/bin and ~/.claude/skills
        user_bin = home / ".local" / "bin"
        user_bin.mkdir(parents=True)
        other_tool = user_bin / "other-tool"
        other_tool.write_text("#!/bin/sh\necho hi\n", encoding="utf-8")

        claude_skills = home / ".claude" / "skills"
        claude_skills.mkdir(parents=True)
        other_skill = claude_skills / "other-skill"
        other_skill.mkdir()
        (other_skill / "SKILL.md").write_text("# other\n", encoding="utf-8")

        # Unmanaged pre-existing target blocks install without --force
        unmanaged = home / ".codex" / "skills" / "initialize-expectations"
        unmanaged.mkdir(parents=True)
        (unmanaged / "notes.txt").write_text("mine\n", encoding="utf-8")

        blocked = self.run_ctl(["install", "--harnesses", "codex"], env)
        self.assertEqual(blocked.returncode, 2)
        self.assertIn("unmanaged", blocked.stderr)
        self.assertTrue((unmanaged / "notes.txt").is_file())

        # Install claude first, then add codex with --force
        self.assertEqual(self.run_ctl(["install", "--harnesses", "claude"], env).returncode, 0)
        self.assertEqual(self.run_ctl(["install", "--harnesses", "codex", "--force"], env).returncode, 0)

        status = self.run_ctl(["status", "--json"], env)
        self.assertEqual(status.returncode, 0, status.stderr)
        data = json.loads(status.stdout)
        self.assertEqual({t["harness"] for t in data["targets"]}, {"claude", "codex"})

        # Uninstall removes both targets but preserves user's sibling files & dirs
        self.assertEqual(self.run_ctl(["uninstall"], env).returncode, 0)
        self.assertTrue(other_tool.is_file())
        self.assertTrue((other_skill / "SKILL.md").is_file())
        self.assertFalse((claude_skills / "initialize-expectations").exists())
        self.assertFalse(unmanaged.exists())

    def test_copy_mode_ignores_pycache_and_status_handles_uninstalled_and_corrupt_manifest(self):
        _, home, env = self.make_sandbox()
        # Status & uninstall when not installed
        not_installed = self.run_ctl(["status", "--json"], env)
        self.assertEqual(not_installed.returncode, 0)
        self.assertFalse(json.loads(not_installed.stdout)["installed"])
        noop_uninstall = self.run_ctl(["uninstall"], env)
        self.assertEqual(noop_uninstall.returncode, 0)

        # Install in copy mode and create transient __pycache__
        (home / ".claude").mkdir()
        before = snapshot_tree(home)
        self.assertEqual(self.run_ctl(["install", "--mode", "copy"], env).returncode, 0)
        pycache = home / ".claude" / "skills" / "initialize-expectations" / "scripts" / "__pycache__"
        pycache.mkdir()
        (pycache / "initialize_expectations.cpython-312.pyc").write_bytes(b"bytecode")

        # Status and uninstall should still treat target as clean ("ok")
        status = self.run_ctl(["status", "--json"], env)
        self.assertEqual(status.returncode, 0)
        self.assertEqual(json.loads(status.stdout)["targets"][0]["status"], "ok")

        uninstall = self.run_ctl(["uninstall"], env)
        self.assertEqual(uninstall.returncode, 0, uninstall.stderr)
        self.assertEqual(snapshot_tree(home), before)

        # Corrupt manifest fails closed
        manifest_path = home / ".local" / "share" / "expectations" / "manifest.json"
        manifest_path.parent.mkdir(parents=True)
        manifest_path.write_text("{not valid json", encoding="utf-8")
        corrupt = self.run_ctl(["status"], env)
        self.assertEqual(corrupt.returncode, 2)
        self.assertIn("Failed to read manifest", corrupt.stderr)

    # --- Phase 5: Update mechanism integration tests ---

    def make_git_source_pair(self, root: Path) -> tuple[Path, Path]:
        """Create a bare origin repo and a working clone seeded with the current toolkit."""
        bare = root / "origin.git"
        work = root / "work"
        subprocess.run(["git", "init", "--bare", "--quiet", str(bare)], check=True)
        subprocess.run(["git", "clone", "--quiet", str(bare), str(work)], check=True)
        subprocess.run(["git", "-C", str(work), "config", "user.email", "test@example.com"], check=True)
        subprocess.run(["git", "-C", str(work), "config", "user.name", "Test User"], check=True)
        subprocess.run(["git", "-C", str(work), "checkout", "-q", "-b", "main"], check=True)

        shutil.copy2(REPO_ROOT / "VERSION", work / "VERSION")
        (work / "bin").mkdir()
        shutil.copy2(REPO_ROOT / "bin" / "expectations-ctl", work / "bin" / "expectations-ctl")
        shutil.copytree(REPO_ROOT / "skills", work / "skills")

        subprocess.run(["git", "-C", str(work), "add", "."], check=True)
        subprocess.run(["git", "-C", str(work), "commit", "--quiet", "-m", "Initial 0.1.0"], check=True)
        subprocess.run(["git", "-C", str(work), "push", "--quiet", "-u", "origin", "main"], check=True)
        return bare, work

    def run_ctl_at(self, ctl_path: Path, args: list[str], env: dict[str, str]):
        return subprocess.run(
            [sys.executable, str(ctl_path), *args],
            env=env,
            check=False,
            capture_output=True,
            text=True,
        )

    def test_update_symlink_check_dry_run_apply_and_zero_residue_uninstall(self):
        root, home, env = self.make_sandbox()
        _, work = self.make_git_source_pair(root)
        (home / ".claude").mkdir()
        claude_md = home / ".claude" / "CLAUDE.md"
        claude_md.write_text("# user prompt\n", encoding="utf-8")
        before = snapshot_tree(home)

        work_ctl = work / "bin" / "expectations-ctl"
        install = self.run_ctl_at(work_ctl, ["install"], env)
        self.assertEqual(install.returncode, 0, install.stderr)

        shim = home / ".local" / "bin" / "expectations-ctl"
        # Push a new version 0.2.0 to origin
        (work / "VERSION").write_text("0.2.0\n", encoding="utf-8")
        skill_md = work / "skills" / "initialize-expectations" / "SKILL.md"
        skill_md.write_text(skill_md.read_text(encoding="utf-8") + "\n<!-- v0.2.0 -->\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(work), "add", "."], check=True)
        subprocess.run(["git", "-C", str(work), "commit", "--quiet", "-m", "Release 0.2.0"], check=True)
        subprocess.run(["git", "-C", str(work), "push", "--quiet", "origin", "main"], check=True)

        # --check reports update available without mutating files
        check = self.run_ctl_at(shim, ["update", "--check"], env)
        self.assertEqual(check.returncode, 0, check.stderr)
        self.assertIn("0.1.0", check.stdout)
        self.assertIn("0.2.0", check.stdout)
        self.assertIn("update available", check.stdout)
        target_skill = home / ".claude" / "skills" / "initialize-expectations" / "SKILL.md"
        self.assertNotIn("<!-- v0.2.0 -->", target_skill.read_text(encoding="utf-8"))

        # --dry-run reports plan without mutating files
        dry = self.run_ctl_at(shim, ["update", "--dry-run"], env)
        self.assertEqual(dry.returncode, 0, dry.stderr)
        self.assertIn("[dry-run] Would update expectations 0.1.0 -> 0.2.0", dry.stdout)
        self.assertNotIn("<!-- v0.2.0 -->", target_skill.read_text(encoding="utf-8"))

        # Real update swaps canonical store; symlink target serves new content immediately
        upd = self.run_ctl_at(shim, ["update"], env)
        self.assertEqual(upd.returncode, 0, upd.stderr)
        self.assertIn("Updated expectations 0.1.0 -> 0.2.0", upd.stdout)
        self.assertNotIn("EXPECTATIONS.md files contain mandatory", upd.stdout)
        self.assertIn("<!-- v0.2.0 -->", target_skill.read_text(encoding="utf-8"))

        # Second --check reports up to date
        check2 = self.run_ctl_at(shim, ["update", "--check"], env)
        self.assertEqual(check2.returncode, 0, check2.stderr)
        self.assertIn("up to date", check2.stdout)

        # Global prompt file untouched
        self.assertEqual(claude_md.read_text(encoding="utf-8"), "# user prompt\n")

        # Post-update uninstall leaves zero residue
        uninstall = self.run_ctl_at(shim, ["uninstall"], env)
        self.assertEqual(uninstall.returncode, 0, uninstall.stderr)
        self.assertEqual(snapshot_tree(home), before)

    def test_update_with_ref_tag_and_branch(self):
        root, home, env = self.make_sandbox()
        _, work = self.make_git_source_pair(root)
        (home / ".codex").mkdir()

        work_ctl = work / "bin" / "expectations-ctl"
        self.assertEqual(self.run_ctl_at(work_ctl, ["install"], env).returncode, 0)
        shim = home / ".local" / "bin" / "expectations-ctl"

        # Create a tagged release v0.3.0 on a separate branch
        subprocess.run(["git", "-C", str(work), "checkout", "-q", "-b", "release-0.3"], check=True)
        (work / "VERSION").write_text("0.3.0\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(work), "add", "VERSION"], check=True)
        subprocess.run(["git", "-C", str(work), "commit", "--quiet", "-m", "Release 0.3.0"], check=True)
        subprocess.run(["git", "-C", str(work), "tag", "v0.3.0"], check=True)
        subprocess.run(["git", "-C", str(work), "push", "--quiet", "origin", "release-0.3", "--tags"], check=True)

        upd = self.run_ctl_at(shim, ["update", "--ref", "v0.3.0"], env)
        self.assertEqual(upd.returncode, 0, upd.stderr)
        self.assertIn("Updated expectations 0.1.0 -> 0.3.0", upd.stdout)

        status = json.loads(self.run_ctl_at(shim, ["status", "--json"], env).stdout)
        self.assertEqual(status["version"], "0.3.0")
        self.assertEqual(status["source"]["git_ref"], "v0.3.0")

    def test_update_copy_mode_hash_mismatch_refusal_force_and_uninstall(self):
        root, home, env = self.make_sandbox()
        _, work = self.make_git_source_pair(root)
        (home / ".claude").mkdir()
        before = snapshot_tree(home)

        work_ctl = work / "bin" / "expectations-ctl"
        self.assertEqual(self.run_ctl_at(work_ctl, ["install", "--mode", "copy"], env).returncode, 0)
        shim = home / ".local" / "bin" / "expectations-ctl"

        # Push 0.2.0 to origin
        (work / "VERSION").write_text("0.2.0\n", encoding="utf-8")
        skill_md = work / "skills" / "initialize-expectations" / "SKILL.md"
        skill_md.write_text(skill_md.read_text(encoding="utf-8") + "\n<!-- copy v0.2.0 -->\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(work), "add", "."], check=True)
        subprocess.run(["git", "-C", str(work), "commit", "--quiet", "-m", "Release 0.2.0"], check=True)
        subprocess.run(["git", "-C", str(work), "push", "--quiet", "origin", "main"], check=True)

        # User edits copied SKILL.md -> update must refuse without --force
        copied_skill = home / ".claude" / "skills" / "initialize-expectations" / "SKILL.md"
        copied_skill.write_text(copied_skill.read_text(encoding="utf-8") + "\n<!-- local edit -->\n", encoding="utf-8")

        refused = self.run_ctl_at(shim, ["update"], env)
        self.assertEqual(refused.returncode, 2)
        self.assertIn("SKILL.md", refused.stderr)
        self.assertIn("<!-- local edit -->", copied_skill.read_text(encoding="utf-8"))

        # With --force, update overwrites and refreshes hashes
        forced = self.run_ctl_at(shim, ["update", "--force"], env)
        self.assertEqual(forced.returncode, 0, forced.stderr)
        self.assertIn("<!-- copy v0.2.0 -->", copied_skill.read_text(encoding="utf-8"))
        self.assertNotIn("<!-- local edit -->", copied_skill.read_text(encoding="utf-8"))

        # Post-update uninstall succeeds cleanly with zero residue
        uninstall = self.run_ctl_at(shim, ["uninstall"], env)
        self.assertEqual(uninstall.returncode, 0, uninstall.stderr)
        self.assertEqual(snapshot_tree(home), before)

    def test_update_editable_mode_and_ref_guard(self):
        root, home, env = self.make_sandbox()
        _, work = self.make_git_source_pair(root)
        (home / ".claude").mkdir()

        work_ctl = work / "bin" / "expectations-ctl"
        self.assertEqual(
            self.run_ctl_at(work_ctl, ["install", "--editable", str(work)], env).returncode,
            0,
        )
        shim = home / ".local" / "bin" / "expectations-ctl"

        # Editable update reports live checkout and refreshes manifest version
        (work / "VERSION").write_text("0.4.0\n", encoding="utf-8")
        check = self.run_ctl_at(shim, ["update", "--check"], env)
        self.assertEqual(check.returncode, 0, check.stderr)
        self.assertIn("Editable install tracks live checkout", check.stdout)

        upd = self.run_ctl_at(shim, ["update"], env)
        self.assertEqual(upd.returncode, 0, upd.stderr)
        self.assertIn("Editable symlink install is live", upd.stdout)
        status = json.loads(self.run_ctl_at(shim, ["status", "--json"], env).stdout)
        self.assertEqual(status["version"], "0.4.0")

        # --ref on editable install fails closed
        ref_err = self.run_ctl_at(shim, ["update", "--ref", "main"], env)
        self.assertEqual(ref_err.returncode, 2)
        self.assertIn("Cannot switch --ref on an editable install", ref_err.stderr)

    def test_update_fails_closed_when_fetched_payload_fails_self_validation(self):
        root, home, env = self.make_sandbox()
        _, work = self.make_git_source_pair(root)
        (home / ".claude").mkdir()

        work_ctl = work / "bin" / "expectations-ctl"
        self.assertEqual(self.run_ctl_at(work_ctl, ["install"], env).returncode, 0)
        shim = home / ".local" / "bin" / "expectations-ctl"

        # Push a broken initialize_expectations.py to origin
        (work / "VERSION").write_text("0.9.9\n", encoding="utf-8")
        bad_script = work / "skills" / "initialize-expectations" / "scripts" / "initialize_expectations.py"
        bad_script.write_text("def broken(:\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(work), "add", "."], check=True)
        subprocess.run(["git", "-C", str(work), "commit", "--quiet", "-m", "Broken payload"], check=True)
        subprocess.run(["git", "-C", str(work), "push", "--quiet", "origin", "main"], check=True)

        failed = self.run_ctl_at(shim, ["update"], env)
        self.assertEqual(failed.returncode, 2)
        self.assertIn("failed self-validation", failed.stderr)

        # Live install remains intact at 0.1.0
        status = json.loads(self.run_ctl_at(shim, ["status", "--json"], env).stdout)
        self.assertEqual(status["version"], "0.1.0")
        self.assertEqual(status["targets"][0]["status"], "ok")

    # --- Remote curl-pipe-sh installer tests ---

    def start_http_repo_server(self, directory: Path) -> str:
        """Serve directory over loopback HTTP for hermetic curl-pipe-sh testing."""
        class QuietHandler(http.server.SimpleHTTPRequestHandler):
            def log_message(self, format: str, *args) -> None:
                return

        handler = functools.partial(QuietHandler, directory=str(directory))
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()

        def _shutdown() -> None:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)

        self.addCleanup(_shutdown)
        return f"http://127.0.0.1:{port}"

    def test_curl_pipe_sh_remote_install_functional_and_zero_residue_uninstall(self):
        root, home, env = self.make_sandbox()
        tmp_dir = root / "tmp"
        tmp_dir.mkdir()
        env["TMPDIR"] = str(tmp_dir)

        (home / ".claude").mkdir()
        claude_md = home / ".claude" / "CLAUDE.md"
        claude_md.write_text("# user claude prompt\n", encoding="utf-8")
        before = snapshot_tree(home)

        base_url = self.start_http_repo_server(REPO_ROOT)
        env["EXPECTATIONS_RAW_BASE_URL"] = base_url

        # Simulate true `curl -sSL <url>/install.sh | sh` from an unrelated directory
        proc = subprocess.run(
            ["sh", "-c", f'curl -sSL "{base_url}/install.sh" | sh'],
            cwd=str(root),
            env=env,
            check=False,
            capture_output=True,
            text=True,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)

        # Zero leftover temp files from install.sh
        self.assertEqual(list(tmp_dir.iterdir()), [])

        # Installed shim, store, and skill target are present and functional
        shim = home / ".local" / "bin" / "expectations-ctl"
        self.assertTrue(shim.is_symlink())
        claude_skill = home / ".claude" / "skills" / "initialize-expectations"
        self.assertTrue(claude_skill.is_symlink())
        self.assertTrue((claude_skill / "SKILL.md").is_file())
        self.assertTrue((claude_skill / "agents" / "openai.yaml").is_file())
        self.assertTrue((claude_skill / "scripts" / "initialize_expectations.py").is_file())

        status = subprocess.run(
            [str(shim), "status", "--json"],
            env=env,
            check=False,
            capture_output=True,
            text=True,
        )
        self.assertEqual(status.returncode, 0, status.stderr)
        status_data = json.loads(status.stdout)
        self.assertTrue(status_data["installed"])
        self.assertEqual(status_data["source"]["kind"], "remote")
        self.assertIsNone(status_data["source"]["path"])
        self.assertEqual(status_data["source"]["raw_base_url"], base_url)
        self.assertEqual(status_data["source"]["remote_url"], "https://github.com/aoatridge/expectations.git")
        self.assertEqual(status_data["cli_shim"]["status"], "ok")
        self.assertEqual({t["harness"] for t in status_data["targets"]}, {"claude"})

        # Verify installed CLI subcommands work end-to-end
        instr = subprocess.run(
            [str(shim), "print-global-instruction", "--harness", "claude"],
            env=env,
            check=False,
            capture_output=True,
            text=True,
        )
        self.assertEqual(instr.returncode, 0, instr.stderr)
        self.assertIn("EXPECTATIONS.md files contain mandatory", instr.stdout)

        # Verify installed skill script works on a sample workspace
        workspace = root / "sample_ws"
        workspace.mkdir()
        init_script = claude_skill / "scripts" / "initialize_expectations.py"
        init_proc = subprocess.run(
            [
                sys.executable,
                str(init_script),
                ".",
                "--root",
                str(workspace),
                "--category",
                "Testing",
                "--subject",
                "smoke-rule",
                "--expectation",
                "Run unittest before finishing.",
            ],
            cwd=str(workspace),
            env=env,
            check=False,
            capture_output=True,
            text=True,
        )
        self.assertEqual(init_proc.returncode, 0, init_proc.stderr)
        self.assertTrue((workspace / "EXPECTATIONS.md").is_file())

        # Global prompt file untouched
        self.assertEqual(claude_md.read_text(encoding="utf-8"), "# user claude prompt\n")

        # One-command zero-residue uninstall via the installed shim itself
        uninstall = subprocess.run(
            [str(shim), "uninstall"],
            env=env,
            check=False,
            capture_output=True,
            text=True,
        )
        self.assertEqual(uninstall.returncode, 0, uninstall.stderr)
        self.assertEqual(snapshot_tree(home), before)
        self.assertEqual(claude_md.read_text(encoding="utf-8"), "# user claude prompt\n")

    def test_curl_pipe_sh_with_args_remote_update_and_standalone_script(self):
        root, home, env = self.make_sandbox()
        tmp_dir = root / "tmp"
        tmp_dir.mkdir()
        env["TMPDIR"] = str(tmp_dir)
        before = snapshot_tree(home)

        # Copy repo files to a mutable directory served over HTTP
        served = root / "served_repo"
        served.mkdir()
        shutil.copy2(REPO_ROOT / "install.sh", served / "install.sh")
        shutil.copy2(REPO_ROOT / "VERSION", served / "VERSION")
        (served / "bin").mkdir()
        shutil.copy2(REPO_ROOT / "bin" / "expectations-ctl", served / "bin" / "expectations-ctl")
        shutil.copytree(REPO_ROOT / "skills", served / "skills")

        base_url = self.start_http_repo_server(served)
        env["EXPECTATIONS_RAW_BASE_URL"] = base_url
        env["EXPECTATIONS_REMOTE_URL"] = ""

        # Pipe with arguments via `sh -s -- --all --mode copy`
        proc = subprocess.run(
            ["sh", "-c", f'curl -sSL "{base_url}/install.sh" | sh -s -- --all --mode copy'],
            cwd=str(root),
            env=env,
            check=False,
            capture_output=True,
            text=True,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(list(tmp_dir.iterdir()), [])

        shim = home / ".local" / "bin" / "expectations-ctl"
        self.assertTrue(shim.is_file())
        for sub in (".claude", ".codex", ".cursor"):
            self.assertTrue((home / sub / "skills" / "initialize-expectations" / "SKILL.md").is_file())

        # Bump served version and verify HTTP fallback update works
        (served / "VERSION").write_text("0.2.0\n", encoding="utf-8")
        upd = subprocess.run(
            [str(shim), "update"],
            env=env,
            check=False,
            capture_output=True,
            text=True,
        )
        self.assertEqual(upd.returncode, 0, upd.stderr)
        self.assertIn("Updated expectations 0.1.0 -> 0.2.0", upd.stdout)

        # Zero-residue uninstall
        uninstall = subprocess.run(
            [str(shim), "uninstall"],
            env=env,
            check=False,
            capture_output=True,
            text=True,
        )
        self.assertEqual(uninstall.returncode, 0, uninstall.stderr)
        self.assertEqual(snapshot_tree(home), before)

        # Standalone install.sh (not inside a clone) also fetches remotely
        standalone = root / "standalone_install.sh"
        shutil.copy2(REPO_ROOT / "install.sh", standalone)
        proc2 = subprocess.run(
            ["sh", str(standalone), "--harnesses", "cursor"],
            cwd=str(root),
            env=env,
            check=False,
            capture_output=True,
            text=True,
        )
        self.assertEqual(proc2.returncode, 0, proc2.stderr)
        self.assertEqual(list(tmp_dir.iterdir()), [])
        self.assertTrue((home / ".cursor" / "skills" / "initialize-expectations" / "SKILL.md").is_file())

        self.assertEqual(
            subprocess.run([str(shim), "uninstall"], env=env, check=False, capture_output=True, text=True).returncode,
            0,
        )
        self.assertEqual(snapshot_tree(home), before)

    def test_curl_pipe_sh_fails_closed_and_cleans_temp_dir_on_http_error(self):
        root, home, env = self.make_sandbox()
        tmp_dir = root / "tmp"
        tmp_dir.mkdir()
        env["TMPDIR"] = str(tmp_dir)
        (home / ".claude").mkdir()
        before = snapshot_tree(home)

        # Serve a directory that has install.sh but is missing bin/expectations-ctl (404)
        broken_served = root / "broken_repo"
        broken_served.mkdir()
        shutil.copy2(REPO_ROOT / "install.sh", broken_served / "install.sh")
        base_url = self.start_http_repo_server(broken_served)
        env["EXPECTATIONS_RAW_BASE_URL"] = base_url

        proc = subprocess.run(
            ["sh", "-c", f'curl -sSL "{base_url}/install.sh" | sh'],
            cwd=str(root),
            env=env,
            check=False,
            capture_output=True,
            text=True,
        )
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("failed to fetch", proc.stderr)
        self.assertEqual(list(tmp_dir.iterdir()), [])
        self.assertEqual(snapshot_tree(home), before)


if __name__ == "__main__":
    unittest.main()
