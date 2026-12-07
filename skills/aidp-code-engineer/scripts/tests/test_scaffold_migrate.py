#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""migrate / 旧路由迁移：保留用户内容、幂等、DSH 插件安装。"""
from argparse import Namespace
from pathlib import Path
import json
from unittest import mock
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

import _helpers as H
import scaffold as S
import scaffold_lib as L
import scaffold_marker
import runtime_layout
import verify as V
from _scaffold_modes_common import (
    legacy_tree,
    BUNDLE_VERSION,
    scaffold,
    fake_dsh_env,
    dsh_calls,
    dsh_add_calls,
    missing_dsh_env,
    agent_sync_check,
    _runtime_source_for,
    assert_no_runtime,
)
class LegacyRuntimeMigrationTest(unittest.TestCase):
    @staticmethod
    def _legacy(root):
        return legacy_tree(root)

    def test_same_version_migrate_backs_up_modified_legacy_tree(self):
        with H.TempRepo() as root:
            self._legacy(root)
            result = scaffold(root, "--mode", "migrate", "--agent", "claude,codex")
            self.assertFalse(os.path.lexists(root / ".aidp"))
            self.assertTrue((root / ".claude/commands/sprint-dev.md").is_file())
            self.assertTrue((root / ".agents/commands/sprint-dev.md").is_file())
            self.assertEqual((root / result["backup"] / ".aidp/commands/sprint-dev.md").read_text(),
                             "旧命令正文\n")
            self.assertEqual((root / result["backup"] / ".aidp/reference/team-notes.md").read_text(),
                             "团队自定义内容\n")
            entries = {item["source"]: item for item in result["legacy_backup_files"]}
            for rel in ("commands/sprint-dev.md", "reference/team-notes.md"):
                self.assertEqual(entries[rel]["backup"], f"{result['backup']}/.aidp/{rel}")
                self.assertEqual(entries[rel]["classification"], "unclassified")
            self.assertTrue(any("reference/team-notes.md" in note for note in result["notes"]))
            self.assertEqual(scaffold_marker.read_version(root), BUNDLE_VERSION)
            self.assertEqual(agent_sync_check(root)[0], 0)

    def test_legacy_backup_classifies_changes_with_old_manifest(self):
        with H.TempRepo() as root:
            self._legacy(root)
            manifest = root / ".aidp/skills/aidp-code-engineer/assets/CONTRACT_MANIFEST.json"
            manifest.parent.mkdir(parents=True)
            manifest.write_text(json.dumps({"files": {
                "commands/sprint-dev.md": L.sha256("旧版受管正文\n".encode("utf-8"))
            }}), encoding="utf-8")
            result = scaffold(root, "--mode", "migrate", "--agent", "claude")
            entries = {item["source"]: item for item in result["legacy_backup_files"]}
            self.assertEqual(entries["commands/sprint-dev.md"]["classification"], "modified")
            self.assertEqual(entries["reference/team-notes.md"]["classification"], "added")
            for rel in ("commands/sprint-dev.md", "reference/team-notes.md"):
                self.assertTrue((root / entries[rel]["backup"]).is_file())

    def test_legacy_manifest_does_not_classify_scripts_as_user_added(self):
        with H.TempRepo() as root:
            self._legacy(root)
            script = root / ".aidp/scripts/baseline_edit.py"
            script.parent.mkdir(parents=True)
            script.write_text("# Generated script\n", encoding="utf-8")
            manifest = root / ".aidp/skills/aidp-code-engineer/assets/CONTRACT_MANIFEST.json"
            manifest.parent.mkdir(parents=True)
            manifest.write_text(json.dumps({"files": {
                "commands/sprint-dev.md": L.sha256("旧命令正文\n".encode("utf-8"))
            }}), encoding="utf-8")
            result = scaffold(root, "--mode", "migrate", "--agent", "claude")
            entries = {item["source"]: item for item in result["legacy_backup_files"]}
            self.assertEqual(entries["scripts/baseline_edit.py"]["classification"], "unclassified")
            self.assertEqual(entries["reference/team-notes.md"]["classification"], "added")
            self.assertNotIn("commands/sprint-dev.md", entries)
            self.assertEqual((root / entries["scripts/baseline_edit.py"]["backup"]).read_bytes(),
                             b"# Generated script\n")

    def test_legacy_change_after_backup_is_not_lost(self):
        with H.TempRepo() as root:
            command, extra = self._legacy(root)
            real_run = S.subprocess.run
            changed = False

            def modify_after_check(args, *positional, **kwargs):
                nonlocal changed
                result = real_run(args, *positional, **kwargs)
                if (not changed and isinstance(args, list) and "--check" in args
                        and any("agent_sync.py" in str(arg) for arg in args)):
                    command.write_text("备份后的新修改\n", encoding="utf-8")
                    changed = True
                return result

            with mock.patch.object(S.subprocess, "run", side_effect=modify_after_check):
                with self.assertRaisesRegex(RuntimeError, "备份后发生变化"):
                    S.run(root, self._options("migrate", "claude"))
            self.assertTrue(changed)
            self.assertEqual(command.read_text(encoding="utf-8"), "备份后的新修改\n")
            self.assertEqual(extra.read_text(encoding="utf-8"), "团队自定义内容\n")
            assert_no_runtime(self, root, ".claude")

    def test_failed_migration_with_verified_backup_is_warned_and_success_clears_record(self):
        with H.TempRepo() as root:
            scaffold(root, "--agent", "claude", "--user", "alice")
            self._legacy(root)
            options = self._options("migrate", "claude")
            options.force = True
            with mock.patch.object(S.runtime_layout, "render_runtime", side_effect=RuntimeError("probe")):
                with self.assertRaisesRegex(RuntimeError, "probe"):
                    S.run(root, options)
            record = root / ".aidp-migration-failure.json"
            self.assertTrue(record.is_file())
            evidence = json.loads(record.read_text(encoding="utf-8"))
            self.assertEqual(evidence["status"], "failed")
            self.assertTrue((root / evidence["backup_path"]).is_dir())
            result = V.VerifyResult()
            V.check_native_runtime(root, result)
            self.assertFalse(any("旧运行目录 .aidp/" in error for error in result.errors))
            self.assertTrue(any("旧运行目录 .aidp/" in warning for warning in result.warnings))
            S.run(root, self._options("migrate", "claude"))
            self.assertFalse(os.path.lexists(root / ".aidp"))
            self.assertFalse(os.path.lexists(record))

    def test_legacy_only_failure_record_is_visible_to_verify(self):
        with H.TempRepo() as root:
            self._legacy(root)
            with mock.patch.object(S.runtime_layout, "render_runtime", side_effect=RuntimeError("probe")):
                with self.assertRaisesRegex(RuntimeError, "probe"):
                    S.run(root, self._options("migrate", "claude"))
            assert_no_runtime(self, root, ".claude")
            _rc, _errors, output = H.verify(root)
            self.assertIn("迁移失败保留", output)
            self.assertIn("完整备份", output)

    def test_failed_migration_record_requires_matching_safe_backup(self):
        with H.TempRepo() as root:
            scaffold(root, "--agent", "claude", "--user", "alice")
            self._legacy(root)
            options = self._options("migrate", "claude")
            options.force = True
            with mock.patch.object(S.runtime_layout, "render_runtime", side_effect=RuntimeError("probe")):
                with self.assertRaisesRegex(RuntimeError, "probe"):
                    S.run(root, options)
            record = root / ".aidp-migration-failure.json"
            original = record.read_text(encoding="utf-8")
            for change in ({"backup_path": "../outside"}, {"legacy_digest": "0" * 64},
                           {"version": "V99.0.0"}):
                evidence = json.loads(original)
                evidence.update(change)
                record.write_text(json.dumps(evidence), encoding="utf-8")
                result = V.VerifyResult()
                V.check_native_runtime(root, result)
                self.assertTrue(any("旧运行目录 .aidp/" in error for error in result.errors), change)
            record.write_text(original, encoding="utf-8")
            backup = root / json.loads(original)["backup_path"]
            (backup / "commands/sprint-dev.md").write_text("tampered\n", encoding="utf-8")
            result = V.VerifyResult()
            V.check_native_runtime(root, result)
            self.assertTrue(any("旧运行目录 .aidp/" in error for error in result.errors))

    def test_nonregular_legacy_file_invalidates_failure_evidence(self):
        if not hasattr(os, "mkfifo"):
            self.skipTest("此平台不支持 FIFO")
        with H.TempRepo() as root:
            scaffold(root, "--agent", "claude", "--user", "alice")
            self._legacy(root)
            options = self._options("migrate", "claude")
            options.force = True
            with mock.patch.object(S.runtime_layout, "render_runtime", side_effect=RuntimeError("probe")):
                with self.assertRaisesRegex(RuntimeError, "probe"):
                    S.run(root, options)
            self.assertTrue((root / ".aidp-migration-failure.json").is_file())
            os.mkfifo(root / ".aidp/unsafe-pipe")
            result = V.VerifyResult()
            V.check_native_runtime(root, result)
            self.assertTrue(any("旧运行目录 .aidp/" in error for error in result.errors))
            self.assertFalse(any("旧运行目录 .aidp/" in warning for warning in result.warnings))

    def test_unowned_failure_record_is_not_replaced(self):
        with H.TempRepo() as root:
            self._legacy(root)
            record = root / ".aidp-migration-failure.json"
            record.write_text("user note\n", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "失败台账"):
                S.run(root, self._options("migrate", "claude"))
            self.assertEqual(record.read_text(encoding="utf-8"), "user note\n")
            assert_no_runtime(self, root, ".claude")

    def test_migration_backup_failure_cannot_claim_verified_warning(self):
        with H.TempRepo() as root:
            scaffold(root, "--agent", "claude", "--user", "alice")
            self._legacy(root)
            with mock.patch.object(S.Backup, "save_tree", return_value=None):
                result = S.run(root, self._options("migrate", "claude"))
            self.assertEqual(result["reason"], "legacy-backup-failed")
            self.assertFalse(os.path.lexists(root / ".aidp-migration-failure.json"))
            check = V.VerifyResult()
            V.check_native_runtime(root, check)
            self.assertTrue(any("旧运行目录 .aidp/" in error for error in check.errors))

    def test_legacy_remains_when_agent_entries_are_disabled(self):
        with H.TempRepo() as root:
            self._legacy(root)
            options = self._options("migrate", "claude")
            options.no_agent_sync = True
            result = S.run(root, options)
            self.assertEqual(result["status"], "blocked")
            self.assertTrue((root / ".aidp/commands/sprint-dev.md").is_file())
            assert_no_runtime(self, root, ".claude")
            command = H.run_script("scaffold.py", root, "--mode", "migrate", "--agent", "claude",
                                   "--user", "alice", "--no-agent-sync", "--json", check=False)
            self.assertEqual(command.returncode, 3)
            self.assertEqual(json.loads(command.stdout)["reason"], "agent-sync-disabled")

    def test_non_git_migrate_does_not_initialize_git(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "project"
            root.mkdir()
            self._legacy(root)
            result = scaffold(root, "--mode", "migrate", "--agent", "dsh", "--user", "alice",
                              env=missing_dsh_env(root))
            self.assertEqual(result["vcs_mode"], "none")
            self.assertFalse((root / ".git").exists())
            self.assertFalse(os.path.lexists(root / ".aidp"))
            self.assertTrue((root / ".agents/scripts/agent_sync.py").is_file())
            self.assertEqual(result["dsh_extensions"], "cli-unavailable")

    def test_non_git_native_upgrade_without_git_binary(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "project"
            root.mkdir()
            env = H.clean_env()
            env["PATH"] = str(root / "missing-bin")
            initial = scaffold(root, "--agent", "claude", "--user", "alice", env=env)
            self.assertEqual(initial["vcs_mode"], "none")
            scaffold_marker.write_version(root, "V0.0.1")
            result = scaffold(root, "--mode", "upgrade", "--user", "alice", env=env)
            self.assertEqual(result["vcs_mode"], "none")
            self.assertEqual(result["contract_decision"], "overwrite")
            self.assertFalse((root / ".git").exists())
            self.assertTrue((root / ".claude/.aidp-runtime.json").is_file())

    def test_backup_failure_preserves_legacy_without_native_runtime(self):
        with H.TempRepo() as root:
            command, extra = self._legacy(root)
            with mock.patch.object(S.Backup, "save_tree", side_effect=OSError("backup unavailable")):
                result = S.run(root, self._options("migrate", "claude"))
            self.assertEqual(command.read_text(), "旧命令正文\n")
            self.assertEqual(extra.read_text(), "团队自定义内容\n")
            assert_no_runtime(self, root, ".claude")
            self.assertTrue(any("backup unavailable" in warning for warning in result["warnings"]))

    def test_adapter_verification_failure_keeps_legacy_tree(self):
        with H.TempRepo() as root:
            command, extra = self._legacy(root)
            with mock.patch.object(S, "run_agent_sync", return_value={}):
                with self.assertRaises(RuntimeError):
                    S.run(root, self._options("migrate", "claude"))
            self.assertEqual(command.read_text(), "旧命令正文\n")
            self.assertEqual(extra.read_text(), "团队自定义内容\n")
            assert_no_runtime(self, root, ".claude")

    def test_second_runtime_failure_restores_legacy_and_project_files(self):
        with H.TempRepo() as root:
            command, extra = self._legacy(root)
            original_config = (root / "memory/aidp-config.yaml").read_bytes()
            render = S.runtime_layout.render_runtime
            calls = 0

            def fail_second(*args, **kwargs):
                nonlocal calls
                calls += 1
                if calls == 2:
                    raise OSError("second runtime unavailable")
                return render(*args, **kwargs)

            with mock.patch.object(S.runtime_layout, "render_runtime", side_effect=fail_second):
                with self.assertRaises((OSError, RuntimeError)):
                    S.run(root, self._options("migrate", "claude,codex"))
            self.assertEqual(command.read_text(), "旧命令正文\n")
            self.assertEqual(extra.read_text(), "团队自定义内容\n")
            self.assertEqual((root / "memory/aidp-config.yaml").read_bytes(), original_config)
            assert_no_runtime(self, root, ".claude")
            assert_no_runtime(self, root, ".agents")

    def test_partial_legacy_removal_restores_deleted_user_file(self):
        with H.TempRepo() as root:
            command, extra = self._legacy(root)
            real_remove = S.shutil.rmtree

            def fail_after_partial_removal(path, *args, **kwargs):
                if Path(path) == root / ".aidp":
                    extra.unlink()
                    raise OSError("partial removal")
                return real_remove(path, *args, **kwargs)

            with mock.patch.object(S.shutil, "rmtree", side_effect=fail_after_partial_removal):
                with self.assertRaises(OSError):
                    S.run(root, self._options("migrate", "claude"))
            self.assertTrue(command.is_file())
            self.assertEqual(extra.read_text(), "团队自定义内容\n")
            assert_no_runtime(self, root, ".claude")

    def test_legacy_removal_failure_restores_everything(self):
        with H.TempRepo() as root:
            command, extra = self._legacy(root)
            original = (root / "memory/aidp-config.yaml").read_bytes()
            real_remove = S.shutil.rmtree

            def reject_legacy(path, *args, **kwargs):
                if Path(path) == root / ".aidp":
                    raise OSError("legacy removal failed")
                return real_remove(path, *args, **kwargs)

            with mock.patch.object(S.shutil, "rmtree", side_effect=reject_legacy):
                with self.assertRaises(OSError):
                    S.run(root, self._options("upgrade", "claude"))
            self.assertEqual(command.read_text(), "旧命令正文\n")
            self.assertEqual(extra.read_text(), "团队自定义内容\n")
            self.assertEqual((root / "memory/aidp-config.yaml").read_bytes(), original)
            assert_no_runtime(self, root, ".claude")

    def test_newer_native_scaffold_version_is_protected(self):
        with H.TempRepo() as root:
            scaffold(root, "--agent", "claude", "--user", "alice")
            scaffold_marker.write_version(root, "V99.0.0")
            original = (root / ".claude/commands/sprint-dev.md").read_bytes()
            skill = root / ".claude/skills/aidp-code-engineer/SKILL.md"
            skill.write_text("新版脚手架正文\n", encoding="utf-8")
            result = scaffold(root, "--mode", "upgrade", "--agent", "claude")
            self.assertEqual(result["contract_decision"], "protect")
            self.assertEqual(scaffold_marker.read_version(root), "V99.0.0")
            self.assertEqual((root / ".claude/commands/sprint-dev.md").read_bytes(), original)
            self.assertEqual(skill.read_text(), "新版脚手架正文\n")
            self.assertFalse(any(action["op"] == "install" for action in result["actions"]))

    def test_upgrade_backs_up_modified_native_runtime(self):
        with H.TempRepo() as root:
            scaffold(root, "--agent", "claude", "--user", "alice")
            command = root / ".claude/commands/sprint-dev.md"
            command.write_text("团队修改\n", encoding="utf-8")
            result = scaffold(root, "--mode", "upgrade", "--agent", "claude")
            self.assertEqual(command.read_text(), "团队修改\n")
            self.assertEqual((root / result["backup"] / ".claude/commands/sprint-dev.md").read_text(),
                             "团队修改\n")
            manifest = runtime_layout.validate_runtime(root / ".claude", expected_home=".claude")
            self.assertNotEqual(manifest["files"]["commands/sprint-dev.md"],
                                runtime_layout._file_metadata(command), "本地改动不得覆盖受管基线")
            self.assertEqual(manifest["local_modifications"]["commands/sprint-dev.md"],
                             runtime_layout._file_metadata(command))
            self.assertNotIn("commands/sprint-dev.md", result["local_overwritten"])
            second = scaffold(root, "--mode", "upgrade", "--agent", "claude")
            self.assertEqual(command.read_text(), "团队修改\n")
            self.assertFalse(any(a["op"] == "install" and a["path"] == ".claude/"
                                 for a in second["actions"]))
            scaffold_marker.write_version(root, "V0.0.1")
            result = scaffold(root, "--mode", "upgrade", "--agent", "claude")
            self.assertNotEqual(command.read_text(), "团队修改\n")
            self.assertIn("commands/sprint-dev.md", result["local_overwritten"])

    def test_agent_set_change_removes_only_unused_managed_runtime(self):
        with H.TempRepo() as root:
            scaffold(root, "--agent", "claude", "--user", "alice")
            self.assertTrue((root / ".claude").is_dir())
            result = scaffold(root, "--mode", "upgrade", "--agent", "codex")
            self.assertEqual(result["agents"], ["codex"])
            assert_no_runtime(self, root, ".claude")
            self.assertTrue((root / ".agents").is_dir())
            check = subprocess.run([sys.executable, str(root / ".agents/scripts/agent_sync.py"),
                                    "--root", str(root), "--agents", "codex", "--check"],
                                   capture_output=True, text=True)
            self.assertEqual(check.returncode, 0, check.stdout + check.stderr)
            self.assertEqual(scaffold(root)["agents"], ["codex"],
                             "后续升级应以实际受管运行包发现 Agent，不因旧标记目录误启用 Claude")

    def test_upgrade_refreshes_managed_skill_and_preserves_user_edit(self):
        with H.TempRepo() as root:
            scaffold(root, "--agent", "claude", "--user", "alice")
            skill = root / ".claude/skills/aidp-code-engineer"
            custom = skill / "team-notes.txt"
            custom.write_text("团队修改\n", encoding="utf-8")
            (skill / "SKILL.md").write_text("旧脚手架正文\n", encoding="utf-8")
            result = scaffold(root, "--mode", "upgrade", "--agent", "claude")
            self.assertEqual((skill / "SKILL.md").read_text(encoding="utf-8"),
                             (L.SKILL_DIR / "SKILL.md").read_text(encoding="utf-8")
                             .replace("{{AIDP_HOME}}", ".claude"))
            self.assertTrue(result["backup"])
            backed_up = root / result["backup"] / ".claude/skills/aidp-code-engineer"
            self.assertEqual((backed_up / "team-notes.txt").read_text(), "团队修改\n")
            self.assertEqual((backed_up / "SKILL.md").read_text(), "旧脚手架正文\n")

    def test_same_version_upgrade_restores_deleted_managed_contract(self):
        with H.TempRepo() as root:
            scaffold(root, "--agent", "claude", "--user", "alice")
            runtime = root / ".claude"
            missing = runtime / "commands/sprint-test.md"
            expected = missing.read_bytes()
            missing.unlink()
            kept = runtime / "commands/sprint-dev.md"
            local = kept.read_bytes() + b"\nlocal project note\n"
            kept.write_bytes(local)
            result = scaffold(root, "--mode", "upgrade", "--agent", "claude")
            self.assertEqual(missing.read_bytes(), expected)
            self.assertEqual(kept.read_bytes(), local)
            self.assertTrue(result["backup"])
            runtime_layout.validate_runtime(runtime, expected_home=".claude")

    def test_same_version_upgrade_refreshes_ungated_scripts(self):
        """`scripts/` 不受版本门控：同版本 bundle 修了脚本，upgrade 也必须下发（manifest 自洽也不能跳过）。"""
        import json as _json
        import runtime_layout as RL
        with H.TempRepo() as root:
            scaffold(root, "--agent", "claude", "--user", "alice")
            runtime = root / ".claude"
            target = runtime / "scripts/notify.py"
            fresh = target.read_bytes()
            target.write_bytes(fresh + b"# \xe6\x97\xa7\xe7\x89\x88\n")   # 模拟同版本旧 bundle 装进来的脚本
            manifest_path = runtime / RL.RUNTIME_MANIFEST
            manifest = _json.loads(manifest_path.read_text(encoding="utf-8"))
            manifest["files"]["scripts/notify.py"] = RL._file_metadata(target)   # 已装与 manifest 自洽
            RL._write_manifest(runtime, manifest)
            # 同版本已安装的 command 也落后于 bundle；脚本更新不得越过门控。
            command = runtime / "commands/sprint-dev.md"
            old_command = command.read_bytes() + b"\nold installed command\n"
            command.write_bytes(old_command)
            manifest["files"]["commands/sprint-dev.md"] = RL._file_metadata(command)
            RL._write_manifest(runtime, manifest)
            RL.validate_runtime(runtime, expected_home=".claude")
            result = scaffold(root, "--mode", "upgrade", "--agent", "claude")
            self.assertEqual(target.read_bytes(), fresh, "同版本 upgrade 未下发 bundle 里的新脚本")
            self.assertEqual(command.read_bytes(), old_command, "脚本更新越过了 command 版本门控")
            installed = RL.validate_runtime(runtime, expected_home=".claude")
            self.assertEqual(installed["files"]["commands/sprint-dev.md"],
                             manifest["files"]["commands/sprint-dev.md"])
            self.assertEqual(installed["files"]["scripts/notify.py"], RL._file_metadata(target))
            self.assertTrue(result["backup"], "同版本覆盖已有脚本前也必须备份")
            self.assertEqual((root / result["backup"] / ".claude/scripts/notify.py").read_bytes(),
                             fresh + "# 旧版\n".encode())
            self.assertNotIn("scripts/notify.py", result["local_overwritten"],
                             "旧安装版本与本地修改必须区分")

    def test_same_version_scripts_update_keeps_dual_gated_contract_and_user_files(self):
        with H.TempRepo() as root:
            scaffold(root, "--agent", "claude,codex", "--user", "alice")
            originals = {}
            for home in (".claude", ".agents"):
                runtime = root / home
                command = runtime / "commands/sprint-dev.md"
                command.write_bytes(command.read_bytes() + b"\nold installed contract\n")
                manifest = runtime_layout._read_manifest(runtime)
                manifest["files"]["commands/sprint-dev.md"] = runtime_layout._file_metadata(command)
                runtime_layout._write_manifest(runtime, manifest)
                originals[home] = command.read_bytes()
                script = runtime / "scripts/notify.py"
                script.write_bytes(script.read_bytes() + b"\n# local script edit\n")
            private = root / ".claude/scripts/team-helper.py"
            private.write_text("# team helper\n", encoding="utf-8")
            result = scaffold(root, "--mode", "upgrade", "--agent", "claude,codex")
            for home in (".claude", ".agents"):
                runtime = root / home
                self.assertEqual((runtime / "commands/sprint-dev.md").read_bytes(), originals[home])
                self.assertNotIn(b"local script edit", (runtime / "scripts/notify.py").read_bytes())
                self.assertEqual((runtime / "scripts/team-helper.py").read_bytes(), b"# team helper\n")
                runtime_layout.validate_runtime(runtime, expected_home=home)
                self.assertIn(b"local script edit",
                              (root / result["backup"] / home / "scripts/notify.py").read_bytes())
            self.assertIn("scripts/notify.py", result["local_overwritten"])
            for home in (".claude", ".agents"):
                expected = runtime_layout.rendered_from_source(S._runtime_source(), home)
                for relative, entry in expected.items():
                    if relative.startswith("scripts/"):
                        self.assertEqual((root / home / relative).read_bytes(), entry["content"], relative)

    def test_same_version_script_update_rolls_back_both_packages_on_adapter_failure(self):
        with H.TempRepo() as root:
            scaffold(root, "--agent", "claude,codex", "--user", "alice")
            for home in (".claude", ".agents"):
                script = root / home / "scripts/notify.py"
                script.write_bytes(script.read_bytes() + b"\n# local script edit\n")
            before = {home: S._complete_tree_state(root / home) for home in (".claude", ".agents")}
            with mock.patch.object(S, "run_agent_sync", side_effect=RuntimeError("adapter failed")):
                with self.assertRaisesRegex(RuntimeError, "adapter failed"):
                    S.run(root, self._options("upgrade", "claude,codex"))
            for home, state in before.items():
                self.assertEqual(S._complete_tree_state(root / home), state)

    def test_memory_skeleton_refresh_ignores_date_and_preserves_filled_content(self):
        with H.TempRepo() as root:
            assets = root / "fixture-assets"
            shutil.copytree(L.ASSETS / "memory", assets / "memory")
            ctx = dict(project="demo", project_cn="demo", user="alice", version="V0.1.0", date="2026-01-01")
            with mock.patch.object(L, "ASSETS", assets):
                rep = S.Report()
                S.sync_memory(root, ctx, False, rep, S.Backup(root, rep))
                untouched = root / "memory/techContext.md"
                original = untouched.read_bytes()
                filled = root / "memory/projectBrief.md"
                filled.write_bytes(filled.read_bytes() + "\n团队填写的背景\n".encode())
                filled_original = filled.read_bytes()
                ctx["date"] = "2026-01-02"
                rep = S.Report()
                S.sync_memory(root, ctx, True, rep, S.Backup(root, rep))
                self.assertEqual(untouched.read_bytes(), original, "日期变化不应刷新骨架")
                self.assertEqual(filled.read_bytes(), filled_original)
                self.assertEqual(rep.actions, [], "日期变化不应制造更新或改写待办")
                for tpl, _rel in L.MEMORY_TEMPLATES:
                    source = assets / "memory" / tpl
                    source.write_bytes(source.read_bytes() + b"\nnew skeleton section\n")
                rep = S.Report()
                bk = S.Backup(root, rep)
                S.sync_memory(root, ctx, True, rep, bk)
                self.assertIn(b"new skeleton section", untouched.read_bytes())
                self.assertEqual((bk.dir / "memory/techContext.md").read_bytes(), original)
                self.assertEqual(filled.read_bytes(), filled_original)
                self.assertIn("memory/projectBrief.md", {e.split("\t")[0] for e in L.queue_entries(root)})
                refreshed = untouched.read_bytes()
                ctx["date"] = "2026-01-03"
                rep = S.Report()
                S.sync_memory(root, ctx, True, rep, S.Backup(root, rep))
                self.assertEqual(untouched.read_bytes(), refreshed)
                # 完成语义合并后，收口器须推进原始模板指纹；再次升级不能重复入队。
                filled.write_bytes(filled.read_bytes() + b"\nmerged skeleton section\n")
                final = H.run_script("finalize_upgrade.py", "--root", root, "--json", check=False)
                self.assertEqual(final.returncode, 0, final.stdout + final.stderr)
                self.assertFalse(L.queue_entries(root))
                rep = S.Report()
                S.sync_memory(root, ctx, True, rep, S.Backup(root, rep))
                self.assertFalse(L.queue_entries(root), "已完成语义合并却在下一次升级重复入队")

    def test_upgrade_refreshes_unfilled_skeletons_and_keeps_filled(self):
        """项目级 memory / 架构约束骨架：装上后没填过 ⇒ 升级刷新为新骨架；填过 ⇒ 原样保留。"""
        with H.TempRepo() as root:
            scaffold(root, "--agent", "claude", "--user", "alice")
            stale = "# 旧版骨架\n\n（待填写）\n"
            for rel in ("memory/techContext.md", "docs/architecture/技术选型.md"):
                (root / rel).write_text(stale, encoding="utf-8")
                L.uf_record(root, rel, (root / rel).read_bytes())   # 模拟上一版写入、项目从未改过
                if rel.startswith("memory/"):
                    L.uf_record(root, f"template:{rel}", stale.encode())
            filled = root / "memory/projectBrief.md"
            filled.write_text(filled.read_text(encoding="utf-8") + "\n团队填写的项目背景\n", encoding="utf-8")
            scaffold(root, "--mode", "upgrade", "--agent", "claude")
            for rel in ("memory/techContext.md", "docs/architecture/技术选型.md"):
                self.assertNotEqual((root / rel).read_text(encoding="utf-8"), stale, f"{rel} 未刷新")
            self.assertIn("团队填写的项目背景", filled.read_text(encoding="utf-8"))

    @staticmethod
    def _options(mode, agents):
        return Namespace(mode=mode, agent=agents, json=True, user="alice", name_cn=None,
                         version="V0.1.0", force=False, keep_backups=L.PRUNE_KEEP_LAST_DEFAULT,
                         keep_days=L.PRUNE_KEEP_DAYS_DEFAULT, no_agent_sync=False,
                         adapter_mode="copy")


class ObsoleteRouterMigrationTest(unittest.TestCase):
    MARKER = "<!-- 命令表由 .aidp/scripts/agent_sync.py 按 .aidp/commands/ 维护 -->\n"

    @staticmethod
    def _options(mode="upgrade"):
        return Namespace(
            mode=mode, agent="claude", json=True, user=None, name_cn=None,
            version="V0.1.0", force=False, keep_backups=L.PRUNE_KEEP_LAST_DEFAULT,
            keep_days=L.PRUNE_KEEP_DAYS_DEFAULT, no_agent_sync=False, adapter_mode="link")

    @classmethod
    def _router(cls, root, modified=False):
        router = root / ".aidp/skills/aidp-cmd"
        (router / "agents").mkdir(parents=True, exist_ok=True)
        body = S._legacy_router_skill(root)
        if modified:
            body += "\n项目自定义路由内容\n"
        (router / "SKILL.md").write_text(body, encoding="utf-8")
        (router / "agents/openai.yaml").write_text(S.LEGACY_ROUTER_OPENAI_YAML, encoding="utf-8")
        return router

    def test_upgrade_removes_generated_router_without_extra_backup(self):
        with H.TempRepo() as root:
            scaffold(root, "--version", "V0.1.0", "--agent", "claude", "--no-agent-sync")
            router = self._router(root)
            before = len(L.scan_backups(root))
            res = S.run(root, self._options())
            self.assertFalse(router.exists())
            self.assertEqual(len(L.scan_backups(root)), before + 1)
            self.assertTrue((root / res["backup"] / ".aidp/skills/aidp-cmd/SKILL.md").is_file())
            self.assertTrue(any(a["op"] == "remove" and a["path"] == ".aidp/"
                                for a in res["actions"]), res["actions"])

    def test_modified_router_is_backed_up_then_removed(self):
        with H.TempRepo() as root:
            scaffold(root, "--version", "V0.1.0", "--agent", "claude", "--no-agent-sync")
            router = self._router(root, modified=True)
            res = S.run(root, self._options())
            self.assertFalse(router.exists())
            self.assertTrue(res["backup"], res)
            saved = root / res["backup"] / ".aidp/skills/aidp-cmd/SKILL.md"
            self.assertIn("项目自定义路由内容", saved.read_text(encoding="utf-8"))
            self.assertTrue((root / res["backup"] / ".aidp/skills/aidp-cmd/agents/openai.yaml").is_file())

    def test_generated_router_with_extra_content_is_backed_up_completely(self):
        with H.TempRepo() as root:
            scaffold(root, "--version", "V0.1.0", "--agent", "claude", "--no-agent-sync")
            router = self._router(root)
            (router / "notes.md").write_text("用户补充说明\n", encoding="utf-8")
            (router / "custom").mkdir()
            (router / "custom/rule.txt").write_text("用户规则\n", encoding="utf-8")
            res = S.run(root, self._options())
            self.assertFalse(router.exists())
            backup = root / res["backup"] / ".aidp/skills/aidp-cmd"
            self.assertEqual((backup / "notes.md").read_text(encoding="utf-8"), "用户补充说明\n")
            self.assertEqual((backup / "custom/rule.txt").read_text(encoding="utf-8"), "用户规则\n")
            self.assertFalse(os.path.lexists(root / ".aidp"))

    def test_backup_failure_preserves_modified_router(self):
        with H.TempRepo() as root:
            scaffold(root, "--version", "V0.1.0", "--agent", "claude", "--no-agent-sync")
            router = self._router(root, modified=True)
            original = (router / "SKILL.md").read_text(encoding="utf-8")
            with mock.patch.object(S.Backup, "save_tree", side_effect=OSError("disk full")):
                res = S.run(root, self._options())
            self.assertTrue(router.is_dir())
            self.assertEqual((router / "SKILL.md").read_text(encoding="utf-8"), original)
            self.assertTrue(any("旧运行目录备份失败" in w and "disk full" in w for w in res["warnings"]),
                            res["warnings"])
            self.assertEqual(res["status"], "blocked")

    def test_missing_router_is_noop_and_init_does_not_migrate(self):
        with H.TempRepo() as root:
            scaffold(root, "--version", "V0.1.0", "--agent", "claude", "--no-agent-sync")
            shutil.rmtree(root / ".aidp/skills/aidp-cmd", ignore_errors=True)
            res = S.run(root, self._options())
            self.assertFalse(any("旧命令路由" in w for w in res["warnings"]), res["warnings"])

        with H.TempRepo() as root:
            router = self._router(root, modified=True)
            S.cleanup_obsolete_router(root, "init", S.Backup(root, S.Report()), S.Report())
            self.assertTrue(router.is_dir())

    def test_explicit_migrate_cleans_generated_router(self):
        with H.TempRepo() as root:
            router = self._router(root)
            res = S.run(root, self._options("migrate"))
            self.assertEqual(res["mode"], "migrate")
            self.assertFalse(router.exists())


class MigrateTest(unittest.TestCase):
    def test_existing_project_content_is_kept(self):
        with H.TempRepo(name="shop") as root:
            user_md = "# 商城项目\n\n## 团队规则\n\n- 自定义规则 XYZ\n- 开发时用 pnpm build 看效果\n"
            (root / "CLAUDE.md").write_text(user_md, encoding="utf-8")
            (root / "web").mkdir()
            (root / "web/package.json").write_text('{"dependencies": {"vue": "^3"}}', encoding="utf-8")
            (root / "backend").mkdir()
            (root / "backend/pom.xml").write_text("<project/>", encoding="utf-8")
            (root / "PRD-用户中心.md").write_text("# PRD\n", encoding="utf-8")
            (root / "原型").mkdir()
            (root / "原型/index.html").write_text("<html/>", encoding="utf-8")

            det = H.run_json("scaffold.py", root, "--detect")
            self.assertEqual(det["mode"], "migrate")
            units = {u["path"]: u for u in det["code_units"]}
            self.assertEqual(units["web"]["suggested"], "code/frontend/web")
            self.assertEqual(units["backend"]["suggested"], "code/backend/shop-server")
            self.assertEqual(det["inputs"], {"prd": ["PRD-用户中心.md"], "prototype": ["原型"]})
            self.assertEqual(det["memory_files"], ["CLAUDE.md"])

            res = scaffold(root, "--version", "V1.0.0", "--agent", "claude")
            self.assertEqual(res["mode"], "migrate")
            # 形态统一：只有 Claude Code 时，原 CLAUDE.md 内容也并入 AGENTS.md，CLAUDE.md 转薄壳
            body = (root / "AGENTS.md").read_text(encoding="utf-8")
            self.assertTrue(L.looks_like_aidp_body(body))
            custom = L.custom_section(body)
            self.assertIn("自定义规则 XYZ", custom)
            self.assertIn("### 原 CLAUDE.md 内容", custom)
            self.assertNotIn("{{project}}", body)
            self.assertEqual((root / "CLAUDE.md").read_text(encoding="utf-8"), "@AGENTS.md\n")
            self.assertIn("AGENTS.md", {e.split("\t")[0] for e in res["rewrite_queue"]})
            backup = L.scan_backups(root)[0][0]
            self.assertEqual((backup / "CLAUDE.md").read_text(encoding="utf-8"), user_md)
            self.assertTrue((root / "web/package.json").is_file(), "已有代码不得移动")
            self.assertTrue((root / "backend/pom.xml").is_file(), "已有代码不得移动")

            rc, errors, out = H.verify(root, "V1.0.0")
            self.assertTrue(any("pnpm build" in l for l in out.splitlines() if "[WARN]" in l), out)

            H.run_script("migrate.py", "place-inputs", root, "--version", "V1.0.0")
            self.assertTrue((root / "docs/requirements/V1.0.0/产品提供/PRD-用户中心.md").is_file())
            self.assertTrue((root / "docs/prototype/V1.0.0/code/原型/index.html").is_file())
            self.assertFalse((root / "PRD-用户中心.md").exists())

    def test_template_project_is_refused(self):
        p = H.run_script("scaffold.py", H.REPO, "--no-agent-sync", check=False)
        self.assertEqual(p.returncode, 2)


class NativeIdempotencyTest(unittest.TestCase):
    def test_same_version_second_run_keeps_runtime_and_entries(self):
        with H.TempRepo() as root:
            first = scaffold(root, "--agent", "claude")
            before = (root / ".claude/.aidp-runtime.json").read_bytes()
            again = scaffold(root)
            self.assertEqual(first["mode"], "init")
            self.assertEqual(again["mode"], "upgrade")
            self.assertEqual(again["contract_decision"], "fill")
            self.assertEqual((root / ".claude/.aidp-runtime.json").read_bytes(), before)
            self.assertFalse([action for action in again["actions"]
                              if action["op"] in {"create", "update", "backup", "install"}],
                             again["actions"])

    def test_dual_runtime_user_overlay_syncs_from_either_family(self):
        for origin in (".claude", ".agents"):
            with self.subTest(origin=origin), H.TempRepo() as root:
                scaffold(root, "--agent", "claude,codex")
                other = ".agents" if origin == ".claude" else ".claude"
                private = root / origin / "reference/team-only.md"
                private.write_text(f"see {origin}/reference\n", encoding="utf-8")
                result = scaffold(root)
                self.assertEqual(result["mode"], "upgrade")
                self.assertEqual((root / other / "reference/team-only.md").read_text(encoding="utf-8"),
                                 f"see {other}/reference\n")
                self.assertTrue(runtime_layout.packages_share_one_source(
                    [(root / origin, origin), (root / other, other)], _runtime_source_for(root)),
                    "双包与真源不一致")
                for home in (origin, other):
                    manifest = runtime_layout.validate_runtime(root / home, expected_home=home)
                    self.assertIn("reference/team-only.md", manifest["user_files"])
                again = scaffold(root)
                self.assertFalse([action for action in again["actions"] if action["op"] == "install"
                                  and action["path"] in {origin + "/", other + "/"}],
                                 again["actions"])

    def test_dual_runtime_filled_reference_syncs_from_either_family(self):
        for origin in (".claude", ".agents"):
            with self.subTest(origin=origin), H.TempRepo() as root:
                scaffold(root, "--agent", "claude,codex")
                other = ".agents" if origin == ".claude" else ".claude"
                relative = "reference/子Agent必读.md"
                (root / origin / relative).write_text("# 已填写\n团队要求\n", encoding="utf-8")
                scaffold(root)
                self.assertEqual((root / other / relative).read_text(encoding="utf-8"),
                                 "# 已填写\n团队要求\n")
                self.assertTrue(runtime_layout.packages_share_one_source(
                    [(root / origin, origin), (root / other, other)], _runtime_source_for(root)),
                    "双包与真源不一致")

    def test_dual_runtime_conflicting_user_files_leave_both_unchanged(self):
        with H.TempRepo() as root:
            scaffold(root, "--agent", "claude,codex")
            for home, text in ((".claude", "Claude private\n"),
                               (".agents", "Shared private\n")):
                (root / home / "reference/team-only.md").write_text(text, encoding="utf-8")
            before = {home: runtime_layout.tree_digest(root / home)
                      for home in (".claude", ".agents")}
            with self.assertRaisesRegex(RuntimeError, "双包用户文件冲突"):
                S.run(root, LegacyRuntimeMigrationTest._options("upgrade", "claude,codex"))
            self.assertEqual({home: runtime_layout.tree_digest(root / home) for home in before}, before)


class DeliveredFilesTest(unittest.TestCase):
    def test_new_root_readme_uses_installed_runtime_home(self):
        for agents, home in (("claude", ".claude"), ("codex", ".agents"),
                             ("claude,codex", ".agents")):
            with self.subTest(agents=agents), H.TempRepo() as root:
                scaffold(root, "--agent", agents)
                readme = (root / "README.md").read_text(encoding="utf-8")
                self.assertIn(f"python3 {home}/scripts/aidp_scheduler.py install", readme)
                self.assertIn(f"├── {home}/", readme)
                self.assertNotIn("python3 .aidp/scripts/aidp_scheduler.py", readme)
                self.assertNotIn("├── .aidp/", readme)
                self.assertNotIn("{{AIDP_HOME}}", readme)
                if "codex" in agents:
                    self.assertIn("$sprint-dev", readme)

    def test_switch_to_shared_keeps_readme_custom_content(self):
        with H.TempRepo() as root:
            scaffold(root, "--agent", "claude")
            readme = root / "README.md"
            note = "\n## 项目自定义\n保留 .claude/ 作为历史说明。\n"
            readme.write_text(readme.read_text(encoding="utf-8") + note, encoding="utf-8")
            scaffold(root, "--mode", "upgrade", "--agent", "codex")
            text = readme.read_text(encoding="utf-8")
            self.assertIn("python3 .agents/scripts/aidp_scheduler.py install", text)
            self.assertIn("├── .agents/", text)
            self.assertNotIn("python3 .claude/scripts/aidp_scheduler.py", text)
            self.assertIn(note, text)

    def test_switch_to_claude_renders_docs_to_target_home(self):
        with H.TempRepo() as root:
            scaffold(root, "--agent", "codex")
            readme = root / "README.md"
            readme.write_text(readme.read_text(encoding="utf-8") + "\n## 项目自定义\n保留这段说明。\n",
                              encoding="utf-8")
            scaffold(root, "--mode", "upgrade", "--agent", "claude")
            root_doc = readme.read_text(encoding="utf-8")
            self.assertIn("python3 .claude/scripts/aidp_scheduler.py install", root_doc)
            self.assertIn("├── .claude/", root_doc)
            self.assertNotIn("python3 .agents/scripts/aidp_scheduler.py", root_doc)
            self.assertIn("保留这段说明。", root_doc)
            assert_no_runtime(self, root, ".agents")
            doc = (root / "docs/init/README.md").read_text(encoding="utf-8")
            self.assertRegex(doc, r"(?m)^├── \.claude/\s+#")
            self.assertNotRegex(doc, r"(?m)^├── \.agents/\s+#")
            self.assertNotIn("{{AIDP_HOME}}", doc)
            result = V.VerifyResult()
            V.check_docs_init_sync(root, False, result)
            self.assertFalse(result.warnings, result.warnings)

    def test_rejects_hardlinked_files_before_any_write(self):
        for relative in (".gitignore", "memory/projectBrief.md", "docs/init/README.md",
                         L.USER_FILLABLE_BASELINE):
            with self.subTest(relative=relative), H.TempRepo() as root:
                path = root / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                with tempfile.TemporaryDirectory() as outside:
                    sentinel = Path(outside) / "sentinel"
                    sentinel.write_text("{{project}} external sentinel\n", encoding="utf-8")
                    os.link(sentinel, path)
                    with self.assertRaisesRegex(ValueError, "硬链接"):
                        S.run(root, LegacyRuntimeMigrationTest._options("init", "claude"))
                    self.assertEqual(sentinel.read_text(encoding="utf-8"), "{{project}} external sentinel\n")
                    assert_no_runtime(self, root, ".claude")

    def test_docs_readme_and_memory_templates(self):
        with H.TempRepo() as root:
            scaffold(root, "--version", "V0.1.0", "--agent", "codex")
            readme = root / "docs/testing/README.md"
            pristine_other = root / "docs/plans/README.md"
            want_other = pristine_other.read_bytes()
            readme.write_text(readme.read_text(encoding="utf-8") + "\n- 团队补充：回归用例放 regression/\n",
                              encoding="utf-8")
            pristine_other.write_text("旧版骨架\n", encoding="utf-8")
            brief = root / "memory/projectBrief.md"
            brief.write_text("# {{project}}\n\n## 项目简介\n\n团队已填写的简介\n", encoding="utf-8")
            # 模拟：上一版下发的 plans README 就是「旧版骨架」、testing README 是当前版（项目改过）
            ledger = json.loads((root / L.USER_FILLABLE_BASELINE).read_text(encoding="utf-8"))
            ledger["docs/plans/README.md"] = L.sha256(b"\xe6\x97\xa7\xe7\x89\x88\xe9\xaa\xa8\xe6\x9e\xb6\n")
            ledger["docs/testing/README.md"] = L.sha256(b"old skeleton\n")
            (root / L.USER_FILLABLE_BASELINE).write_text(json.dumps(ledger), encoding="utf-8")

            scaffold_marker.write_version(root, "V0.0.1")
            res = scaffold(root)
            self.assertIn("团队补充", readme.read_text(encoding="utf-8"), "项目改过的 docs README 不得覆盖")
            self.assertIn("docs/testing/README.md", {e.split("\t")[0] for e in res["rewrite_queue"]})
            self.assertEqual(pristine_other.read_bytes(), want_other, "未改过的 docs README 随新版刷新")
            body = brief.read_text(encoding="utf-8")
            self.assertIn("团队已填写的简介", body, "残留占位符只替换占位符本身")
            self.assertIn("# demo", body)

    def test_same_version_writes_are_backed_up(self):
        with H.TempRepo() as root:
            scaffold(root, "--version", "V0.1.0", "--agent", "claude")
            init_doc = root / "docs/init/README.md"
            init_doc.write_text("本地误改\n", encoding="utf-8")
            res = scaffold(root)
            self.assertEqual(res["contract_decision"], "fill")
            self.assertTrue(res["backup"], res["actions"])
            self.assertEqual((root / res["backup"] / "docs/init/README.md").read_text(encoding="utf-8"), "本地误改\n")


class DshCommandPluginInstallTest(unittest.TestCase):
    COMMAND = ["plugin", "--profile", "web", "add", "github:SugarFatFree/dsh-agent-extension"]
    RETRY = "dsh plugin --profile web add github:SugarFatFree/dsh-agent-extension"

    def test_dsh_init_installs_plugin_once_before_agent_sync(self):
        with H.TempRepo() as root:
            env, log = fake_dsh_env(root)
            res = scaffold(root, "--version", "V0.1.0", "--agent", "dsh", env=env)
            self.assertEqual(dsh_add_calls(log), [" ".join(self.COMMAND)])
            # ★ add 之后必须再 list 一次复查，否则「返回 0 但其实没装上」会被当成可用
            self.assertGreaterEqual(len([c for c in dsh_calls(log) if "list" in c]), 2, dsh_calls(log))
            self.assertEqual(res["dsh_extensions"], "installed")
            self.assertIn(res["dsh_extensions"], S.DSH_STATE_READY)
            self.assertFalse([w for w in res["warnings"] if "dsh-agent-extension" in w], res["warnings"])
            ops = [a["op"] for a in res["actions"]]
            self.assertEqual(ops.count("dsh-plugin"), 1, ops)
            self.assertLess(ops.index("dsh-plugin"), ops.index("agent-sync"), ops)

    def test_already_installed_skips_add(self):
        """⛔ 已装就不该再 add：那是一次多余的写动作，也是下游误报的源头。"""
        with H.TempRepo() as root:
            env, log = fake_dsh_env(root, preinstalled=True)
            res = scaffold(root, "--version", "V0.1.0", "--agent", "dsh", env=env)
            self.assertEqual(res["dsh_extensions"], "already-installed")
            self.assertEqual(dsh_add_calls(log), [], dsh_calls(log))
            self.assertFalse([w for w in res["warnings"] if "dsh" in w.lower()], res["warnings"])
            self.assertFalse(any(a["op"] == "dsh-plugin" for a in res["actions"]), res["actions"])

    def test_add_succeeds_but_recheck_misses_is_not_available(self):
        with H.TempRepo() as root:
            env, log = fake_dsh_env(root, add_effect="noop")
            res = scaffold(root, "--version", "V0.1.0", "--agent", "dsh", env=env)
            self.assertEqual(res["dsh_extensions"], "not-installed")
            self.assertNotIn(res["dsh_extensions"], S.DSH_STATE_READY)
            self.assertEqual(len(dsh_add_calls(log)), 1)
            self.assertIn("仍看不到", "\n".join(res["warnings"]))

    def test_nonzero_install_warns_and_scaffold_continues(self):
        with H.TempRepo() as root:
            env, log = fake_dsh_env(root, exit_code=7)
            res = scaffold(root, "--version", "V0.1.0", "--agent", "dsh", env=env)
            self.assertEqual(dsh_add_calls(log), [" ".join(self.COMMAND)])
            warning = "\n".join(res["warnings"])
            self.assertIn("DSH 命令插件安装失败", warning)
            self.assertIn("exit 7", warning)
            self.assertIn("plugin install failed", warning)
            self.assertIn(self.RETRY, warning)
            self.assertEqual(res["dsh_extensions"], "install-failed")
            self.assertTrue((root / ".agents").is_dir(), "插件安装失败不得回滚脚手架文件")
            self.assertTrue(any(a["op"] == "agent-sync" for a in res["actions"]), res["actions"])

    def test_missing_dsh_is_unverified_not_absent(self):
        """⛔ 「本进程定位不到 dsh」既不是「安装失败」也不是「未安装」，只是**未验证**。"""
        with H.TempRepo() as root:
            res = scaffold(root, "--version", "V0.1.0", "--agent", "dsh", env=missing_dsh_env(root))
            warning = "\n".join(res["warnings"])
            self.assertEqual(res["dsh_extensions"], "cli-unavailable")
            self.assertIn("未验证", warning)
            self.assertNotIn("未安装", warning)
            self.assertNotIn("安装失败", warning)
            self.assertIn("which(dsh)=", warning)
            self.assertIn(self.RETRY, warning)
            self.assertTrue((root / ".agents").is_dir())
            self.assertTrue(any(a["op"] == "agent-sync" for a in res["actions"]), res["actions"])

    def test_timeout_is_bounded_warns_and_agent_sync_continues(self):
        with H.TempRepo() as root:
            real_run = subprocess.run
            install_kwargs = {}

            def run_with_timeout(cmd, *args, **kwargs):
                if tuple(cmd) == S.DSH_COMMAND_PLUGIN:
                    install_kwargs.update(kwargs)
                    raise subprocess.TimeoutExpired(cmd, kwargs["timeout"],
                                                    stderr="plugin timed out\nstill running")
                # 探测阶段照常放行：先 --version、再 list（清单为空 = 确实没装，才轮到 add）
                if tuple(cmd) == S.DSH_PLUGIN_VERSION:
                    return subprocess.CompletedProcess(cmd, 0, "0.1.5-rc.2\n", "")
                if tuple(cmd) in (S.DSH_PLUGIN_LIST_JSON, S.DSH_PLUGIN_LIST):
                    return subprocess.CompletedProcess(cmd, 0, "NAME  VERSION\n", "")
                return real_run(cmd, *args, **kwargs)

            options = Namespace(
                mode="auto", agent="dsh", json=True, user=None, name_cn=None,
                version="V0.1.0", force=False, keep_backups=L.PRUNE_KEEP_LAST_DEFAULT,
                keep_days=L.PRUNE_KEEP_DAYS_DEFAULT, no_agent_sync=False, adapter_mode="link")
            with mock.patch.object(S.subprocess, "run", side_effect=run_with_timeout), \
                 mock.patch.object(S.shutil, "which",
                                   side_effect=lambda name: "/usr/bin/dsh" if name == "dsh"
                                   else shutil.which(name)):
                res = S.run(root, options)

            self.assertIs(install_kwargs["stdin"], subprocess.DEVNULL)
            self.assertEqual(install_kwargs["timeout"], 120)
            self.assertEqual(res["dsh_extensions"], "install-failed")
            warning = "\n".join(res["warnings"])
            self.assertIn("超时 120 秒", warning)
            self.assertIn("plugin timed out still running", warning)
            self.assertIn(self.RETRY, warning)
            self.assertTrue(any(a["op"] == "agent-sync" for a in res["actions"]), res["actions"])

    def test_nonzero_detail_is_single_line_and_bounded(self):
        with H.TempRepo() as root:
            env, _ = fake_dsh_env(root, exit_code=9)
            env["DSH_TEST_MESSAGE"] = "first line " + ("x" * 600) + " last line"
            res = scaffold(root, "--version", "V0.1.0", "--agent", "dsh", env=env)
            warning = next(w for w in res["warnings"] if "DSH 命令插件安装失败" in w)
            self.assertNotIn("\n", warning)
            self.assertIn("exit 9", warning)
            self.assertIn("first line", warning)
            self.assertIn(self.RETRY, warning)
            detail = warning.split("：", 1)[1].split("；请手工重试", 1)[0]
            self.assertLessEqual(len(detail), 300)

    def test_non_dsh_init_does_not_install(self):
        for agent in ("claude", "codex"):
            with self.subTest(agent=agent), H.TempRepo() as root:
                env, log = fake_dsh_env(root)
                res = scaffold(root, "--version", "V0.1.0", "--agent", agent, env=env)
                self.assertFalse(log.exists())
                self.assertFalse(any(a["op"] == "dsh-plugin" for a in res["actions"]))

    def test_migrate_and_upgrade_ensure_extension(self):
        with H.TempRepo() as root:
            (root / "app.py").write_text("print('demo')\n", encoding="utf-8")
            env, log = fake_dsh_env(root)
            res = scaffold(root, "--version", "V0.1.0", "--agent", "dsh", env=env)
            self.assertEqual(res["mode"], "migrate")
            self.assertEqual(dsh_add_calls(log), [" ".join(self.COMMAND)])
            self.assertEqual(res["dsh_extensions"], "installed")

        with H.TempRepo() as root:
            scaffold(root, "--version", "V0.1.0", "--agent", "claude")
            (root / ".dsh").mkdir(exist_ok=True)
            env, log = fake_dsh_env(root)
            res = scaffold(root, env=env)
            self.assertEqual(res["mode"], "upgrade")
            self.assertIn("dsh", res["agents"])
            self.assertEqual(dsh_add_calls(log), [" ".join(self.COMMAND)])
            self.assertEqual(res["dsh_extensions"], "installed")


if __name__ == "__main__":
    unittest.main()
