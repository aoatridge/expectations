"""End-to-end tests for bin/expectations-ctl and install.sh in isolated homes."""

import fcntl
import functools
import http.server
import importlib.machinery
import importlib.util
import json
import os
import pty
import select
import shutil
import subprocess
import sys
import tempfile
import termios
import threading
import time
import unittest
from pathlib import Path
from unittest import mock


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

    def run_ctl(self, args: list[str], env: dict[str, str], input_text: str | None = None):
        return subprocess.run(
            [sys.executable, str(CTL_PATH), *args],
            env=env,
            input=input_text,
            check=False,
            capture_output=True,
            text=True,
        )

    def run_ctl_at(
        self,
        ctl_path: Path,
        args: list[str],
        env: dict[str, str],
        input_text: str | None = None,
    ):
        return subprocess.run(
            [sys.executable, str(ctl_path), *args],
            env=env,
            input=input_text,
            check=False,
            capture_output=True,
            text=True,
        )

    def inspect_install_status(
        self,
        env: dict[str, str],
        ctl_path: Path | None = None,
    ) -> subprocess.CompletedProcess[str]:
        """Invoke the internal get_install_status() helper (not a CLI subcommand)."""
        target = ctl_path or CTL_PATH
        return subprocess.run(
            [
                sys.executable,
                "-B",
                "-c",
                (
                    "import importlib.machinery, importlib.util, json, sys; "
                    "loader = importlib.machinery.SourceFileLoader('ctl_mod', sys.argv[1]); "
                    "spec = importlib.util.spec_from_loader('ctl_mod', loader); "
                    "mod = importlib.util.module_from_spec(spec); "
                    "loader.exec_module(mod); "
                    "print(json.dumps(mod.get_install_status()))"
                ),
                str(target),
            ],
            env=env,
            check=False,
            capture_output=True,
            text=True,
        )

    def run_in_pty(
        self,
        cmd: list[str],
        env: dict[str, str],
        cwd: Path,
        responses: list[tuple[str, str]],
        timeout: float = 15.0,
    ) -> tuple[int, str]:
        """Run a command attached to a real controlling PTY (/dev/tty) and drive prompts."""
        master_fd, slave_fd = pty.openpty()

        def _preexec() -> None:
            os.setsid()
            fcntl.ioctl(slave_fd, termios.TIOCSCTTY, 0)

        proc = subprocess.Popen(
            cmd,
            cwd=str(cwd),
            env=env,
            stdin=slave_fd,
            stdout=slave_fd,
            stderr=slave_fd,
            preexec_fn=_preexec,
            close_fds=True,
        )
        os.close(slave_fd)

        output_chunks: list[str] = []
        resp_index = 0
        search_offset = 0
        deadline = time.monotonic() + timeout

        try:
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    proc.kill()
                    raise TimeoutError(
                        f"Timed out waiting for PTY command; output so far:\n{''.join(output_chunks)}"
                    )
                ready, _, _ = select.select([master_fd], [], [], min(0.1, remaining))
                if ready:
                    try:
                        data = os.read(master_fd, 4096)
                    except OSError:
                        data = b""
                    if not data:
                        break
                    output_chunks.append(data.decode("utf-8", errors="replace"))
                    full_out = "".join(output_chunks)
                    while resp_index < len(responses):
                        needle, reply = responses[resp_index]
                        pos = full_out.find(needle, search_offset)
                        if pos == -1:
                            break
                        os.write(master_fd, (reply + "\n").encode("utf-8"))
                        search_offset = pos + len(needle)
                        resp_index += 1
                elif proc.poll() is not None:
                    break
            rc = proc.wait(timeout=5)
        finally:
            os.close(master_fd)

        return rc, "".join(output_chunks)

    # --- CLI surface tests ---

    def test_cli_exposes_only_lifecycle_subcommands_and_no_path_flags(self):
        _, _, env = self.make_sandbox()
        help_proc = self.run_ctl(["--help"], env)
        self.assertEqual(help_proc.returncode, 0, help_proc.stderr)
        self.assertIn("{install,uninstall,update}", help_proc.stdout)
        self.assertNotIn("status", help_proc.stdout)

        # Removed subcommands must be rejected
        for removed in (
            "status",
            "print-global-instruction",
            "initialize",
            "index",
            "audit",
            "locate",
            "relocate",
            "resolve",
            "validate",
            "remove",
            "list",
            "discover",
            "read",
            "suggest",
        ):
            with self.subTest(subcommand=removed):
                proc = self.run_ctl([removed], env)
                self.assertNotEqual(proc.returncode, 0)

        # Removed path flags on install must be rejected
        for removed_flag in (
            ["install", "--harnesses", "claude"],
            ["install", "--all"],
            ["install", "--target", "custom=/tmp/x"],
        ):
            with self.subTest(args=removed_flag):
                proc = self.run_ctl(removed_flag, env)
                self.assertNotEqual(proc.returncode, 0)

    # --- Interactive prompt flow tests ---

    def test_interactive_accept_detected_defaults_and_zero_residue_uninstall(self):
        _, home, env = self.make_sandbox()
        (home / ".claude").mkdir()
        (home / ".claude" / "CLAUDE.md").write_text("# user claude prompt\n", encoding="utf-8")
        (home / ".codex").mkdir()
        (home / ".codex" / "AGENTS.md").write_text("# user codex prompt\n", encoding="utf-8")
        before = snapshot_tree(home)

        # Press Enter for every prompt:
        # Claude? [Y/n] -> "" (yes), folder -> "" (default), another? -> "" (done)
        # Codex? [Y/n] -> "" (yes), folder -> "" (default), another? -> "" (done)
        # Cursor? [y/N] -> "" (no)
        # Custom tool? -> "" (done)
        # Mode -> "" (symlink)
        # Proceed? [Y/n] -> "" (yes)
        answers = "\n" * 10
        install = self.run_ctl(["install"], env, input_text=answers)
        self.assertEqual(install.returncode, 0, install.stderr)
        self.assertIn("Install summary:", install.stdout)

        claude_target = home / ".claude" / "skills" / "expectations"
        codex_target = home / ".codex" / "skills" / "expectations"
        self.assertTrue(claude_target.is_symlink())
        self.assertTrue(codex_target.is_symlink())
        self.assertFalse((home / ".cursor").exists())

        # Global prompt files untouched and never auto-injected
        self.assertNotIn("EXPECTATIONS.md files contain mandatory", install.stdout)
        self.assertEqual((home / ".claude" / "CLAUDE.md").read_text(encoding="utf-8"), "# user claude prompt\n")
        self.assertEqual((home / ".codex" / "AGENTS.md").read_text(encoding="utf-8"), "# user codex prompt\n")

        uninstall = self.run_ctl(["uninstall"], env)
        self.assertEqual(uninstall.returncode, 0, uninstall.stderr)
        self.assertEqual(snapshot_tree(home), before)

    def test_interactive_two_codex_folders_work_and_personal_plus_zero_residue_uninstall(self):
        _, home, env = self.make_sandbox()
        # Simulate Alex's real setup: ~/.codex (work) + ~/.codex-personal (personal) + ~/.claude
        (home / ".claude").mkdir()
        (home / ".codex").mkdir()
        (home / ".codex" / "AGENTS.md").write_text("# work codex\n", encoding="utf-8")
        (home / ".codex-personal").mkdir()
        (home / ".codex-personal" / "AGENTS.md").write_text("# personal codex\n", encoding="utf-8")
        before = snapshot_tree(home)

        answers = "\n".join(
            [
                "y",                  # Claude Code? yes
                "",                   # default ~/.claude
                "",                   # another Claude folder? done
                "y",                  # Codex? yes
                "",                   # default ~/.codex (work)
                "~/.codex-personal",  # add second Codex folder (personal)
                "",                   # another Codex folder? done
                "n",                  # Cursor? no
                "",                   # another custom tool folder? done
                "1",                  # symlink mode
                "y",                  # proceed
            ]
        ) + "\n"
        install = self.run_ctl(["install"], env, input_text=answers)
        self.assertEqual(install.returncode, 0, install.stderr)

        claude_skill = home / ".claude" / "skills" / "expectations"
        codex_work = home / ".codex" / "skills" / "expectations"
        codex_personal = home / ".codex-personal" / "skills" / "expectations"

        for target in (claude_skill, codex_work, codex_personal):
            self.assertTrue(target.is_symlink(), f"Missing symlink at {target}")
            self.assertTrue((target / "SKILL.md").is_file())

        # Verify manifest & internal status track all three targets including both Codex locations
        status = self.inspect_install_status(env)
        self.assertEqual(status.returncode, 0, status.stderr)
        data = json.loads(status.stdout)
        self.assertTrue(data["installed"])
        target_paths = {t["path"] for t in data["targets"]}
        self.assertEqual(
            target_paths,
            {str(claude_skill), str(codex_work), str(codex_personal)},
        )
        self.assertEqual([t["harness"] for t in data["targets"]].count("codex"), 2)
        self.assertTrue(all(t["status"] == "ok" for t in data["targets"]))

        # Both AGENTS.md files completely untouched
        self.assertEqual((home / ".codex" / "AGENTS.md").read_text(encoding="utf-8"), "# work codex\n")
        self.assertEqual(
            (home / ".codex-personal" / "AGENTS.md").read_text(encoding="utf-8"),
            "# personal codex\n",
        )

        # Zero-residue uninstall removes all three targets cleanly
        uninstall = self.run_ctl(["uninstall"], env)
        self.assertEqual(uninstall.returncode, 0, uninstall.stderr)
        self.assertEqual(snapshot_tree(home), before)
        self.assertEqual((home / ".codex" / "AGENTS.md").read_text(encoding="utf-8"), "# work codex\n")
        self.assertEqual(
            (home / ".codex-personal" / "AGENTS.md").read_text(encoding="utf-8"),
            "# personal codex\n",
        )

    def test_interactive_custom_paths_comma_separated_and_extra_custom_tool(self):
        root, home, env = self.make_sandbox()
        custom_claude = root / "my-claude"
        custom_cursor_skills = root / "my-cursor" / "skills"
        custom_agent = root / "my-custom-agent"
        before_home = snapshot_tree(home)

        answers = "\n".join(
            [
                "y",                                      # Claude Code? yes
                str(custom_claude),                       # custom Claude path
                "",                                       # another Claude? done
                "y",                                      # Codex? yes
                "~/.codex-work, ~/.codex-personal/skills",  # comma-separated two Codex paths
                "n",                                      # another Codex? n also finishes cleanly
                "y",                                      # Cursor? yes
                str(custom_cursor_skills),                # path already ending in /skills
                "",                                       # another Cursor? done
                str(custom_agent),                        # extra custom tool folder
                "",                                       # another custom tool? done
                "copy",                                   # copy mode
                "y",                                      # proceed
            ]
        ) + "\n"

        install = self.run_ctl(["install"], env, input_text=answers)
        self.assertEqual(install.returncode, 0, install.stderr)

        expected_targets = [
            custom_claude / "skills" / "expectations",
            home / ".codex-work" / "skills" / "expectations",
            home / ".codex-personal" / "skills" / "expectations",
            custom_cursor_skills / "expectations",
            custom_agent / "skills" / "expectations",
        ]
        for target in expected_targets:
            self.assertTrue(target.is_dir(), f"Missing copied dir {target}")
            self.assertFalse(target.is_symlink())
            self.assertTrue((target / "SKILL.md").is_file())

        # Uninstall removes every custom target and all installer-created dirs
        uninstall = self.run_ctl(["uninstall"], env)
        self.assertEqual(uninstall.returncode, 0, uninstall.stderr)
        self.assertEqual(snapshot_tree(home), before_home)
        for created_root in (custom_claude, root / "my-cursor", custom_agent):
            self.assertFalse(created_root.exists(), f"Leftover directory {created_root}")

    def test_interactive_cancel_makes_no_changes(self):
        _, home, env = self.make_sandbox()
        (home / ".claude").mkdir()
        before = snapshot_tree(home)

        answers = "\n".join(["y", "", "", "n", "n", "", "1", "n"]) + "\n"
        proc = self.run_ctl(["install"], env, input_text=answers)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("Installation cancelled", proc.stdout)
        self.assertEqual(snapshot_tree(home), before)

    # --- Non-interactive / --yes & ownership tests ---

    def test_auto_detection_symlink_and_zero_residue_uninstall(self):
        _, home, env = self.make_sandbox()
        (home / ".claude").mkdir()
        (home / ".claude" / "CLAUDE.md").write_text("# user claude prompt\n", encoding="utf-8")
        (home / ".codex").mkdir()
        (home / ".codex" / "AGENTS.md").write_text("# user codex prompt\n", encoding="utf-8")
        before = snapshot_tree(home)

        install = self.run_ctl(["install", "--yes"], env)
        self.assertEqual(install.returncode, 0, install.stderr)

        claude_target = home / ".claude" / "skills" / "expectations"
        codex_target = home / ".codex" / "skills" / "expectations"
        self.assertTrue(claude_target.is_symlink())
        self.assertTrue(codex_target.is_symlink())
        self.assertFalse((home / ".cursor").exists())
        self.assertTrue((claude_target / "SKILL.md").is_file())
        self.assertTrue((codex_target / "agents" / "openai.yaml").is_file())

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

        status = self.inspect_install_status(env, shim)
        self.assertEqual(status.returncode, 0, status.stderr)
        status_data = json.loads(status.stdout)
        self.assertTrue(status_data["installed"])
        self.assertEqual(status_data["cli_shim"]["status"], "ok")
        self.assertEqual({t["harness"] for t in status_data["targets"]}, {"claude", "codex"})
        self.assertTrue(all(t["status"] == "ok" for t in status_data["targets"]))

        self.assertEqual((home / ".claude" / "CLAUDE.md").read_text(encoding="utf-8"), "# user claude prompt\n")
        self.assertEqual((home / ".codex" / "AGENTS.md").read_text(encoding="utf-8"), "# user codex prompt\n")

        uninstall = self.run_ctl(["uninstall"], env)
        self.assertEqual(uninstall.returncode, 0, uninstall.stderr)
        self.assertEqual(snapshot_tree(home), before)

    def test_auto_detection_fails_cleanly_when_no_harnesses_exist(self):
        _, home, env = self.make_sandbox()
        before = snapshot_tree(home)

        install = self.run_ctl(["install", "--yes"], env)
        self.assertEqual(install.returncode, 2)
        self.assertIn("No supported harness directories detected", install.stderr)
        self.assertEqual(snapshot_tree(home), before)

    def test_dry_run_makes_no_changes_on_install_and_uninstall(self):
        _, home, env = self.make_sandbox()
        (home / ".claude").mkdir()
        before_install = snapshot_tree(home)

        dry_install = self.run_ctl(["install", "--yes", "--dry-run"], env)
        self.assertEqual(dry_install.returncode, 0, dry_install.stderr)
        self.assertIn("[dry-run]", dry_install.stdout)
        self.assertEqual(snapshot_tree(home), before_install)

        real_install = self.run_ctl(["install", "--yes"], env)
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

        install = self.run_ctl(["install", "--yes", "--mode", "copy"], env)
        self.assertEqual(install.returncode, 0, install.stderr)

        target = home / ".claude" / "skills" / "expectations"
        self.assertTrue(target.is_dir())
        self.assertFalse(target.is_symlink())

        manifest_path = xdg_dir / "expectations" / "manifest.json"
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        self.assertEqual(manifest["mode"], "copy")
        self.assertIn("SKILL.md", manifest["targets"][0]["files"])
        self.assertIn("scripts/initialize_expectations.py", manifest["targets"][0]["files"])
        self.assertIn("scripts/session_expectations.py", manifest["targets"][0]["files"])
        self.assertIsNotNone(manifest["cli_shim"]["sha256"])

        skill_md = target / "SKILL.md"
        skill_md.write_text(skill_md.read_text(encoding="utf-8") + "\n<!-- user edit -->\n", encoding="utf-8")

        refused = self.run_ctl(["uninstall"], env)
        self.assertEqual(refused.returncode, 2)
        self.assertIn("SKILL.md", refused.stderr)
        self.assertTrue(target.exists())
        self.assertTrue(manifest_path.exists())

        forced = self.run_ctl(["uninstall", "--force"], env)
        self.assertEqual(forced.returncode, 0, forced.stderr)
        self.assertEqual(snapshot_tree(home), before_home)
        self.assertEqual(snapshot_tree(xdg_dir), before_xdg)

    def test_symlink_ownership_check_refuses_repointed_symlink_without_force(self):
        root, home, env = self.make_sandbox()
        (home / ".claude").mkdir()
        decoy = root / "decoy_skill"
        decoy.mkdir()

        install = self.run_ctl(["install", "--yes"], env)
        self.assertEqual(install.returncode, 0, install.stderr)

        target = home / ".claude" / "skills" / "expectations"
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

    def test_editable_interactive_all_and_custom_target_zero_residue(self):
        root, home, env = self.make_sandbox()
        custom_skills = root / "custom_harness" / "skills"
        before_home = snapshot_tree(home)

        answers = "\n".join(
            [
                "y", "", "",            # Claude default
                "y", "", "",            # Codex default
                "y", "", "",            # Cursor default
                str(custom_skills), "",  # custom harness
                "1",                    # symlink mode
                "y",                    # proceed
            ]
        ) + "\n"

        install = self.run_ctl(
            ["install", "--editable", str(REPO_ROOT)],
            env,
            input_text=answers,
        )
        self.assertEqual(install.returncode, 0, install.stderr)

        expected_skill = str(REPO_ROOT / "skills" / "expectations")
        for sub in (".claude", ".codex", ".cursor"):
            link = home / sub / "skills" / "expectations"
            self.assertTrue(link.is_symlink())
            self.assertEqual(os.readlink(link), expected_skill)

        custom_link = custom_skills / "expectations"
        self.assertTrue(custom_link.is_symlink())
        self.assertEqual(os.readlink(custom_link), expected_skill)

        shim = home / ".local" / "bin" / "expectations-ctl"
        self.assertEqual(os.readlink(shim), str(REPO_ROOT / "bin" / "expectations-ctl"))

        uninstall = self.run_ctl(["uninstall"], env)
        self.assertEqual(uninstall.returncode, 0, uninstall.stderr)
        self.assertEqual(snapshot_tree(home), before_home)
        self.assertFalse((root / "custom_harness").exists())

    def test_install_sh_bootstrapper(self):
        _, home, env = self.make_sandbox()
        (home / ".cursor").mkdir()
        before = snapshot_tree(home)

        proc = subprocess.run(
            ["sh", str(INSTALL_SH_PATH), "--yes", "--mode", "copy"],
            env=env,
            check=False,
            capture_output=True,
            text=True,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertTrue((home / ".cursor" / "skills" / "expectations" / "SKILL.md").is_file())

        uninstall = self.run_ctl(["uninstall"], env)
        self.assertEqual(uninstall.returncode, 0, uninstall.stderr)
        self.assertEqual(snapshot_tree(home), before)

    def test_incremental_harnesses_unmanaged_conflict_and_sibling_preservation(self):
        _, home, env = self.make_sandbox()
        user_bin = home / ".local" / "bin"
        user_bin.mkdir(parents=True)
        other_tool = user_bin / "other-tool"
        other_tool.write_text("#!/bin/sh\necho hi\n", encoding="utf-8")

        claude_skills = home / ".claude" / "skills"
        claude_skills.mkdir(parents=True)
        other_skill = claude_skills / "other-skill"
        other_skill.mkdir()
        (other_skill / "SKILL.md").write_text("# other\n", encoding="utf-8")

        unmanaged = home / ".codex" / "skills" / "expectations"
        unmanaged.mkdir(parents=True)
        (unmanaged / "notes.txt").write_text("mine\n", encoding="utf-8")

        # Attempting to install codex interactively without --force fails closed
        codex_only = "\n".join(["n", "y", "", "", "n", "", "1", "y"]) + "\n"
        blocked = self.run_ctl(["install"], env, input_text=codex_only)
        self.assertEqual(blocked.returncode, 2)
        self.assertIn("unmanaged", blocked.stderr)
        self.assertTrue((unmanaged / "notes.txt").is_file())

        # Install claude first, then add codex with --force
        claude_only = "\n".join(["y", "", "", "n", "n", "", "1", "y"]) + "\n"
        self.assertEqual(self.run_ctl(["install"], env, input_text=claude_only).returncode, 0)
        self.assertEqual(self.run_ctl(["install", "--force"], env, input_text=codex_only).returncode, 0)

        status = self.inspect_install_status(env)
        self.assertEqual(status.returncode, 0, status.stderr)
        data = json.loads(status.stdout)
        self.assertEqual({t["harness"] for t in data["targets"]}, {"claude", "codex"})

        self.assertEqual(self.run_ctl(["uninstall"], env).returncode, 0)
        self.assertTrue(other_tool.is_file())
        self.assertTrue((other_skill / "SKILL.md").is_file())
        self.assertFalse((claude_skills / "expectations").exists())
        self.assertFalse(unmanaged.exists())

    def test_copy_mode_ignores_pycache_and_status_handles_uninstalled_and_corrupt_manifest(self):
        _, home, env = self.make_sandbox()
        not_installed = self.inspect_install_status(env)
        self.assertEqual(not_installed.returncode, 0)
        self.assertFalse(json.loads(not_installed.stdout)["installed"])
        noop_uninstall = self.run_ctl(["uninstall"], env)
        self.assertEqual(noop_uninstall.returncode, 0)

        (home / ".claude").mkdir()
        before = snapshot_tree(home)
        self.assertEqual(self.run_ctl(["install", "--yes", "--mode", "copy"], env).returncode, 0)
        pycache = home / ".claude" / "skills" / "expectations" / "scripts" / "__pycache__"
        pycache.mkdir()
        (pycache / "initialize_expectations.cpython-312.pyc").write_bytes(b"bytecode")

        status = self.inspect_install_status(env)
        self.assertEqual(status.returncode, 0)
        self.assertEqual(json.loads(status.stdout)["targets"][0]["status"], "ok")

        uninstall = self.run_ctl(["uninstall"], env)
        self.assertEqual(uninstall.returncode, 0, uninstall.stderr)
        self.assertEqual(snapshot_tree(home), before)

        manifest_path = home / ".local" / "share" / "expectations" / "manifest.json"
        manifest_path.parent.mkdir(parents=True)
        manifest_path.write_text("{not valid json", encoding="utf-8")
        corrupt = self.inspect_install_status(env)
        self.assertNotEqual(corrupt.returncode, 0)
        self.assertIn("Failed to read manifest", corrupt.stderr)

    # --- Update mechanism integration tests ---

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

    def test_update_symlink_check_dry_run_apply_and_zero_residue_uninstall(self):
        root, home, env = self.make_sandbox()
        _, work = self.make_git_source_pair(root)
        (home / ".claude").mkdir()
        claude_md = home / ".claude" / "CLAUDE.md"
        claude_md.write_text("# user prompt\n", encoding="utf-8")
        before = snapshot_tree(home)

        work_ctl = work / "bin" / "expectations-ctl"
        install = self.run_ctl_at(work_ctl, ["install", "--yes"], env)
        self.assertEqual(install.returncode, 0, install.stderr)

        shim = home / ".local" / "bin" / "expectations-ctl"
        (work / "VERSION").write_text("0.2.0\n", encoding="utf-8")
        skill_md = work / "skills" / "expectations" / "SKILL.md"
        skill_md.write_text(skill_md.read_text(encoding="utf-8") + "\n<!-- v0.2.0 -->\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(work), "add", "."], check=True)
        subprocess.run(["git", "-C", str(work), "commit", "--quiet", "-m", "Release 0.2.0"], check=True)
        subprocess.run(["git", "-C", str(work), "push", "--quiet", "origin", "main"], check=True)

        check = self.run_ctl_at(shim, ["update", "--check"], env)
        self.assertEqual(check.returncode, 0, check.stderr)
        self.assertIn("0.1.0", check.stdout)
        self.assertIn("0.2.0", check.stdout)
        self.assertIn("update available", check.stdout)
        target_skill = home / ".claude" / "skills" / "expectations" / "SKILL.md"
        self.assertNotIn("<!-- v0.2.0 -->", target_skill.read_text(encoding="utf-8"))

        dry = self.run_ctl_at(shim, ["update", "--dry-run"], env)
        self.assertEqual(dry.returncode, 0, dry.stderr)
        self.assertIn("[dry-run] Would update expectations 0.1.0 -> 0.2.0", dry.stdout)
        self.assertNotIn("<!-- v0.2.0 -->", target_skill.read_text(encoding="utf-8"))

        upd = self.run_ctl_at(shim, ["update"], env)
        self.assertEqual(upd.returncode, 0, upd.stderr)
        self.assertIn("Updated expectations 0.1.0 -> 0.2.0", upd.stdout)
        self.assertNotIn("EXPECTATIONS.md files contain mandatory", upd.stdout)
        self.assertIn("<!-- v0.2.0 -->", target_skill.read_text(encoding="utf-8"))

        check2 = self.run_ctl_at(shim, ["update", "--check"], env)
        self.assertEqual(check2.returncode, 0, check2.stderr)
        self.assertIn("up to date", check2.stdout)

        self.assertEqual(claude_md.read_text(encoding="utf-8"), "# user prompt\n")

        uninstall = self.run_ctl_at(shim, ["uninstall"], env)
        self.assertEqual(uninstall.returncode, 0, uninstall.stderr)
        self.assertEqual(snapshot_tree(home), before)

    def test_update_with_ref_tag_and_branch(self):
        root, home, env = self.make_sandbox()
        _, work = self.make_git_source_pair(root)
        (home / ".codex").mkdir()

        work_ctl = work / "bin" / "expectations-ctl"
        self.assertEqual(self.run_ctl_at(work_ctl, ["install", "--yes"], env).returncode, 0)
        shim = home / ".local" / "bin" / "expectations-ctl"

        subprocess.run(["git", "-C", str(work), "checkout", "-q", "-b", "release-0.3"], check=True)
        (work / "VERSION").write_text("0.3.0\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(work), "add", "VERSION"], check=True)
        subprocess.run(["git", "-C", str(work), "commit", "--quiet", "-m", "Release 0.3.0"], check=True)
        subprocess.run(["git", "-C", str(work), "tag", "v0.3.0"], check=True)
        subprocess.run(["git", "-C", str(work), "push", "--quiet", "origin", "release-0.3", "--tags"], check=True)

        upd = self.run_ctl_at(shim, ["update", "--ref", "v0.3.0"], env)
        self.assertEqual(upd.returncode, 0, upd.stderr)
        self.assertIn("Updated expectations 0.1.0 -> 0.3.0", upd.stdout)

        status = json.loads(self.inspect_install_status(env, shim).stdout)
        self.assertEqual(status["version"], "0.3.0")
        self.assertEqual(status["source"]["git_ref"], "v0.3.0")

    def test_update_copy_mode_hash_mismatch_refusal_force_and_uninstall(self):
        root, home, env = self.make_sandbox()
        _, work = self.make_git_source_pair(root)
        (home / ".claude").mkdir()
        before = snapshot_tree(home)

        work_ctl = work / "bin" / "expectations-ctl"
        self.assertEqual(self.run_ctl_at(work_ctl, ["install", "--yes", "--mode", "copy"], env).returncode, 0)
        shim = home / ".local" / "bin" / "expectations-ctl"

        (work / "VERSION").write_text("0.2.0\n", encoding="utf-8")
        skill_md = work / "skills" / "expectations" / "SKILL.md"
        skill_md.write_text(skill_md.read_text(encoding="utf-8") + "\n<!-- copy v0.2.0 -->\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(work), "add", "."], check=True)
        subprocess.run(["git", "-C", str(work), "commit", "--quiet", "-m", "Release 0.2.0"], check=True)
        subprocess.run(["git", "-C", str(work), "push", "--quiet", "origin", "main"], check=True)

        copied_skill = home / ".claude" / "skills" / "expectations" / "SKILL.md"
        copied_skill.write_text(copied_skill.read_text(encoding="utf-8") + "\n<!-- local edit -->\n", encoding="utf-8")

        refused = self.run_ctl_at(shim, ["update"], env)
        self.assertEqual(refused.returncode, 2)
        self.assertIn("SKILL.md", refused.stderr)
        self.assertIn("<!-- local edit -->", copied_skill.read_text(encoding="utf-8"))

        forced = self.run_ctl_at(shim, ["update", "--force"], env)
        self.assertEqual(forced.returncode, 0, forced.stderr)
        self.assertIn("<!-- copy v0.2.0 -->", copied_skill.read_text(encoding="utf-8"))
        self.assertNotIn("<!-- local edit -->", copied_skill.read_text(encoding="utf-8"))

        uninstall = self.run_ctl_at(shim, ["uninstall"], env)
        self.assertEqual(uninstall.returncode, 0, uninstall.stderr)
        self.assertEqual(snapshot_tree(home), before)

    def test_update_editable_mode_and_ref_guard(self):
        root, home, env = self.make_sandbox()
        _, work = self.make_git_source_pair(root)
        (home / ".claude").mkdir()

        work_ctl = work / "bin" / "expectations-ctl"
        self.assertEqual(
            self.run_ctl_at(work_ctl, ["install", "--yes", "--editable", str(work)], env).returncode,
            0,
        )
        shim = home / ".local" / "bin" / "expectations-ctl"

        (work / "VERSION").write_text("0.4.0\n", encoding="utf-8")
        check = self.run_ctl_at(shim, ["update", "--check"], env)
        self.assertEqual(check.returncode, 0, check.stderr)
        self.assertIn("Editable install tracks live checkout", check.stdout)

        upd = self.run_ctl_at(shim, ["update"], env)
        self.assertEqual(upd.returncode, 0, upd.stderr)
        self.assertIn("Editable symlink install is live", upd.stdout)
        status = json.loads(self.inspect_install_status(env, shim).stdout)
        self.assertEqual(status["version"], "0.4.0")

        ref_err = self.run_ctl_at(shim, ["update", "--ref", "main"], env)
        self.assertEqual(ref_err.returncode, 2)
        self.assertIn("Cannot switch --ref on an editable install", ref_err.stderr)

    def test_update_fails_closed_when_fetched_payload_fails_self_validation(self):
        root, home, env = self.make_sandbox()
        _, work = self.make_git_source_pair(root)
        (home / ".claude").mkdir()

        work_ctl = work / "bin" / "expectations-ctl"
        self.assertEqual(self.run_ctl_at(work_ctl, ["install", "--yes"], env).returncode, 0)
        shim = home / ".local" / "bin" / "expectations-ctl"

        (work / "VERSION").write_text("0.9.9\n", encoding="utf-8")
        bad_script = work / "skills" / "expectations" / "scripts" / "initialize_expectations.py"
        bad_script.write_text("def broken(:\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(work), "add", "."], check=True)
        subprocess.run(["git", "-C", str(work), "commit", "--quiet", "-m", "Broken payload"], check=True)
        subprocess.run(["git", "-C", str(work), "push", "--quiet", "origin", "main"], check=True)

        failed = self.run_ctl_at(shim, ["update"], env)
        self.assertEqual(failed.returncode, 2)
        self.assertIn("failed self-validation", failed.stderr)

        status = json.loads(self.inspect_install_status(env, shim).stdout)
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

    def test_curl_pipe_sh_interactive_via_dev_tty_with_two_codex_folders(self):
        root, home, env = self.make_sandbox()
        tmp_dir = root / "tmp"
        tmp_dir.mkdir()
        env["TMPDIR"] = str(tmp_dir)
        env.pop("EXPECTATIONS_NO_TTY", None)

        (home / ".claude").mkdir()
        (home / ".codex").mkdir()
        (home / ".codex-personal").mkdir()
        before = snapshot_tree(home)

        base_url = self.start_http_repo_server(REPO_ROOT)
        env["EXPECTATIONS_RAW_BASE_URL"] = base_url

        # Drive true `curl -fsSL <url>/install.sh | sh` over a real PTY (/dev/tty)
        rc, output = self.run_in_pty(
            ["sh", "-c", f'curl -fsSL "{base_url}/install.sh" | sh'],
            env=env,
            cwd=root,
            responses=[
                ("Install for Claude Code?", ""),
                ("Claude Code folder (press Enter for ~/.claude, or type a path):", ""),
                ("Alternative Claude Code folder (optional — type a path, or Enter to continue):", ""),
                ("Install for Codex?", ""),
                ("Codex folder (press Enter for ~/.codex, or type a path):", ""),
                ("Alternative Codex folder (optional — type a path, or Enter to continue):", "~/.codex-personal"),
                ("Alternative Codex folder (optional — type a path, or Enter to continue):", ""),
                ("Install for Cursor?", ""),
                ("Add another custom tool folder?", ""),
                ("Install mode", "1"),
                ("Proceed with installation?", "y"),
            ],
        )
        self.assertEqual(rc, 0, output)
        self.assertEqual(list(tmp_dir.iterdir()), [])

        claude_skill = home / ".claude" / "skills" / "expectations"
        codex_work = home / ".codex" / "skills" / "expectations"
        codex_personal = home / ".codex-personal" / "skills" / "expectations"
        for target in (claude_skill, codex_work, codex_personal):
            self.assertTrue(target.is_symlink(), f"Missing symlink {target}")
            self.assertTrue((target / "SKILL.md").is_file())

        shim = home / ".local" / "bin" / "expectations-ctl"
        status = self.inspect_install_status(env, shim)
        self.assertEqual(status.returncode, 0, status.stderr)
        status_data = json.loads(status.stdout)
        self.assertEqual(status_data["source"]["kind"], "remote")
        self.assertEqual(
            {t["path"] for t in status_data["targets"]},
            {str(claude_skill), str(codex_work), str(codex_personal)},
        )

        # Zero-residue uninstall via installed shim removes all targets including custom Codex
        uninstall = subprocess.run(
            [str(shim), "uninstall"],
            env=env,
            check=False,
            capture_output=True,
            text=True,
        )
        self.assertEqual(uninstall.returncode, 0, uninstall.stderr)
        self.assertEqual(snapshot_tree(home), before)

    def test_curl_pipe_sh_non_interactive_fallback_without_tty(self):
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

        # start_new_session=True detaches /dev/tty to simulate headless CI `curl | sh`
        proc = subprocess.run(
            ["sh", "-c", f'curl -fsSL "{base_url}/install.sh" | sh'],
            cwd=str(root),
            env=env,
            start_new_session=True,
            check=False,
            capture_output=True,
            text=True,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(list(tmp_dir.iterdir()), [])

        shim = home / ".local" / "bin" / "expectations-ctl"
        self.assertTrue(shim.is_symlink())
        claude_skill = home / ".claude" / "skills" / "expectations"
        self.assertTrue(claude_skill.is_symlink())
        self.assertTrue((claude_skill / "SKILL.md").is_file())
        self.assertTrue((claude_skill / "agents" / "openai.yaml").is_file())
        self.assertTrue((claude_skill / "scripts" / "initialize_expectations.py").is_file())
        session_script = claude_skill / "scripts" / "session_expectations.py"
        self.assertTrue(session_script.is_file())
        self.assertTrue(os.access(session_script, os.X_OK))
        session_import = subprocess.run(
            [
                sys.executable,
                "-B",
                "-c",
                (
                    "import importlib.util, sys; "
                    "spec = importlib.util.spec_from_file_location('sess', sys.argv[1]); "
                    "mod = importlib.util.module_from_spec(spec); "
                    "spec.loader.exec_module(mod); "
                    "assert callable(mod.discover_sessions)"
                ),
                str(session_script),
            ],
            env=env,
            check=False,
            capture_output=True,
            text=True,
        )
        self.assertEqual(session_import.returncode, 0, session_import.stderr)

        status = self.inspect_install_status(env, shim)
        self.assertEqual(status.returncode, 0, status.stderr)
        status_data = json.loads(status.stdout)
        self.assertTrue(status_data["installed"])
        self.assertEqual(status_data["source"]["kind"], "remote")
        self.assertIsNone(status_data["source"]["path"])
        self.assertEqual(status_data["source"]["raw_base_url"], base_url)
        self.assertEqual(status_data["source"]["remote_url"], "https://github.com/aoatridge/expectations.git")
        self.assertEqual(status_data["cli_shim"]["status"], "ok")
        self.assertEqual({t["harness"] for t in status_data["targets"]}, {"claude"})

        # Installed internal skill module works on a sample workspace
        workspace = root / "sample_ws"
        workspace.mkdir()
        init_script = claude_skill / "scripts" / "initialize_expectations.py"
        init_proc = subprocess.run(
            [
                sys.executable,
                "-B",
                "-c",
                (
                    "import importlib.util, sys; from pathlib import Path; "
                    "spec = importlib.util.spec_from_file_location('init', sys.argv[1]); "
                    "mod = importlib.util.module_from_spec(spec); "
                    "spec.loader.exec_module(mod); "
                    "ws = Path(sys.argv[2]); "
                    "mod.initialize(ws, 'smoke-rule', 'Run unittest before finishing.', 'Testing', root=ws)"
                ),
                str(init_script),
                str(workspace),
            ],
            cwd=str(workspace),
            env=env,
            check=False,
            capture_output=True,
            text=True,
        )
        self.assertEqual(init_proc.returncode, 0, init_proc.stderr)
        self.assertTrue((workspace / "EXPECTATIONS.md").is_file())

        self.assertEqual(claude_md.read_text(encoding="utf-8"), "# user claude prompt\n")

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

    def test_curl_pipe_sh_with_yes_flag_remote_update_and_standalone_script(self):
        root, home, env = self.make_sandbox()
        tmp_dir = root / "tmp"
        tmp_dir.mkdir()
        env["TMPDIR"] = str(tmp_dir)
        (home / ".claude").mkdir()
        (home / ".codex").mkdir()
        before = snapshot_tree(home)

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

        # Pipe with --yes --mode copy
        proc = subprocess.run(
            ["sh", "-c", f'curl -fsSL "{base_url}/install.sh" | sh -s -- --yes --mode copy'],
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
        for sub in (".claude", ".codex"):
            self.assertTrue((home / sub / "skills" / "expectations" / "SKILL.md").is_file())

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

        uninstall = subprocess.run(
            [str(shim), "uninstall"],
            env=env,
            check=False,
            capture_output=True,
            text=True,
        )
        self.assertEqual(uninstall.returncode, 0, uninstall.stderr)
        self.assertEqual(snapshot_tree(home), before)

        # Standalone install.sh (not inside a clone) accepts piped interactive answers
        standalone = root / "standalone_install.sh"
        shutil.copy2(REPO_ROOT / "install.sh", standalone)
        cursor_only = "\n".join(["n", "n", "y", "", "", "", "1", "y"]) + "\n"
        proc2 = subprocess.run(
            ["sh", str(standalone)],
            cwd=str(root),
            env=env,
            input=cursor_only,
            check=False,
            capture_output=True,
            text=True,
        )
        self.assertEqual(proc2.returncode, 0, proc2.stderr)
        self.assertEqual(list(tmp_dir.iterdir()), [])
        self.assertTrue((home / ".cursor" / "skills" / "expectations" / "SKILL.md").is_file())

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

        broken_served = root / "broken_repo"
        broken_served.mkdir()
        shutil.copy2(REPO_ROOT / "install.sh", broken_served / "install.sh")
        base_url = self.start_http_repo_server(broken_served)
        env["EXPECTATIONS_RAW_BASE_URL"] = base_url

        proc = subprocess.run(
            ["sh", "-c", f'curl -fsSL "{base_url}/install.sh" | sh -s -- --yes'],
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

    def test_uninstall_never_deletes_user_global_expectations_file(self):
        _, home, env = self.make_sandbox()
        (home / ".claude").mkdir()
        global_exp = home / ".expectations" / "EXPECTATIONS.md"
        global_exp.parent.mkdir(parents=True)
        global_content = (
            "# Expectations\n\n"
            "## Files\n\n"
            "- `no-zip`: Never zip or compress files.\n"
        )
        global_exp.write_text(global_content, encoding="utf-8")
        before = snapshot_tree(home)

        install = self.run_ctl(["install", "--yes"], env)
        self.assertEqual(install.returncode, 0, install.stderr)
        shim = home / ".local" / "bin" / "expectations-ctl"

        uninstall = self.run_ctl_at(shim, ["uninstall"], env)
        self.assertEqual(uninstall.returncode, 0, uninstall.stderr)
        self.assertTrue(global_exp.is_file())
        self.assertEqual(global_exp.read_text(encoding="utf-8"), global_content)
        self.assertEqual(snapshot_tree(home), before)

    # --- Regression tests for H6 ---

    def _load_ctl_module(self):
        loader = importlib.machinery.SourceFileLoader("expectations_ctl_mod", str(CTL_PATH))
        spec = importlib.util.spec_from_loader(loader.name, loader)
        module = importlib.util.module_from_spec(spec)
        loader.exec_module(module)
        return module

    def test_h6_remote_install_updates_without_git_and_falls_back_on_failed_clone_and_uses_shallow_clone(self):
        root, home, env = self.make_sandbox()
        tmp_dir = root / "tmp"
        tmp_dir.mkdir()
        env["TMPDIR"] = str(tmp_dir)
        (home / ".claude").mkdir()

        served = root / "served_repo"
        served.mkdir()
        shutil.copy2(REPO_ROOT / "install.sh", served / "install.sh")
        shutil.copy2(REPO_ROOT / "VERSION", served / "VERSION")
        (served / "bin").mkdir()
        shutil.copy2(REPO_ROOT / "bin" / "expectations-ctl", served / "bin" / "expectations-ctl")
        shutil.copytree(REPO_ROOT / "skills", served / "skills")

        base_url = self.start_http_repo_server(served)
        env["EXPECTATIONS_RAW_BASE_URL"] = base_url
        # Intentionally leave EXPECTATIONS_REMOTE_URL unset so install.sh records default REMOTE_GIT_URL!
        env.pop("EXPECTATIONS_REMOTE_URL", None)

        install_proc = subprocess.run(
            ["sh", "-c", f'curl -fsSL "{base_url}/install.sh" | sh -s -- --yes'],
            cwd=str(root),
            env=env,
            check=False,
            capture_output=True,
            text=True,
        )
        self.assertEqual(install_proc.returncode, 0, install_proc.stderr)

        shim = home / ".local" / "bin" / "expectations-ctl"
        self.assertTrue(shim.is_file())

        # Verify manifest recorded BOTH remote_url and raw_base_url (default curl | sh install)
        status_proc = self.inspect_install_status(env, shim)
        self.assertEqual(status_proc.returncode, 0, status_proc.stderr)
        status_data = json.loads(status_proc.stdout)
        self.assertEqual(status_data["source"]["kind"], "remote")
        self.assertTrue(status_data["source"]["remote_url"])
        self.assertEqual(status_data["source"]["raw_base_url"], base_url)

        # 1. Update with a PATH that has python3 but NO git -> succeeds via HTTP raw_base_url
        (served / "VERSION").write_text("0.2.0\n", encoding="utf-8")
        no_git_bin = root / "no_git_bin"
        no_git_bin.mkdir()
        (no_git_bin / "python3").symlink_to(sys.executable)
        no_git_env = dict(env)
        no_git_env["PATH"] = str(no_git_bin)

        upd_no_git = subprocess.run(
            [sys.executable, str(shim), "update"],
            env=no_git_env,
            check=False,
            capture_output=True,
            text=True,
        )
        self.assertEqual(upd_no_git.returncode, 0, upd_no_git.stderr)
        self.assertIn("Updated expectations 0.1.0 -> 0.2.0", upd_no_git.stdout)

        # 2. Failed git clone (non-zero exit) on a git-backed source with raw_base_url falls back to HTTP
        ctl_mod = self._load_ctl_module()
        with tempfile.TemporaryDirectory() as stage_dir:
            source_meta = {
                "kind": "local",
                "remote_url": "https://invalid.example.invalid/repo.git",
                "raw_base_url": base_url,
                "git_ref": "main",
            }
            failed_proc = subprocess.CompletedProcess(
                args=["git", "clone"], returncode=128, stdout="", stderr="fatal: proxy blocked git"
            )
            with mock.patch.object(ctl_mod.shutil, "which", return_value="/usr/bin/git"), mock.patch.object(
                ctl_mod.subprocess, "run", return_value=failed_proc
            ):
                staged_root, meta, ref = ctl_mod.stage_update_source(
                    source_meta, requested_ref=None, staging_parent=Path(stage_dir)
                )
            self.assertEqual((staged_root / "VERSION").read_text(encoding="utf-8").strip(), "0.2.0")
            self.assertEqual(ref, "main")

        # 3. When git IS used, _stage_via_git prefers shallow clone (--depth 1)
        recorded_cmds: list[list[str]] = []
        orig_run = ctl_mod.subprocess.run

        def _spy_run(cmd, *args, **kwargs):
            recorded_cmds.append(list(cmd))
            return orig_run(cmd, *args, **kwargs)

        # Create a real local git repo to clone from
        git_src = root / "git_src_repo"
        git_src.mkdir()
        shutil.copy2(REPO_ROOT / "VERSION", git_src / "VERSION")
        (git_src / "bin").mkdir()
        shutil.copy2(REPO_ROOT / "bin" / "expectations-ctl", git_src / "bin" / "expectations-ctl")
        shutil.copytree(REPO_ROOT / "skills", git_src / "skills")
        subprocess.run(["git", "init", "--quiet", "-b", "main", str(git_src)], check=True)
        subprocess.run(["git", "-C", str(git_src), "config", "user.email", "test@example.com"], check=True)
        subprocess.run(["git", "-C", str(git_src), "config", "user.name", "Test"], check=True)
        subprocess.run(["git", "-C", str(git_src), "add", "."], check=True)
        subprocess.run(["git", "-C", str(git_src), "commit", "--quiet", "-m", "init"], check=True)

        with tempfile.TemporaryDirectory() as stage_dir2:
            with mock.patch.object(ctl_mod.subprocess, "run", side_effect=_spy_run):
                staged_git, _, _ = ctl_mod.stage_update_source(
                    {"kind": "local", "path": str(git_src), "git_ref": "main"},
                    requested_ref=None,
                    staging_parent=Path(stage_dir2),
                )
            self.assertTrue((staged_git / "VERSION").is_file())

        clone_cmds = [c for c in recorded_cmds if len(c) >= 2 and c[1] == "clone"]
        self.assertTrue(clone_cmds, f"Expected a git clone command, got {recorded_cmds}")
        self.assertIn("--depth", clone_cmds[0])
        self.assertIn("1", clone_cmds[0])

    # --- Copy-pasteable --force refusal hint tests ---

    def test_force_override_hint_remote_curl_pipe_sh_install(self):
        root, home, env = self.make_sandbox()
        tmp_dir = root / "tmp"
        tmp_dir.mkdir()
        env["TMPDIR"] = str(tmp_dir)
        unmanaged = home / ".codex" / "skills" / "expectations"
        unmanaged.mkdir(parents=True)
        (unmanaged / "notes.txt").write_text("existing\n", encoding="utf-8")

        base_url = self.start_http_repo_server(REPO_ROOT)
        env["EXPECTATIONS_RAW_BASE_URL"] = base_url

        proc = subprocess.run(
            ["sh", "-c", f'curl -fsSL "{base_url}/install.sh" | sh -s -- --yes'],
            cwd=str(root),
            env=env,
            start_new_session=True,
            check=False,
            capture_output=True,
            text=True,
        )
        self.assertEqual(proc.returncode, 2)
        self.assertIn(
            f"Target already exists and is unmanaged: {unmanaged}",
            proc.stderr,
        )
        self.assertIn(
            "To override and install anyway, run:\n"
            f"  curl -fsSL {base_url}/install.sh | sh -s -- --force",
            proc.stderr,
        )
        self.assertEqual(list(tmp_dir.iterdir()), [])

        # Default raw URL fallback when EXPECTATIONS_INSTALL_RAW_BASE_URL is unset
        remote_default_env = dict(env)
        remote_default_env.pop("EXPECTATIONS_RAW_BASE_URL", None)
        remote_default_env.pop("EXPECTATIONS_INSTALL_RAW_BASE_URL", None)
        remote_default_env["EXPECTATIONS_INSTALL_SOURCE_KIND"] = "remote"
        proc_default = self.run_ctl(["install", "--yes"], remote_default_env)
        self.assertEqual(proc_default.returncode, 2)
        self.assertIn(
            "To override and install anyway, run:\n"
            "  curl -fsSL https://raw.githubusercontent.com/aoatridge/expectations/main/install.sh | sh -s -- --force",
            proc_default.stderr,
        )

    def test_force_override_hint_local_install_direct_and_script(self):
        _, home, env = self.make_sandbox()
        unmanaged = home / ".codex" / "skills" / "expectations"
        unmanaged.mkdir(parents=True)
        (unmanaged / "notes.txt").write_text("existing\n", encoding="utf-8")

        # Direct expectations-ctl install refusal
        direct = self.run_ctl(["install", "--yes"], env)
        self.assertEqual(direct.returncode, 2)
        self.assertIn(
            f"Target already exists and is unmanaged: {unmanaged}",
            direct.stderr,
        )
        self.assertIn(
            "To override and install anyway, run:\n"
            "  expectations-ctl install --force",
            direct.stderr,
        )

        # Local ./install.sh refusal
        local_sh = subprocess.run(
            ["sh", str(INSTALL_SH_PATH), "--yes"],
            env=env,
            check=False,
            capture_output=True,
            text=True,
        )
        self.assertEqual(local_sh.returncode, 2)
        self.assertIn(
            f"Target already exists and is unmanaged: {unmanaged}",
            local_sh.stderr,
        )
        self.assertIn(
            "To override and install anyway, run:\n"
            "  ./install.sh --force",
            local_sh.stderr,
        )

    def test_force_override_hint_update_and_uninstall(self):
        root, home, env = self.make_sandbox()
        _, work = self.make_git_source_pair(root)
        (home / ".claude").mkdir()

        work_ctl = work / "bin" / "expectations-ctl"
        install = self.run_ctl_at(work_ctl, ["install", "--yes", "--mode", "copy"], env)
        self.assertEqual(install.returncode, 0, install.stderr)
        shim = home / ".local" / "bin" / "expectations-ctl"

        # Modify installed skill file to trigger fail-closed ownership checks
        copied_skill = home / ".claude" / "skills" / "expectations" / "SKILL.md"
        copied_skill.write_text(
            copied_skill.read_text(encoding="utf-8") + "\n<!-- local edit -->\n",
            encoding="utf-8",
        )

        refused_update = self.run_ctl_at(shim, ["update"], env)
        self.assertEqual(refused_update.returncode, 2)
        self.assertIn("SKILL.md", refused_update.stderr)
        self.assertIn(
            "To override and update anyway, run:\n"
            "  expectations-ctl update --force",
            refused_update.stderr,
        )

        refused_uninstall = self.run_ctl_at(shim, ["uninstall"], env)
        self.assertEqual(refused_uninstall.returncode, 2)
        self.assertIn("SKILL.md", refused_uninstall.stderr)
        self.assertIn(
            "To override and uninstall anyway, run:\n"
            "  expectations-ctl uninstall --force",
            refused_uninstall.stderr,
        )


if __name__ == "__main__":
    unittest.main()
