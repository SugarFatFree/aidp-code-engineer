#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""事务边界、预检、缓存、Agent 解析与可重写运行包。"""
from argparse import Namespace
from pathlib import Path
import io
import json
from unittest import mock
import os
from contextlib import redirect_stdout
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
from _scaffold_modes_common import (
    BUNDLE_VERSION,
    scaffold,
    assert_no_runtime,
)
class NativeTransactionBoundaryTest(unittest.TestCase):
    """事务操作数由实际写集决定；业务树、并发写与失败证据均受保护。"""

    def options(self):
        return Namespace(version="V0.1.0", user="alice", force=False)

    def test_related_matches_bruteforce_ancestor_descendant_rule(self):
        """`_related` 的索引实现必须与「自身/后代/已登记祖先」的暴力判定逐项等价。

        ⛔ 索引是为性能加的（原 `p in relative.parents` 是 O(n²)）；一旦它与原口径
        产生分叉，回滚的写集就会少记或多记，事务语义随之错误。
        """
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            journal = S._NativeInstallJournal(root, {"memory"})
            relatives = [Path("memory"), Path("memory/progress.md"), Path("memory/.aidp"),
                         Path("memory/.aidp/logs"), Path("memory/.aidp/logs/a.log"),
                         Path("memory/b.md"), Path("memory/sub/deep/c.md")]
            for relative in relatives:
                journal.expect(relative)
            # 一个未登记的路径：只应命中它的已登记祖先，自身不算
            probe_paths = relatives + [Path("memory/unregistered/x.md"), Path("memory/sub/deep")]

            def brute(relative):
                out = {relative} if relative in journal.before else set()
                out |= {p for p in journal.before
                        if p == relative or relative in p.parents or p in relative.parents}
                return out

            for relative in probe_paths:
                self.assertEqual(journal._related(relative), brute(relative),
                                 f"_related 与暴力口径不一致: {relative}")

    def run_transaction(self, root, implementation):
        with mock.patch.object(S, "_native_namespaces"), \
                mock.patch.object(S, "_preflight_native_project_paths"), \
                mock.patch.object(S, "_preflight_native_entries"), \
                mock.patch.object(S, "_preflight_native_adapter"), \
                mock.patch.object(S, "_run_native_impl", side_effect=implementation):
            return S._run_native(root, self.options(), "upgrade", ["claude"], "argument")

    def test_unwritable_unrelated_cache_is_never_copied_or_restored(self):
        with H.TempRepo() as root:
            cache = root / "code/backend/service/.cache/data"
            cache.parent.mkdir(parents=True)
            cache.write_bytes(b"business cache")
            cache.chmod(0o400)
            before = cache.stat()
            copy = shutil.copy2

            def guarded_copy(source, destination, *args, **kwargs):
                if "code" in Path(source).parts or "code" in Path(destination).parts:
                    raise PermissionError("unrelated business cache was touched")
                return copy(source, destination, *args, **kwargs)

            def fail(*args, **kwargs):
                S.write_if_diff(root / "README.md", b"new contract")
                raise OSError("contract write failed")

            try:
                with mock.patch.object(S.shutil, "copy2", side_effect=guarded_copy):
                    with self.assertRaisesRegex(OSError, "contract write failed"):
                        self.run_transaction(root, fail)
                after = cache.stat()
                self.assertEqual((before.st_ino, before.st_mode, before.st_mtime_ns),
                                 (after.st_ino, after.st_mode, after.st_mtime_ns))
                self.assertFalse((root / "README.md").exists())
            finally:
                cache.chmod(0o600)

    def test_rollback_preserves_unrelated_modified_file_and_new_file(self):
        with H.TempRepo() as root:
            private = root / "docs/private.txt"
            private.parent.mkdir()
            private.write_bytes(b"before")
            target = root / "README.md"
            target.write_bytes(b"original uncommitted text")

            def fail(*args, **kwargs):
                S.write_if_diff(target, b"installed")
                private.write_bytes(b"concurrent edit")
                (private.parent / "new.txt").write_bytes(b"concurrent new")
                raise OSError("contract write failed")

            with self.assertRaisesRegex(OSError, "contract write failed"):
                self.run_transaction(root, fail)
            self.assertEqual(target.read_bytes(), b"original uncommitted text")
            self.assertEqual(private.read_bytes(), b"concurrent edit")
            self.assertEqual((private.parent / "new.txt").read_bytes(), b"concurrent new")

    def test_one_restore_failure_does_not_stop_other_restores_and_keeps_snapshot(self):
        with H.TempRepo() as root:
            first, second = root / "README.md", root / "AGENTS.md"
            first.write_bytes(b"first original")
            second.write_bytes(b"second original")
            restore = S._restore_native_snapshot

            def fail_restore(original, target):
                if target == second:
                    raise PermissionError("restore denied")
                return restore(original, target)

            def fail(*args, **kwargs):
                S.write_if_diff(first, b"first installed")
                S.write_if_diff(second, b"second installed")
                raise OSError("contract write failed")

            with mock.patch.object(S, "_restore_native_snapshot", side_effect=fail_restore):
                with self.assertRaisesRegex(OSError, "contract write failed") as caught:
                    self.run_transaction(root, fail)
            self.assertEqual(first.read_bytes(), b"first original")
            recovery = caught.exception.rollback
            self.assertEqual(recovery["status"], "rollback-incomplete")
            self.assertIn("README.md", recovery["restored"])
            self.assertIn("AGENTS.md", recovery["unrestored"])
            saved = Path(recovery["snapshot"])
            self.assertEqual((saved / "AGENTS.md").read_bytes(), b"second original")
            manifest = json.loads((saved / "recovery.json").read_text())
            self.assertIn("contract write failed", manifest["original_error"])
            self.assertIn("restore denied", manifest["failures"][0]["error"])

    def test_concurrent_edit_of_written_target_is_retained_with_recovery_evidence(self):
        with H.TempRepo() as root:
            target = root / "README.md"
            target.write_bytes(b"original")

            def fail(*args, **kwargs):
                S.write_if_diff(target, b"installed")
                target.write_bytes(b"concurrent edit")
                raise OSError("contract write failed")

            with self.assertRaisesRegex(OSError, "contract write failed") as caught:
                self.run_transaction(root, fail)
            self.assertEqual(target.read_bytes(), b"concurrent edit")
            recovery = caught.exception.rollback
            self.assertIn("README.md", recovery["unrestored"])

    def test_snapshot_work_does_not_scale_with_business_tree(self):
        with H.TempRepo() as root:
            work = root / "code/backend/module"
            work.mkdir(parents=True)
            (work / ".git").write_text("gitdir: ../../../.git/modules/module\n")
            for size in (1, 80):
                for number in range(size):
                    (work / f"file-{number}").write_bytes(b"dirty business data")
                target = root / "README.md"
                target.write_bytes(b"original")

                def fail(*args, **kwargs):
                    S.write_if_diff(target, b"installed")
                    raise OSError("contract write failed")

                with mock.patch.object(S.shutil, "copy2", wraps=shutil.copy2) as copies:
                    with self.assertRaisesRegex(OSError, "contract write failed"):
                        self.run_transaction(root, fail)
                self.assertLessEqual(copies.call_count, 3)
                self.assertEqual(target.read_bytes(), b"original")
                self.assertEqual((work / "file-0").read_bytes(), b"dirty business data")


    def test_actual_upgrade_and_retry_preserve_user_reference_and_cache(self):
        with H.TempRepo() as root:
            scaffold(root, "--agent", "claude", "--user", "alice")
            reference = root / ".claude/reference/子Agent必读.md"
            annotated = reference.read_text(encoding="utf-8") + "\n项目说明：证据落子仓 docs/.aidp/，状态 memory/.aidp/。\n"
            reference.write_text(annotated, encoding="utf-8")
            cache = root / "code/backend/component/.cache/entry"
            cache.parent.mkdir(parents=True)
            cache.write_bytes(b"private cache")
            cache.chmod(0o400)
            before = cache.stat()
            options = Namespace(mode="upgrade", agent="claude", user="alice", json=True,
                                version="V0.1.0", name_cn=None, force=False,
                                adapter_mode="copy", no_agent_sync=False,
                                keep_backups=5, keep_days=30)
            scaffold_marker.write_version(root, "V0.0.1")
            old_marker = (root / scaffold_marker.CONFIG_REL).read_bytes()
            try:
                with mock.patch.object(S, "_install_native_skill", side_effect=OSError("contract write failed")):
                    with self.assertRaisesRegex(OSError, "contract write failed"):
                        S.run(root, options)
                self.assertEqual(reference.read_text(encoding="utf-8"), annotated)
                self.assertEqual((root / scaffold_marker.CONFIG_REL).read_bytes(), old_marker)
                result = S.run(root, options)
                again = S.run(root, options)
                self.assertEqual(reference.read_text(encoding="utf-8"), annotated)
                self.assertEqual(again["rewrite_queue"], result["rewrite_queue"])
                self.assertEqual(again["pending"], result["pending"])
                self.assertFalse([a for a in again["actions"] if a["op"] in ("install", "update", "merge")])
                after = cache.stat()
                self.assertEqual((before.st_ino, before.st_mode, before.st_mtime_ns),
                                 (after.st_ino, after.st_mode, after.st_mtime_ns))
            finally:
                cache.chmod(0o600)

    def test_marker_restore_failure_blocks_completion_until_manual_recovery(self):
        with H.TempRepo() as root:
            marker = root / scaffold_marker.CONFIG_REL
            marker.parent.mkdir()
            original = b"scaffold:\n  version: V0.0.1\n  pending: null\n"
            marker.write_bytes(original)

            def fail(*args, **kwargs):
                S.write_if_diff(marker, b"scaffold:\n  version: V9.0.0\n  pending: null\n")
                raise OSError("contract write failed")

            with mock.patch.object(S, "_restore_native_snapshot", side_effect=PermissionError("restore denied")):
                with self.assertRaisesRegex(OSError, "contract write failed") as caught:
                    self.run_transaction(root, fail)
            record = caught.exception.rollback
            self.assertTrue(record["recovery_required"])
            self.assertIn(scaffold_marker.CONFIG_REL, record["unrestored"])
            blocked = self.run_transaction(root, mock.Mock(side_effect=AssertionError("must not execute")))
            self.assertEqual(blocked["reason"], "recovery-required")
            output = io.StringIO()
            with mock.patch.object(S, "run", side_effect=caught.exception), redirect_stdout(output):
                exit_code = S.main([str(root), "--user", "alice", "--json"])
            result = json.loads(output.getvalue())
            self.assertEqual(exit_code, 2)
            self.assertEqual(result["error"], "contract write failed")
            self.assertEqual(result["status"], "rollback-incomplete")
            self.assertTrue(result["recovery_required"])
            marker.write_bytes(original)
            self.assertEqual(S.native_recovery_evidence(root), [])
            self.assertTrue(Path(record["snapshot"]).is_dir())

    def test_target_permission_is_checked_before_write(self):
        with H.TempRepo() as root:
            target = root / "README.md"
            target.write_bytes(b"original")
            before = target.stat()
            access = os.access

            def denied(path, mode):
                return False if Path(path) == target else access(path, mode)

            def attempt(*args, **kwargs):
                S.write_if_diff(target, b"installed")

            with mock.patch.object(S.os, "access", side_effect=denied):
                with self.assertRaisesRegex(PermissionError, "不可写"):
                    self.run_transaction(root, attempt)
            self.assertEqual(target.read_bytes(), b"original")
            self.assertEqual(target.stat().st_ino, before.st_ino)

    def test_submodule_dirty_worktree_is_preserved(self):
        with H.TempRepo() as root, H.TempRepo("module") as upstream:
            (upstream / "module.py").write_text("original\n")
            subprocess.run(["git", "-C", str(upstream), "add", "module.py"], check=True, capture_output=True)
            subprocess.run(["git", "-C", str(upstream), "commit", "-qm", "fixture"], check=True, capture_output=True)
            subprocess.run(["git", "-C", str(root), "-c", "protocol.file.allow=always",
                            "submodule", "add", str(upstream), "code/backend/module"], check=True, capture_output=True)
            module = root / "code/backend/module"
            (module / "module.py").write_text("uncommitted\n")
            (module / "private.txt").write_text("private\n")
            gitfile = (module / ".git").read_bytes()
            inode = (module / "module.py").stat().st_ino

            def fail(*args, **kwargs):
                S.write_if_diff(root / "README.md", b"installed")
                raise OSError("contract write failed")

            with self.assertRaisesRegex(OSError, "contract write failed"):
                self.run_transaction(root, fail)
            self.assertEqual((module / ".git").read_bytes(), gitfile)
            self.assertEqual((module / "module.py").read_text(), "uncommitted\n")
            self.assertEqual((module / "private.txt").read_text(), "private\n")
            self.assertEqual((module / "module.py").stat().st_ino, inode)
            status = subprocess.run(["git", "-C", str(module), "status", "--porcelain"],
                                    check=True, capture_output=True, text=True).stdout
            self.assertIn(" M module.py", status)
            self.assertIn("?? private.txt", status)

    def test_transaction_without_git(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "plain"
            root.mkdir()
            target = root / "README.md"
            target.write_bytes(b"original")

            def fail(*args, **kwargs):
                S.write_if_diff(target, b"installed")
                raise OSError("contract write failed")

            with self.assertRaisesRegex(OSError, "contract write failed"):
                self.run_transaction(root, fail)
            self.assertEqual(target.read_bytes(), b"original")
            self.assertFalse((root / ".git").exists())


class NativePreflightTest(unittest.TestCase):
    def test_live_legacy_symlink_is_rejected_before_writes(self):
        import tempfile
        with H.TempRepo() as root, tempfile.TemporaryDirectory() as outside:
            external = Path(outside)
            (external / "sentinel").write_text("keep\n", encoding="utf-8")
            (root / ".aidp").symlink_to(external, target_is_directory=True)
            p = subprocess.run([sys.executable, str(H.SCRIPTS / "scaffold.py"), str(root),
                                "--agent", "claude", "--user", "alice", "--json"],
                               capture_output=True, text=True, env=H.clean_env())
            self.assertEqual(p.returncode, 2, p.stdout + p.stderr)
            self.assertEqual((external / "sentinel").read_text(encoding="utf-8"), "keep\n")
            self.assertFalse((root / "memory").exists())
            assert_no_runtime(self, root, ".claude")

    def test_user_command_collision_has_no_partial_install(self):
        with H.TempRepo() as root:
            command = root / ".claude/commands/sprint-dev.md"
            command.parent.mkdir(parents=True)
            command.write_text("user command\n", encoding="utf-8")
            p = subprocess.run([sys.executable, str(H.SCRIPTS / "scaffold.py"), str(root),
                                "--agent", "claude", "--user", "alice", "--json"],
                               capture_output=True, text=True, env=H.clean_env())
            self.assertEqual(p.returncode, 2, p.stdout + p.stderr)
            self.assertEqual(command.read_text(encoding="utf-8"), "user command\n")
            # 用户自己的 `commands/sprint-dev.md` 正是本用例要保住的东西，不算残留。
            assert_no_runtime(self, root, ".claude", allow={"sprint-dev.md"})
            self.assertFalse((root / "memory").exists())


    def test_invalid_settings_rejected_without_partial_init(self):
        with H.TempRepo() as root:
            settings = root / ".claude/settings.json"
            settings.parent.mkdir(parents=True)
            settings.write_text("{invalid", encoding="utf-8")
            before = settings.read_bytes()
            p = subprocess.run([sys.executable, str(H.SCRIPTS / "scaffold.py"), str(root),
                                "--agent", "claude", "--user", "alice", "--json"],
                               capture_output=True, text=True, env=H.clean_env())
            self.assertEqual(p.returncode, 2, p.stdout + p.stderr)
            self.assertEqual(settings.read_bytes(), before)
            assert_no_runtime(self, root, ".claude")
            self.assertFalse(os.path.lexists(root / "memory"))

    def test_new_agent_collision_preserves_existing_runtime(self):
        with H.TempRepo() as root:
            scaffold(root, "--agent", "claude", "--user", "alice")
            manifest = root / ".claude/.aidp-runtime.json"
            before = manifest.read_bytes()
            command = root / ".dsh/commands/sprint-dev.md"
            command.parent.mkdir(parents=True)
            command.write_text("user command\n", encoding="utf-8")
            p = subprocess.run([sys.executable, str(H.SCRIPTS / "scaffold.py"), str(root),
                                "--agent", "claude,dsh", "--user", "alice", "--json"],
                               capture_output=True, text=True, env=H.clean_env())
            self.assertEqual(p.returncode, 2, p.stdout + p.stderr)
            self.assertEqual(manifest.read_bytes(), before)
            self.assertEqual(command.read_text(encoding="utf-8"), "user command\n")
            assert_no_runtime(self, root, ".agents")

    def test_install_failure_restores_existing_project_tree(self):
        with H.TempRepo() as root:
            user_file = root / "docs/private/notes.md"
            user_file.parent.mkdir(parents=True)
            user_file.write_text("keep\n", encoding="utf-8")

            def snapshot():
                return {p.relative_to(root).as_posix():
                        ("link", os.readlink(p)) if p.is_symlink() else
                        ("dir", None) if p.is_dir() else ("file", p.read_bytes())
                        for p in root.rglob("*")
                        if ".git" not in p.relative_to(root).parts
                        # 运行包互斥锁是**本机运行态**：按设计在释放后保留供下次复用，
                        # 不属于"项目树被改动"。运行根降层后它落在项目根，必须显式排除，
                        # 否则每条回滚断言都会因为它判红。
                        and p.name != runtime_layout.RUNTIME_LOCK}

            before = snapshot()
            options = Namespace(mode="auto", agent="claude", user="alice", json=True,
                                version="V0.1.0", name_cn=None, force=False,
                                adapter_mode="copy", no_agent_sync=False,
                                keep_backups=5, keep_days=30)
            with mock.patch.object(S, "_install_native_skill", side_effect=OSError("injected failure")):
                with self.assertRaises(OSError):
                    S.run(root, options)
            self.assertEqual(snapshot(), before)

    def test_business_directory_symlink_rejected_before_writes(self):
        for dirname in ("memory", "docs", "docs/init", "docs/custom"):
            with self.subTest(dirname=dirname), H.TempRepo() as root, tempfile.TemporaryDirectory() as external:
                target = Path(external)
                sentinel = target / "sentinel.txt"
                sentinel.write_text("keep\n", encoding="utf-8")
                (root / dirname).parent.mkdir(parents=True, exist_ok=True)
                (root / dirname).symlink_to(target, target_is_directory=True)
                options = Namespace(mode="auto", agent="claude", user="alice", json=True,
                                    version="V0.1.0", name_cn=None, force=False,
                                    adapter_mode="copy", no_agent_sync=False,
                                    keep_backups=5, keep_days=30)
                with self.assertRaisesRegex(ValueError, "symlink"):
                    S.run(root, options)
                self.assertEqual(sentinel.read_text(encoding="utf-8"), "keep\n")
                self.assertEqual(sorted(p.name for p in target.iterdir()), ["sentinel.txt"])
                assert_no_runtime(self, root, ".claude")

    def test_rollback_preserves_unrelated_concurrent_file(self):
        with H.TempRepo() as root:
            options = Namespace(mode="auto", agent="claude", user="alice", json=True,
                                version="V0.1.0", name_cn=None, force=False,
                                adapter_mode="copy", no_agent_sync=False,
                                keep_backups=5, keep_days=30)
            concurrent = root / "concurrent-user-file.txt"

            def fail_after_user_write(*_args, **_kwargs):
                concurrent.write_text("keep\n", encoding="utf-8")
                raise OSError("injected failure")

            with mock.patch.object(S, "_install_native_skill", side_effect=fail_after_user_write):
                with self.assertRaisesRegex(OSError, "injected failure"):
                    S.run(root, options)
            self.assertEqual(concurrent.read_text(encoding="utf-8"), "keep\n")
            assert_no_runtime(self, root, ".claude", allow={"concurrent-user-file.txt"})

    def test_rollback_preserves_concurrent_file_in_existing_docs(self):
        with H.TempRepo() as root:
            (root / "docs").mkdir()
            options = Namespace(mode="auto", agent="claude", user="alice", json=True,
                                version="V0.1.0", name_cn=None, force=False,
                                adapter_mode="copy", no_agent_sync=False,
                                keep_backups=5, keep_days=30)
            concurrent = root / "docs/concurrent-user-file.txt"

            def fail_after_user_write(*_args, **_kwargs):
                concurrent.write_text("keep\n", encoding="utf-8")
                raise OSError("injected failure")

            with mock.patch.object(S, "_install_native_skill", side_effect=fail_after_user_write):
                with self.assertRaisesRegex(OSError, "injected failure"):
                    S.run(root, options)
            self.assertEqual(concurrent.read_text(encoding="utf-8"), "keep\n")
            assert_no_runtime(self, root, ".claude", allow={"concurrent-user-file.txt"})

    def test_rollback_preserves_concurrent_skill_file(self):
        with H.TempRepo() as root:
            skills = root / ".claude/skills"
            skills.mkdir(parents=True)
            concurrent = skills / "concurrent-user-file.txt"
            options = Namespace(mode="auto", agent="claude", user="alice", json=True,
                                version="V0.1.0", name_cn=None, force=False,
                                adapter_mode="copy", no_agent_sync=False,
                                keep_backups=5, keep_days=30)

            def fail_after_user_write(*_args, **_kwargs):
                concurrent.write_text("keep\n", encoding="utf-8")
                raise OSError("injected failure")

            with mock.patch.object(S, "_install_native_skill", side_effect=fail_after_user_write):
                with self.assertRaisesRegex(OSError, "injected failure"):
                    S.run(root, options)
            self.assertEqual(concurrent.read_text(encoding="utf-8"), "keep\n")
            assert_no_runtime(self, root, ".claude", allow={"concurrent-user-file.txt"})

    def test_rollback_preserves_concurrent_private_readme(self):
        with H.TempRepo() as root:
            private = root / "docs/private"
            private.mkdir(parents=True)
            concurrent = private / "README.md"
            options = Namespace(mode="auto", agent="claude", user="alice", json=True,
                                version="V0.1.0", name_cn=None, force=False,
                                adapter_mode="copy", no_agent_sync=False,
                                keep_backups=5, keep_days=30)

            def fail_after_user_write(*_args, **_kwargs):
                concurrent.write_text("keep\n", encoding="utf-8")
                raise OSError("injected failure")

            with mock.patch.object(S, "_install_native_skill", side_effect=fail_after_user_write):
                with self.assertRaisesRegex(OSError, "injected failure"):
                    S.run(root, options)
            self.assertEqual(concurrent.read_text(encoding="utf-8"), "keep\n")
            assert_no_runtime(self, root, ".claude", allow={"concurrent-user-file.txt"})

    def test_rollback_preserves_user_file_added_during_successful_skill_stage(self):
        with H.TempRepo() as root:
            (root / ".claude/skills").mkdir(parents=True)
            concurrent = root / ".claude/skills/concurrent-user-file.txt"
            options = Namespace(mode="auto", agent="claude", user="alice", json=True,
                                version="V0.1.0", name_cn=None, force=False,
                                adapter_mode="copy", no_agent_sync=False,
                                keep_backups=5, keep_days=30)
            install = S._install_native_skill

            def install_with_user_write(*args, **kwargs):
                concurrent.write_text("keep\n", encoding="utf-8")
                return install(*args, **kwargs)

            with mock.patch.object(S, "_install_native_skill", side_effect=install_with_user_write), \
                    mock.patch.object(S, "run_agent_sync", side_effect=OSError("injected failure")):
                with self.assertRaisesRegex(OSError, "injected failure"):
                    S.run(root, options)
            self.assertEqual(concurrent.read_text(encoding="utf-8"), "keep\n")
            assert_no_runtime(self, root, ".claude", allow={"concurrent-user-file.txt"})

    def test_rollback_preserves_user_readme_added_during_successful_docs_stage(self):
        with H.TempRepo() as root:
            (root / "docs/private").mkdir(parents=True)
            concurrent = root / "docs/private/README.md"
            options = Namespace(mode="auto", agent="claude", user="alice", json=True,
                                version="V0.1.0", name_cn=None, force=False,
                                adapter_mode="copy", no_agent_sync=False,
                                keep_backups=5, keep_days=30)
            sync = S.sync_docs

            def sync_with_user_write(*args, **kwargs):
                concurrent.write_text("keep\n", encoding="utf-8")
                return sync(*args, **kwargs)

            with mock.patch.object(S, "sync_docs", side_effect=sync_with_user_write), \
                    mock.patch.object(S, "_install_native_skill", side_effect=OSError("injected failure")):
                with self.assertRaisesRegex(OSError, "injected failure"):
                    S.run(root, options)
            self.assertEqual(concurrent.read_text(encoding="utf-8"), "keep\n")
            assert_no_runtime(self, root, ".claude", allow={"concurrent-user-file.txt"})

    def test_runtime_written_then_error_rolls_back_without_user_loss(self):
        with H.TempRepo() as root:
            options = Namespace(mode="auto", agent="claude", user="alice", json=True,
                                version="V0.1.0", name_cn=None, force=False,
                                adapter_mode="copy", no_agent_sync=False,
                                keep_backups=5, keep_days=30)
            concurrent = root / ".claude/concurrent-user-file.txt"
            render = S.runtime_layout.render_runtime

            def render_then_fail(*args, **kwargs):
                result = render(*args, **kwargs)
                concurrent.write_text("keep\n", encoding="utf-8")
                raise OSError("render interrupted")

            with mock.patch.object(S.runtime_layout, "render_runtime", side_effect=render_then_fail):
                with self.assertRaisesRegex(OSError, "render interrupted"):
                    S.run(root, options)
            self.assertEqual(concurrent.read_text(encoding="utf-8"), "keep\n")
            assert_no_runtime(self, root, ".claude", allow={"concurrent-user-file.txt"})

    def test_agent_entries_written_then_error_roll_back_without_user_loss(self):
        with H.TempRepo() as root:
            options = Namespace(mode="auto", agent="claude", user="alice", json=True,
                                version="V0.1.0", name_cn=None, force=False,
                                adapter_mode="copy", no_agent_sync=False,
                                keep_backups=5, keep_days=30)
            concurrent = root / ".claude/skills/concurrent-user-file.txt"
            sync = S.run_agent_sync

            def sync_then_fail(*args, **kwargs):
                sync(*args, **kwargs)
                concurrent.write_text("keep\n", encoding="utf-8")
                raise OSError("adapter interrupted")

            with mock.patch.object(S, "run_agent_sync", side_effect=sync_then_fail):
                with self.assertRaisesRegex(OSError, "adapter interrupted"):
                    S.run(root, options)
            self.assertEqual(concurrent.read_text(encoding="utf-8"), "keep\n")
            assert_no_runtime(self, root, ".claude", allow={"concurrent-user-file.txt"})
            self.assertFalse(os.path.lexists(root / ".claude/commands/sprint-dev.md"))

    def test_upgrade_failure_restores_runtime_and_user_document(self):
        with H.TempRepo() as root:
            scaffold(root, "--agent", "claude", "--user", "alice")
            document = root / "docs/private/notes.md"
            document.parent.mkdir(parents=True)
            document.write_text("keep\n", encoding="utf-8")
            runtime_manifest = root / ".claude/.aidp-runtime.json"
            command = root / ".claude/commands/sprint-dev.md"
            before = (runtime_manifest.read_bytes(), command.read_bytes(), document.read_bytes())
            options = Namespace(mode="auto", agent="claude", user="alice", json=True,
                                version="V0.1.0", name_cn=None, force=False,
                                adapter_mode="copy", no_agent_sync=False,
                                keep_backups=5, keep_days=30)
            with mock.patch.object(S, "run_agent_sync", side_effect=OSError("injected failure")):
                with self.assertRaises(OSError):
                    S.run(root, options)
            self.assertEqual((runtime_manifest.read_bytes(), command.read_bytes(), document.read_bytes()),
                             before)
            self.assertFalse(list(root.glob(".aidp-backup-*")))


class RuntimeCacheTest(unittest.TestCase):
    def test_agent_sync_bytecode_does_not_drift_runtime_manifest(self):
        import runtime_layout
        with H.TempRepo() as root:
            scaffold(root, "--agent", "claude")
            manifest = runtime_layout.validate_runtime(root / ".claude",
                                                       expected_home=".claude")
            self.assertEqual(manifest["schema"], "aidp.runtime/v1")
            cache = root / ".claude/scripts/__pycache__"
            if cache.exists():
                shutil.rmtree(cache)
            cache.symlink_to(root / "memory", target_is_directory=True)
            with self.assertRaisesRegex(ValueError, "symlink"):
                runtime_layout.validate_runtime(root / ".claude",
                                                expected_home=".claude")


class AgentResolutionTest(unittest.TestCase):
    def test_markers_win_over_argument(self):
        with H.TempRepo() as root:
            (root / ".dsh").mkdir()
            res = scaffold(root, "--agent", "claude", "--no-agent-sync")
            self.assertEqual(res["agents"], ["dsh"])
            self.assertEqual(res["agent_source"], "markers")

    def test_env_then_default(self):
        with H.TempRepo() as root:
            env = H.clean_env()
            env["AIDP_AGENT"] = "codex"
            p = subprocess.run([sys.executable, str(H.SCRIPTS / "scaffold.py"), str(root), "--json", "--no-agent-sync"],
                               capture_output=True, text=True, env=env, stdin=subprocess.DEVNULL)
            self.assertEqual(json.loads(p.stdout)["agents"], ["codex"])
        with H.TempRepo() as root:
            res = scaffold(root, "--no-agent-sync")
            self.assertEqual((res["agents"], res["agent_source"]), (["claude"], "default"))


class RuntimeFillableRewriteTest(unittest.TestCase):
    relative = "reference/子Agent必读.md"

    def prepare(self, root, agents="claude", old_baseline=True):
        scaffold(root, "--agent", agents)
        homes = ([".claude"] if agents == "claude" else [".agents"]
                 if agents == "codex" else [".claude", ".agents"])
        for home in homes:
            target = root / home / self.relative
            target.write_text("# 项目约定\n保留团队流程和 token=fixture-secret\n", encoding="utf-8")
            if old_baseline:
                L.uf_record(root, f"{home}/{self.relative}", b"old skeleton\n")
        scaffold_marker.write_version(root, "V0.0.1")
        return homes

    def test_changed_skeleton_queues_preserves_and_finalizes_runtime(self):
        for agents in ("claude", "codex", "claude,codex"):
            with self.subTest(agents=agents), H.TempRepo() as root:
                homes = self.prepare(root, agents)
                original = {home: (root / home / self.relative).read_bytes() for home in homes}
                result = scaffold(root, "--mode", "upgrade", "--agent", agents)
                entries = [L.parse_queue_entry(line) for line in result["rewrite_queue"]]
                targets = {f"{home}/{self.relative}" for home in homes}
                self.assertEqual({entry["target"] for entry in entries}, targets)
                self.assertTrue(result["pending"])
                self.assertEqual(scaffold_marker.read_version(root), "V0.0.1")
                blocked = H.run_script("finalize_upgrade.py", "--root", root, "--json", check=False)
                self.assertEqual(blocked.returncode, 1, blocked.stdout)
                for entry in entries:
                    target = root / entry["target"]
                    home = entry["target"].split("/", 1)[0]
                    self.assertEqual(target.read_bytes(), original[home])
                    self.assertEqual(entry["before"], L.sha256(original[home]))
                    self.assertTrue((root / entry["template"]).is_file())
                    self.assertNotEqual(entry["template"], entry["target"])
                    merged = S.render_home_bytes((root / entry["template"]).read_bytes(), home)
                    target.write_bytes(merged + original[home])
                manifest_before = {(root / home / runtime_layout.RUNTIME_MANIFEST):
                                   (root / home / runtime_layout.RUNTIME_MANIFEST).read_bytes()
                                   for home in homes}
                ready = H.run_script("finalize_upgrade.py", "--root", root, "--status", check=False)
                self.assertEqual(ready.returncode, 0, ready.stdout + ready.stderr)
                for path, data in manifest_before.items():
                    self.assertEqual(path.read_bytes(), data, "--status 不写运行包清单")
                final = H.run_script("finalize_upgrade.py", "--root", root, check=False)
                self.assertEqual(final.returncode, 0, final.stdout + final.stderr)
                self.assertFalse(L.queue_entries(root))
                self.assertEqual(scaffold_marker.read_version(root), BUNDLE_VERSION)
                for home in homes:
                    runtime_layout.validate_runtime(root / home, expected_home=home)
                    self.assertIn(b"token=fixture-secret", (root / home / self.relative).read_bytes())
                again = scaffold(root, "--mode", "upgrade", "--agent", agents, "--force")
                self.assertFalse(again["pending"], again["rewrite_queue"])

    def test_unchanged_skeleton_does_not_queue_local_filling(self):
        with H.TempRepo() as root:
            self.prepare(root, old_baseline=False)
            result = scaffold(root, "--mode", "upgrade", "--agent", "claude")
            self.assertFalse(result["pending"], result["rewrite_queue"])
            self.assertIn(b"fixture-secret", (root / ".claude" / self.relative).read_bytes())

    def test_legacy_missing_ledger_uses_previous_template(self):
        with H.TempRepo() as root:
            self.prepare(root, old_baseline=False)
            ledger = L._uf_load(root)
            ledger.pop(f".claude/{self.relative}", None)
            (root / L.USER_FILLABLE_BASELINE).write_text(json.dumps(ledger), encoding="utf-8")
            old_tpl = root / ".claude/skills/aidp-code-engineer/assets/aidp" / self.relative
            old_tpl.write_bytes(b"old skeleton\n")
            result = scaffold(root, "--mode", "upgrade", "--agent", "claude")
            self.assertIn(f".claude/{self.relative}",
                          {L.parse_queue_entry(line)["target"] for line in result["rewrite_queue"]})

    def test_legacy_pending_rerun_does_not_promote_unmerged_skeleton(self):
        with H.TempRepo() as root:
            self.prepare(root, old_baseline=False)
            label = f".claude/{self.relative}"
            ledger = L._uf_load(root)
            ledger.pop(label, None)
            (root / L.USER_FILLABLE_BASELINE).write_text(json.dumps(ledger), encoding="utf-8")
            old_tpl = root / ".claude/skills/aidp-code-engineer/assets/aidp" / self.relative
            old_tpl.write_bytes(b"old skeleton\n")
            scaffold(root, "--mode", "upgrade", "--agent", "claude")
            scaffold(root, "--mode", "upgrade", "--agent", "claude")
            # 队列意外丢失后的重跑仍需恢复待办，不能把新版已安装误当成已语义合并。
            (root / L.REWRITE_QUEUE_FILE).unlink()
            result = scaffold(root, "--mode", "upgrade", "--agent", "claude")
            self.assertIn(label, {L.parse_queue_entry(line)["target"]
                                  for line in result["rewrite_queue"]})

    def test_finalize_accept_and_missing_or_linked_targets(self):
        with H.TempRepo() as root:
            self.prepare(root)
            scaffold(root, "--mode", "upgrade", "--agent", "claude")
            label = f".claude/{self.relative}"
            target = root / label
            content = target.read_bytes()
            original_mode = target.stat().st_mode & 0o777
            target.unlink()
            result = H.run_script("finalize_upgrade.py", "--root", root, "--accept", label,
                                  check=False)
            self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
            external = root.parent / "external-reference.md"
            external.write_bytes(content + b"external secret\n")
            target.symlink_to(external)
            result = H.run_script("finalize_upgrade.py", "--root", root, "--accept", label,
                                  check=False)
            self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
            self.assertEqual(external.read_bytes(), content + b"external secret\n")
            self.assertTrue(L.queue_entries(root))
            target.unlink()
            previous_umask = os.umask(0o077)
            try:
                target.write_bytes(content)
            finally:
                os.umask(previous_umask)
            target.chmod(original_mode)
            result = H.run_script("finalize_upgrade.py", "--root", root, "--accept", label,
                                  check=False)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertEqual(target.read_bytes(), content)
            runtime_layout.validate_runtime(root / ".claude")
            self.assertFalse(scaffold(root, "--force")["pending"])

    def test_finalize_does_not_accept_unrelated_contract_drift(self):
        with H.TempRepo() as root:
            self.prepare(root)
            scaffold(root, "--mode", "upgrade", "--agent", "claude")
            target = root / ".claude" / self.relative
            # 单独构造待办，使本测试独立覆盖 finalize，而非先因缺少入队失败。
            L.enqueue(root, f".claude/{self.relative}",
                      root / ".claude/skills/aidp-code-engineer/assets/aidp" / self.relative)
            scaffold_marker.write_pending(root, BUNDLE_VERSION)
            target.write_bytes(target.read_bytes() + b"\nreviewed new rules\n")
            command = root / ".claude/commands/sprint-dev.md"
            command.write_bytes(command.read_bytes() + b"\nunrelated drift\n")
            before = (root / ".claude" / runtime_layout.RUNTIME_MANIFEST).read_bytes()
            result = H.run_script("finalize_upgrade.py", "--root", root, "--json", check=False)
            self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
            self.assertTrue(L.queue_entries(root))
            self.assertIsNotNone(scaffold_marker.read_pending(root))
            self.assertEqual((root / ".claude" / runtime_layout.RUNTIME_MANIFEST).read_bytes(), before)


if __name__ == "__main__":
    unittest.main()
