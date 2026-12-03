#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""scaffold.py 三模式端到端：init 冒烟（三种 Agent 组合）、upgrade 覆盖与用户填充型保护、migrate 保留用户内容。"""
import io
import json
from contextlib import redirect_stdout
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from argparse import Namespace
from pathlib import Path
from unittest import mock

import _helpers as H
import scaffold as S
import scaffold_lib as L
import scaffold_marker
import runtime_layout
import verify as V

BUNDLE_VERSION = L.bundle_version()


class NativeTransactionBoundaryTest(unittest.TestCase):
    """事务操作数由实际写集决定；业务树、并发写与失败证据均受保护。"""

    def options(self):
        return Namespace(version="V0.1.0", user="alice", force=False)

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


class NotificationConfigDiagnosticsTest(unittest.TestCase):
    def test_real_upgrade_diagnostic_does_not_clear_memory_conflict(self):
        with H.TempRepo() as root:
            scaffold(root, "--agent", "claude", "--user", "alice")
            target = root / "AGENTS.md"
            original = target.read_text(encoding="utf-8")
            conflict = original.replace("开发者母语**中文**", "开发者母语**法文**")
            self.assertNotEqual(original, conflict)
            target.write_text(conflict, encoding="utf-8")
            scaffold_marker.write_version(root, "V0.0.1")
            result = scaffold(root, "--mode", "upgrade", "--agent", "claude")
            self.assertTrue(result["pending"])
            self.assertFalse(result["notify_diagnostics"]["delivery_verified"])
            self.assertEqual(target.read_text(encoding="utf-8"), conflict)
            self.assertTrue(result["rewrite_queue"])
            final = H.run_script("finalize_upgrade.py", "--root", root, "--json", check=False)
            self.assertEqual(final.returncode, 1, final.stdout)

    def test_upgrade_notification_diagnostic_is_read_only_and_never_sends(self):
        with H.TempRepo() as root:
            script = root / ".claude/scripts/notify.py"
            script.parent.mkdir(parents=True)
            script.write_text("# diagnostic fixture\n")
            report = S.Report()
            responses = [
                {"ready": False, "status": "unavailable", "reason": "notify.channels 未配置", "channels": [], "delivery_verified": False},
                {"ready": False, "status": "unavailable", "reason": "逐项诊断", "channels": [{"field": "channels[0]", "status": "unavailable", "reason": "command 缺失"}], "repair": "编辑notify.channels", "delivery_verified": False},
                {"ready": True, "status": "ready", "channels": [], "delivery_verified": False},
            ]
            for response in responses:
                with self.subTest(ready=response["ready"], reason=response.get("reason")):
                    with mock.patch.object(S.subprocess, "run", return_value=subprocess.CompletedProcess([], 0 if response["ready"] else 3, json.dumps(response), "")) as runner:
                        actual = S.diagnose_notify_config(root, ".claude", report)
                    argv = runner.call_args.args[0]
                    self.assertIn("--check-config", argv)
                    self.assertNotIn("--auto", argv)
                    self.assertNotIn("--title", argv)
                    self.assertEqual(actual, response)
            self.assertTrue(any("未配置" in note for note in report.notes))
            self.assertTrue(any("不可用" in note for note in report.warnings))
            self.assertTrue(any("未发送" in note for note in report.notes))


class MainMemoryUpgradeTest(unittest.TestCase):
    """真实 init→upgrade→重复 upgrade；正文保留或明确 pending，而非只断言备份。"""

    def test_pending_memory_follows_body_when_agent_layout_changes(self):
        with H.TempRepo() as root:
            env, _log = fake_dsh_env(root, preinstalled=True)
            scaffold(root, "--agent", "claude", "--user", "alice", env=env)
            target = root / "AGENTS.md"
            body = target.read_text(encoding="utf-8").replace("开发者母语**中文**", "开发者母语**法文**")
            target.write_text(body, encoding="utf-8")
            scaffold_marker.write_version(root, "V0.0.1")
            first = scaffold(root, "--mode", "upgrade", "--agent", "claude", env=env)
            self.assertTrue(first["pending"])
            first_entry = next(L.parse_queue_entry(e) for e in first["rewrite_queue"]
                               if L.parse_queue_entry(e)["target"] == "AGENTS.md")
            for agents in ("claude,codex,dsh", "codex"):
                result = scaffold(root, "--mode", "upgrade", "--agent", agents, env=env)
                self.assertTrue(result["pending"])
                self.assertEqual((root / "AGENTS.md").read_text(encoding="utf-8"), body)
                entries = [L.parse_queue_entry(e) for e in result["rewrite_queue"]]
                main = [e for e in entries if e["target"] in ("CLAUDE.md", "AGENTS.md")]
                self.assertEqual(len(main), 1)
                self.assertEqual(main[0]["target"], "AGENTS.md")
                self.assertEqual(main[0]["before"], first_entry["before"])
                self.assertEqual(main[0]["evidence"], first_entry["evidence"])
                self.assertTrue((root / main[0]["template"]).is_file())
                final = H.run_script("finalize_upgrade.py", "--root", root, "--json", check=False)
                self.assertEqual(final.returncode, 1, final.stdout)
                self.assertIn("AGENTS.md", json.loads(final.stdout)["unconsumed"])

    def test_six_upgrade_scenarios_in_native_layouts(self):
        for agents in ("claude", "codex", "dsh", "claude,codex,dsh"):
            for scenario in ("custom", "annotation", "status", "conflict", "missing", "noop"):
                with self.subTest(agents=agents, scenario=scenario), H.TempRepo() as root:
                    env, _log = fake_dsh_env(root, preinstalled=True)
                    scaffold(root, "--agent", agents, "--user", "alice", env=env)
                    target = root / "AGENTS.md"
                    original = target.read_text(encoding="utf-8")
                    note = "项目注解：客户联调材料在 memory/customer.md。"
                    if scenario == "custom":
                        body = original + "\n项目 custom：发布窗口为周五。\n"
                    elif scenario == "annotation":
                        body = original.replace("## 语言与沟通偏好", note + "\n\n## 语言与沟通偏好")
                    elif scenario == "status":
                        body = original.replace("- **当前 Sprint**", "联调仍等待客户验收。\n\n- **当前 Sprint**")
                    elif scenario == "conflict":
                        body = original.replace("开发者母语**中文**", "开发者母语**法文**")
                        for installed in L.installed_skill_candidates(root):
                            path = root / installed / L.MEMORY_TPL_REL
                            old = path.read_text(encoding="utf-8").replace("开发者母语**中文**", "开发者母语**英文**")
                            path.write_text(old, encoding="utf-8")
                            L.uf_record(root, "template:main-memory", path.read_bytes())
                    elif scenario == "missing":
                        body = original.replace("## 语言与沟通偏好", note + "\n\n## 语言与沟通偏好")
                        for installed in L.installed_skill_candidates(root):
                            (root / installed / L.MEMORY_TPL_REL).unlink()
                        ledger = L._uf_load(root)
                        for key in ("template:main-memory", "merged:main-memory"):
                            ledger.pop(key, None)
                        (root / L.USER_FILLABLE_BASELINE).write_text(json.dumps(ledger), encoding="utf-8")
                    else:
                        body = original
                    target.write_text(body, encoding="utf-8")
                    scaffold_marker.write_version(root, "V0.0.1")
                    result = scaffold(root, "--mode", "upgrade", "--agent", agents, env=env)
                    after = target.read_text(encoding="utf-8")
                    if scenario in ("conflict", "missing"):
                        self.assertTrue(result["pending"], result)
                        self.assertEqual(after, body)
                        entries = [L.parse_queue_entry(line) for line in result["rewrite_queue"]]
                        entry = next(e for e in entries if e["target"] == target.name)
                        proof = json.dumps(entry["evidence"], ensure_ascii=False)
                        self.assertIn("法文" if scenario == "conflict" else note, proof)
                        if scenario == "conflict":
                            self.assertIn("英文", proof)
                            self.assertIn("中文", proof)
                        blocked = H.run_script("finalize_upgrade.py", "--root", root, "--json", check=False)
                        self.assertEqual(blocked.returncode, 1, blocked.stdout)
                    else:
                        self.assertFalse(result["pending"], result["rewrite_queue"])
                        if scenario == "annotation":
                            self.assertIn(note, L.custom_section(after))
                            self.assertEqual(after.count(note), 1)
                        elif scenario == "status":
                            self.assertIn("联调仍等待客户验收。", after)
                        elif scenario == "custom":
                            self.assertIn("项目 custom：发布窗口为周五。", L.custom_section(after))
                        else:
                            self.assertEqual(after, original)
                    self.assertEqual(after.count("## 项目自定义"), 1)
                    again = scaffold(root, "--mode", "upgrade", "--agent", agents, env=env)
                    self.assertEqual(target.read_text(encoding="utf-8"), after)
                    self.assertEqual(again["rewrite_queue"], result["rewrite_queue"])
                    if scenario in ("conflict", "missing"):
                        # 真正把项目内容迁入生效 custom 后，沿用 finalize 收口闭环。
                        resolved = original + "\n" + ("项目语言特例：客户材料使用法文。" if scenario == "conflict" else note) + "\n"
                        target.write_text(resolved, encoding="utf-8")
                        final = H.run_script("finalize_upgrade.py", "--root", root, "--json", check=False)
                        self.assertEqual(final.returncode, 0, final.stdout)
                        self.assertEqual(L._uf_load(root)["template:main-memory"],
                                         L.sha256((L.SKILL_DIR / L.MEMORY_TPL_REL).read_bytes()))
                        # force 也不应把已收口的同骨架重排回队列。
                        done = scaffold(root, "--mode", "upgrade", "--agent", agents, "--force", env=env)
                        self.assertFalse(done["pending"], done["rewrite_queue"])
                        self.assertEqual(target.read_text(encoding="utf-8"), resolved)


def scaffold(root, *args, env=None):
    p = subprocess.run(
        [sys.executable, str(H.SCRIPTS / "scaffold.py"), str(root), "--json", *map(str, args)],
        capture_output=True, text=True, env=env or H.clean_env(), stdin=subprocess.DEVNULL)
    if p.returncode != 0:
        raise AssertionError(f"scaffold.py → exit {p.returncode}\n{p.stdout}\n{p.stderr}")
    return json.loads(p.stdout)


# 假 dsh：**带状态**的 CLI —— 新实现先探测（--version / plugin list）再决定是否 add，
# 一个「记下 argv 就退出」的哑桩已经不够用了。每次调用把 argv 追加进日志，便于断言「是否真的 add 过」。
FAKE_DSH_SH = """#!/bin/sh
argv="$*"
printf '%s\n' "$argv" >> "$DSH_TEST_LOG"
if [ "$1" = "--version" ]; then printf '0.1.5-rc.2\n'; exit 0; fi
case "$argv" in
  *"list --json"*)
      printf 'error: unexpected argument --json\n' >&2
      exit 2 ;;
  *"list"*)
      printf 'NAME                       VERSION   PROFILE\n'
      printf -- '-------------------------  --------  -------\n'
      # ⛔ 只用 shell 内建：用例把 PATH 收窄到只剩假 dsh，`cat` 这类外部命令根本不在
      if [ -f "$DSH_TEST_STATE" ]; then
        while IFS= read -r line; do printf '%s\n' "$line"; done < "$DSH_TEST_STATE"
      fi
      exit 0 ;;
  *" add "*)
      if [ "${DSH_TEST_EXIT:-0}" -ne 0 ]; then
        printf '%s\n' "${DSH_TEST_MESSAGE:-plugin install failed}" >&2
        exit "${DSH_TEST_EXIT}"
      fi
      if [ "${DSH_TEST_ADD_EFFECT:-install}" = "install" ]; then
        printf 'dsh-agent-extension@0.1.4  0.1.4  web\n' >> "$DSH_TEST_STATE"
      fi
      exit 0 ;;
esac
printf 'dsh: unknown command\n' >&2
exit 2
"""


def fake_dsh_env(root, exit_code=0, preinstalled=False, add_effect="install"):
    """隔离 DSH 调用；PATH 只暴露假 dsh 与真实 git。"""
    bindir = root.parent / ".test-bin"
    bindir.mkdir(exist_ok=True)
    log = root.parent / ".dsh-plugin-argv"
    state = root.parent / ".dsh-plugin-state"
    state.write_text("dsh-agent-extension@0.1.4  0.1.4  web\n" if preinstalled else "",
                     encoding="utf-8")
    dsh = bindir / "dsh"
    dsh.write_text(FAKE_DSH_SH, encoding="utf-8")
    dsh.chmod(0o755)
    git = shutil.which("git")
    if not git:
        raise AssertionError("测试环境缺 git")
    if not (bindir / "git").exists():
        (bindir / "git").symlink_to(git)
    env = H.clean_env()
    env["PATH"] = str(bindir)
    env["DSH_TEST_LOG"] = str(log)
    env["DSH_TEST_STATE"] = str(state)
    env["DSH_TEST_EXIT"] = str(exit_code)
    env["DSH_TEST_ADD_EFFECT"] = add_effect
    return env, log


def dsh_calls(log):
    return [line for line in log.read_text(encoding="utf-8").splitlines() if line] \
        if log.is_file() else []


def dsh_add_calls(log):
    return [c for c in dsh_calls(log) if " add " in f" {c} "]


def missing_dsh_env(root):
    bindir = root.parent / ".test-bin-missing"
    bindir.mkdir(exist_ok=True)
    git = shutil.which("git")
    if not git:
        raise AssertionError("测试环境缺 git")
    (bindir / "git").symlink_to(git)
    env = H.clean_env()
    env["PATH"] = str(bindir)
    return env


def agent_sync_check(root):
    runtime = root / ".agents"
    if not runtime.is_dir():
        runtime = root / ".claude"
    p = subprocess.run([sys.executable, str(runtime / "scripts/agent_sync.py"),
                        "--root", str(root), "--check"],
                       capture_output=True, text=True, env=H.clean_env())
    return p.returncode, p.stdout




def _runtime_source_for(_root):
    """测试里渲染运行包所用的真源（与 scaffold 同一口径）。"""
    import scaffold as _s
    return _s._runtime_source()

def assert_no_runtime(case, root, home, allow=()):
    """回滚 / 未安装时的正确断言：**运行包不存在**，而不是"整个目录不存在"。

    ⛔ 运行根降层后就是 `.claude` / `.agents` 本身 —— 它们是 Agent 标记目录，
    往往由项目（或夹具）先建好，回滚绝不该把它删掉。真正该断言的是：
    受管 manifest 不在、且我们铺的受管目录一个都没剩下。
    """
    import runtime_layout as _rl
    base = root / home
    case.assertFalse((base / _rl.RUNTIME_MANIFEST).exists(), f"{home} 仍有运行包 manifest")
    left = []
    for name in _rl.RUNTIME_DIRS:
        directory = base / name
        if not directory.is_dir():
            continue
        # `skills/` 里可能只剩**安装器自身** —— 它按 RUNTIME_EXCLUDES 就不属于运行包，
        # 与"运行包是否装上"无关，不该让这条断言判红。
        # `allow` 收用例明确要求**保留**的用户文件：回滚保住用户数据是对的，
        # 不能被"没装上运行包"这条断言当成残留判红。
        rest = sorted(x.name for x in directory.iterdir()
                      if x.name != L.SKILL_NAME and x.name not in allow)
        # 空目录不算残留：用户自己建的容器目录（或 allow 掉内容后剩下的空壳）本就该留着。
        if rest:
            left.append(f"{name}({'、'.join(rest)})")
    case.assertEqual(left, [], f"{home} 残留受管内容：{left}")

class AgentSwitchSafetyTest(unittest.TestCase):
    @staticmethod
    def options(agent, force=False):
        return Namespace(mode="upgrade", agent=agent, user="alice", json=True,
                         version="V0.1.0", name_cn=None, force=force,
                         adapter_mode="copy", no_agent_sync=False,
                         keep_backups=1, keep_days=7, branch_policy=None)

    def test_switch_preserves_agent_top_level_files(self):
        for old, new, home in (("claude", "codex", ".claude"),
                               ("codex", "claude", ".agents")):
            with self.subTest(old=old), H.TempRepo() as root:
                scaffold(root, "--agent", old, "--user", "alice")
                user_files = {
                    "settings.json": b'{"team": true}\n',
                    "settings.local.json": b'{"local": true}\n',
                    "worktrees/topic/uncommitted.txt": b"uncommitted work\n",
                    "team-state.json": b'{"custom": true}\n',
                }
                for relative, content in user_files.items():
                    path = root / home / relative
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_bytes(content)
                if old == "claude":
                    self.assertFalse(runtime_layout._runtime_modified(root / home))
                result = scaffold(root, "--mode", "upgrade", "--agent", new)
                self.assertEqual(result["agents"], [new])
                for relative, content in user_files.items():
                    self.assertTrue((root / home / relative).is_file(), relative)
                    self.assertEqual((root / home / relative).read_bytes(), content)
                assert_no_runtime(self, root, home)
                self.assertEqual(scaffold(root)["agents"], [new])
                # 顶层用户内容保留下来后，显式重新启用仍能安装并清除禁用标记。
                restored = scaffold(root, "--mode", "upgrade", "--agent", old)
                self.assertEqual(restored["agents"], [old])
                runtime_layout.validate_runtime(root / home, expected_home=home)
                for relative, content in user_files.items():
                    if relative == "settings.json":
                        self.assertTrue(json.loads((root / home / relative).read_text())["team"])
                    else:
                        self.assertEqual((root / home / relative).read_bytes(), content)

    def test_switch_preserves_user_entries_and_manifest_user_files(self):
        for old, new, home in (("claude", "codex", ".claude"),
                               ("codex", "claude", ".agents")):
            with self.subTest(old=old), H.TempRepo() as root:
                scaffold(root, "--agent", old, "--user", "alice")
                user_files = {"commands/team-command.md": b"team command\n",
                              "skills/team/SKILL.md": b"team skill\n",
                              "skills/api-tester/team-secret.json": b'{"secret": "local"}\n'}
                for relative, content in user_files.items():
                    path = root / home / relative
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_bytes(content)
                # 真实重装将用户文件收入 user_files；退出运行包仍应保留。
                scaffold(root, "--mode", "upgrade", "--agent", old, "--force")
                manifest = runtime_layout._read_manifest(root / home)
                self.assertTrue(set(user_files) <= set(manifest["user_files"]))
                empty = root / home / "skills/team/empty"
                empty.mkdir()
                scaffold(root, "--mode", "upgrade", "--agent", new, "--force")
                for relative, content in user_files.items():
                    self.assertTrue((root / home / relative).is_file(), relative)
                    self.assertEqual((root / home / relative).read_bytes(), content)
                self.assertTrue(empty.is_dir())
                self.assertFalse((root / home / runtime_layout.RUNTIME_MANIFEST).exists())
                self.assertFalse((root / home / "commands/sprint-dev.md").exists())
                self.assertFalse((root / home / "skills/api-tester/SKILL.md").exists())
                self.assertEqual(scaffold(root)["agents"], [new])

    def test_reenable_accepts_only_user_files_confirmed_by_active_runtime(self):
        for old, new, home in (("claude", "codex", ".claude"),
                               ("codex", "claude", ".agents")):
            with self.subTest(old=old), H.TempRepo() as root:
                scaffold(root, "--agent", old, "--user", "alice")
                user_file = root / home / "commands/team-command.md"
                user_file.write_text(f"run from {home}/commands/team-command.md\n")
                user_file.chmod(0o600)
                scaffold(root, "--mode", "upgrade", "--agent", new)
                foreign = user_file.parent / "foreign.md"
                original = user_file.read_bytes()
                for change in ("unknown", "content", "mode"):
                    with self.subTest(change=change):
                        if change == "unknown":
                            foreign.write_text("unregistered\n")
                        elif change == "content":
                            user_file.write_bytes(b"changed after disabling\n")
                        else:
                            user_file.chmod(0o644)
                        before = S._complete_tree_state(root / home)
                        with self.assertRaisesRegex(RuntimeError, "残留"):
                            S.run(root, self.options(old))
                        self.assertEqual(S._complete_tree_state(root / home), before)
                        if foreign.exists():
                            foreign.unlink()
                        user_file.write_bytes(original)
                        user_file.chmod(0o600)
                restored = scaffold(root, "--mode", "upgrade", "--agent", old)
                self.assertEqual(restored["agents"], [old])
                self.assertEqual(user_file.read_bytes(), original)
                self.assertEqual(runtime_layout._file_mode(user_file), "0600")
                runtime_layout.validate_runtime(root / home, expected_home=home)

    def test_no_agent_sync_switch_removes_generated_runtime_entries(self):
        with H.TempRepo() as root:
            scaffold(root, "--agent", "codex", "--user", "alice")
            generated = [path for _relative, path in runtime_layout.owned_entries(root / ".agents")
                         if path.is_dir() and (path / runtime_layout.ADAPTER_MARKER).is_file()]
            self.assertTrue(generated, "真实安装应生成插件 SKILL namespace")
            options = self.options("claude")
            options.no_agent_sync = True
            S.run(root, options)
            for path in generated:
                self.assertFalse(path.exists(), path)
            assert_no_runtime(self, root, ".agents")

    def test_unused_unmanaged_agent_directory_is_preserved(self):
        with H.TempRepo() as root:
            custom = root / ".claude/skills/aidp-code-engineer/SKILL.md"
            custom.parent.mkdir(parents=True)
            custom.write_text("project-owned skill\n")
            scaffold(root, "--mode", "upgrade", "--agent", "codex", "--user", "alice")
            self.assertEqual(custom.read_text(), "project-owned skill\n")
            self.assertEqual(scaffold(root)["agents"], ["codex"])

    def test_switch_rejects_managed_symlink_without_touching_external_file(self):
        with H.TempRepo() as root:
            scaffold(root, "--agent", "claude", "--user", "alice")
            external = root.parent / "external.md"
            external.write_text("outside user content\n")
            command = root / ".claude/commands/sprint-dev.md"
            command.unlink()
            command.symlink_to(external)
            before = S._complete_tree_state(root / ".claude")
            with self.assertRaisesRegex((RuntimeError, ValueError), "symlink"):
                S.run(root, self.options("codex"))
            self.assertEqual(external.read_text(), "outside user content\n")
            self.assertEqual(S._complete_tree_state(root / ".claude"), before)
            assert_no_runtime(self, root, ".agents")

    def test_remove_runtime_rejects_manifest_path_outside_owned_directories(self):
        with H.TempRepo() as root:
            scaffold(root, "--agent", "claude", "--user", "alice")
            settings = root / ".claude/settings.local.json"
            settings.write_text('{"local": true}\n')
            manifest = runtime_layout._read_manifest(root / ".claude")
            manifest["files"]["settings.local.json"] = runtime_layout._file_metadata(settings)
            runtime_layout._write_manifest(root / ".claude", manifest)
            before = S._complete_tree_state(root / ".claude")
            with self.assertRaisesRegex(ValueError, "受管边界"):
                S.run(root, self.options("codex"))
            self.assertEqual(S._complete_tree_state(root / ".claude"), before)
            assert_no_runtime(self, root, ".agents")

    def test_partial_cleanup_failure_rolls_back_runtime_and_user_data(self):
        for old, new, home in (("claude", "codex", ".claude"),
                               ("codex", "claude", ".agents")):
            with self.subTest(old=old), H.TempRepo() as root:
                scaffold(root, "--agent", old, "--user", "alice")
                (root / home / "settings.local.json").write_text('{"local": true}\n')
                before = S._complete_tree_state(root / home)
                config = (root / "memory/aidp-config.yaml").read_bytes()
                real_unlink = Path.unlink
                removed = []

                def fail_during_cleanup(path, *args, **kwargs):
                    if path.parent == root / home / "commands":
                        removed.append(path.name)
                        if len(removed) == 2:
                            raise OSError("injected cleanup failure")
                    return real_unlink(path, *args, **kwargs)

                with mock.patch.object(Path, "unlink", fail_during_cleanup):
                    with self.assertRaisesRegex(OSError, "injected cleanup failure"):
                        S.run(root, self.options(new))
                self.assertGreaterEqual(len(removed), 2)
                self.assertEqual(S._complete_tree_state(root / home), before)
                self.assertEqual((root / "memory/aidp-config.yaml").read_bytes(), config)
                assert_no_runtime(self, root, ".agents" if home == ".claude" else ".claude")


class ChangelogHeadConsistencyTest(unittest.TestCase):
    def check(self, text, version="V1.2.5"):
        with H.TempRepo() as root:
            (root / L.CHANGELOG).write_text(text, encoding="utf-8")
            return L.changelog_head_consistency(root, version)

    def test_consistent_head_has_no_problem(self):
        self.assertEqual(self.check("**AIDP V1.2.5**（最后更新：2026-11-24）\n\n### V1.2.5（2026-11-24）\n- a\n\n### V1.2.4（2026-11-12）\n"), [])

    def test_entry_not_on_top_or_date_mismatch_is_reported(self):
        wrong_order = self.check("**AIDP V1.2.5**（最后更新：2026-11-24）\n### V1.2.4（2026-11-12）\n### V1.2.5（2026-11-24）\n")
        self.assertTrue(any("最上方" in x for x in wrong_order))
        wrong_date = self.check("**AIDP V1.2.5**（最后更新：2026-11-24）\n### V1.2.5（2026-11-20）\n")
        self.assertTrue(any("日期" in x for x in wrong_date))
        self.assertTrue(self.check("没有条目"))


class UpgradeStateReportTest(unittest.TestCase):
    """升级后只读提示：语义变化的配置键、仍在生效的护栏关闭开关。只提示，不改值、不删文件。"""

    def report(self, root, have):
        rep = S.Report()
        S.report_config_state(root, have, rep)
        return rep.warnings

    def test_reinterpreted_budget_keys_are_called_out_with_value_kept(self):
        with H.TempRepo() as root:
            have = ("execution_policy:\n  execution_budget:\n    agents: 8\n    processes: 24   # 旧：累计启动数\n"
                    "    scanned_files: 5000\ncicd:\n  auto_trigger: true\n")
            warnings = "\n".join(self.report(root, have))
            for key, needle in (("execution_budget.agents", "同时运行的上限"), ("execution_budget.processes", "并发上限"),
                                ("execution_budget.scanned_files", "硬上限"), ("cicd.auto_trigger", "兼容旧键")):
                self.assertIn(key, warnings)
                self.assertIn(needle, warnings)

    def test_reinterpretation_notes_only_for_projects_upgrading_from_below_the_start_version(self):
        have = ("execution_policy:\n  execution_budget:\n    agents: 8\n    processes: 24\n    scanned_files: 5000\n"
                "cicd:\n  auto_trigger: true\n")
        def report(project_version):
            rep = S.Report()
            with H.TempRepo() as root:
                S.report_config_state(root, have, rep, project_version)
            return "\n".join(rep.warnings)
        below_all = report("V1.1.0")
        self.assertIn("execution_budget.agents", below_all)
        self.assertIn("cicd.auto_trigger", below_all)
        between = report("V1.2.0")  # 已过 auto_trigger 的 V1.2.0，仍低于 V1.2.5 的预算语义变化
        self.assertIn("execution_budget.agents", between)
        self.assertNotIn("cicd.auto_trigger", between)
        for already_new in ("V1.2.5", "V1.2.6"):  # 已在新版本上的项目：--force 重复升级不再重复告警
            warnings = report(already_new)
            self.assertNotIn("含义自", warnings, already_new)
        self.assertIn("execution_budget.agents", report(None))  # 原版本未知：保守出示
        self.assertIn("execution_budget.agents", report("not-a-version"))

    def test_inline_budget_and_guard_state_are_reported_without_changing_config(self):
        with H.TempRepo() as root:
            config = root / "memory/aidp-config.yaml"
            config.parent.mkdir()
            have = ("execution_policy: {execution_budget: {agents: 8, processes: 24, scanned_files: 5000}}\n"
                    "entry_guard: {enabled: false}\ntest_guard: {enabled: true}\n")
            config.write_bytes(have.encode())
            warnings = "\n".join(self.report(root, have))
            for key in ("execution_budget.agents", "execution_budget.processes", "execution_budget.scanned_files",
                        "entry_guard.enabled: false"):
                self.assertIn(key, warnings)
            self.assertNotIn("test_guard.enabled", warnings)
            self.assertEqual(config.read_bytes(), have.encode())

    def test_unknown_keys_are_reported_after_config_sync_but_preserved(self):
        with H.TempRepo() as root:
            config = root / "memory/aidp-config.yaml"
            config.parent.mkdir()
            template = (L.SKILL_DIR / L.CONFIG_TPL_REL).read_bytes()
            have = (template.decode() + "\nentry_gaurd:\n  enabled: false\n"
                    "custom_user:\n  team_option: keep\n").replace(
                        "  provider: github-actions", "  provider: github-actions\n  providre: none")
            config.write_bytes(have.encode())
            report = S.Report()
            S.sync_config(root, {}, report, S.Backup(root, report), previous_template=template)
            warnings = "\n".join(report.warnings)
            self.assertIn("entry_gaurd", warnings)
            self.assertIn("cicd.providre", warnings)
            self.assertNotIn("custom_user.team_option", warnings)
            self.assertEqual(config.read_bytes(), have.encode())

    def test_unset_or_null_values_are_not_reported(self):
        with H.TempRepo() as root:
            self.assertEqual(self.report(root, "execution_policy: null\ncicd:\n  auto_trigger: null\n"), [])

    def test_guard_off_switches_are_reported_not_deleted(self):
        with H.TempRepo() as root:
            legacy = root / "memory/.pretool-guard-off"
            legacy.parent.mkdir(parents=True, exist_ok=True)
            legacy.write_text("")
            warnings = "\n".join(self.report(root, "entry_guard:\n  enabled: false\ntest_guard:\n  enabled: true\n"))
            self.assertIn("entry_guard.enabled: false", warnings)
            self.assertNotIn("test_guard.enabled", warnings)
            self.assertIn("memory/.pretool-guard-off", warnings)
            self.assertIn("不会自动恢复", warnings)
            self.assertTrue(legacy.exists(), "只提示，绝不自动删除")
            self.assertEqual(self.report(root, "entry_guard:\n  enabled: true\n")[0].count("pretool-guard-off"), 2)


class _NativeUpgradeFixture(unittest.TestCase):
    """仅冻结本组需要的运行源，避免并行维护时真源变化影响升级判据。"""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="aidp-upgrade-source-")
        self.addCleanup(temporary.cleanup)
        source = Path(temporary.name)
        for directory in L.RUNTIME_DIRS:
            (source / directory).mkdir()
            (source / directory / "README.md").write_text("# Runtime fixture\n")
        (source / "scripts/notify.py").write_text(
            'print(\'{"ready": false, "reason": "notify.enabled=false"}\')\n')
        patcher = mock.patch.object(S, "_runtime_source", return_value=source)
        patcher.start()
        self.addCleanup(patcher.stop)


class NativeBackupRetentionTest(_NativeUpgradeFixture):
    def options(self, mode="upgrade"):
        return Namespace(mode=mode, agent="claude", user="alice", json=True,
                         version="V0.1.0", name_cn=None, force=False,
                         adapter_mode="copy", no_agent_sync=True,
                         keep_backups=1, keep_days=1, branch_policy=None)

    def old_backups(self, root):
        paths = [root / f".aidp-backup-{stamp}" for stamp in
                 ("20000101000000", "20010101000000", "29990101000000")]
        for path in paths:
            path.mkdir()
            (path / "evidence.txt").write_text("recovery evidence\n")
        return paths

    def test_success_prunes_expired_backups_but_protects_current_snapshot(self):
        with H.TempRepo() as root, mock.patch.object(S, "_install_native_skill"):
            S.run(root, self.options("init"))
            expired1, expired2, future = self.old_backups(root)
            script = root / ".claude/scripts/notify.py"
            customized = script.read_bytes() + b"\n# project edit\n"
            script.write_bytes(customized)
            options = self.options()
            options.keep_days = 0  # 当前备份被未来时间戳挤出最近一份，仍必须显式保护。
            result = S.run(root, options)
            self.assertFalse(expired1.exists())
            self.assertFalse(expired2.exists())
            self.assertTrue(future.exists(), "按时间戳排序最新的备份仍按原有策略保留")
            current = root / result["backup"]
            self.assertEqual((current / ".claude/scripts/notify.py").read_bytes(), customized)
            self.assertEqual({item["path"] for item in result["actions"] if item["op"] == "prune"},
                             {expired1.name, expired2.name})

    def test_failed_install_does_not_prune_any_backup(self):
        with H.TempRepo() as root, mock.patch.object(S, "_install_native_skill"):
            S.run(root, self.options("init"))
            previous = self.old_backups(root)
            script = root / ".claude/scripts/notify.py"
            original = script.read_bytes() + b"\n# recover this edit\n"
            script.write_bytes(original)
            with mock.patch.object(S, "diagnose_notify_config", side_effect=OSError("late install failure")), \
                    mock.patch.object(L, "prune_backups", wraps=L.prune_backups) as prune:
                with self.assertRaisesRegex(OSError, "late install failure"):
                    S.run(root, self.options())
            prune.assert_not_called()
            self.assertTrue(all(path.exists() for path in previous))
            self.assertEqual(script.read_bytes(), original)

    def test_blocked_or_protected_install_does_not_prune(self):
        with H.TempRepo() as root:
            previous = self.old_backups(root)
            for result in ({"status": "blocked", "contract_decision": "overwrite"},
                           {"contract_decision": "protect"}):
                with self.subTest(result=result), \
                        mock.patch.object(S, "_run_native_impl", return_value=result), \
                        mock.patch.object(L, "prune_backups", wraps=L.prune_backups) as prune:
                    S._run_native(root, self.options(), "upgrade", ["claude"], "argument")
                prune.assert_not_called()
            self.assertTrue(all(path.exists() for path in previous))


class SameVersionScriptRetirementTest(_NativeUpgradeFixture):
    def options(self, mode="upgrade"):
        return Namespace(mode=mode, agent="claude", user="alice", json=True,
                         version="V0.1.0", name_cn=None, force=False,
                         adapter_mode="copy", no_agent_sync=True,
                         keep_backups=0, keep_days=1, branch_policy=None)

    def register(self, runtime, relative, user_owned=False):
        path = runtime / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"# previous delivered file\n")
        manifest = runtime_layout._read_manifest(runtime)
        manifest["files"][relative] = runtime_layout._file_metadata(path)
        if user_owned:
            manifest.setdefault("user_files", []).append(relative)
        runtime_layout._write_manifest(runtime, manifest)
        return path

    def test_removal_only_change_refreshes_managed_scripts(self):
        with H.TempRepo() as root, mock.patch.object(S, "_install_native_skill"):
            S.run(root, self.options("init"))
            relative = "scripts/retired-script.py"
            old = self.register(root / ".claude", relative)
            result = S.run(root, self.options())
            self.assertEqual(result["contract_decision"], "fill")
            self.assertFalse(old.exists())
            self.assertIn(relative, result["removed_contracts"])
            self.assertTrue((root / result["backup"] / ".claude" / relative).is_file())

    def test_modified_retired_scripts_are_reported_and_user_files_are_retained(self):
        with H.TempRepo() as root, mock.patch.object(S, "_install_native_skill"):
            S.run(root, self.options("init"))
            runtime = root / ".claude"
            relative = "scripts/retired-script.py"
            old = self.register(runtime, relative)
            registered_user = self.register(runtime, "scripts/team-managed.py", user_owned=True)
            retired_rule = self.register(runtime, "rules/retired-rule.md")
            private = runtime / "scripts/team-private.py"
            private.write_bytes(b"# project-only script\n")
            old.write_bytes(b"# customized retired script\n")
            result = S.run(root, self.options())
            self.assertFalse(old.exists())
            self.assertIn(relative, result["removed_modified"])
            self.assertEqual((root / result["backup"] / ".claude" / relative).read_bytes(),
                             b"# customized retired script\n")
            self.assertTrue(registered_user.exists())
            self.assertEqual(private.read_bytes(), b"# project-only script\n")
            self.assertTrue(retired_rule.exists(), "同版本门控规则仍保留")
            self.assertNotIn("scripts/team-managed.py", result["removed_contracts"])
            self.assertNotIn("scripts/team-private.py", result["removed_contracts"])


class ConfigSubKeySafetyTest(unittest.TestCase):
    def assert_yaml_value(self, text, expected):
        # 脚手架保持零第三方依赖；有 PyYAML 时额外用严格解析器验证合法性。
        try:
            import yaml
        except ImportError:
            return
        self.assertEqual(yaml.safe_load(text), expected)

    def test_nonempty_top_level_values_are_preserved_without_invalid_children(self):
        for key, value in (("cicd", "{provider: none, auto_trigger: false}"),
                           ("notify", "{enabled: false, channel: local}"),
                           ("commit_gate", "{enabled: false, mode: custom}"),
                           ("cicd", "false"), ("notify", "[local, email]"),
                           ("commit_gate", "null"), ("notify", "|\n  custom text")):
            with self.subTest(key=key, value=value):
                have = f"{key}: {value}\n"
                skipped = []
                result, filled = S._fill_missing_sub_keys(have, f"{key}:\n  new_key: true\n", skipped)
                self.assertEqual(result, have)
                self.assertEqual(filled, [])
                self.assertEqual(skipped, [key])

    def test_sync_config_reports_preserved_inline_sections(self):
        have = ("cicd: {provider: none, auto_trigger: false}\n"
                "notify: {enabled: false, channel: local}\n"
                "commit_gate: {enabled: false, mode: custom}\n")
        template = "".join(f"{key}:\n  new_key: true\n"
                           for key in ("cicd", "notify", "commit_gate"))
        with H.TempRepo() as root:
            config = root / "memory/aidp-config.yaml"
            config.parent.mkdir()
            config.write_text(have)
            source = root.parent / "config.tpl"
            source.write_text(template)
            report = S.Report()
            with mock.patch.object(L, "CONFIG_TPL_REL", str(source)):
                S.sync_config(root, {}, report, S.Backup(root, report))
            self.assertEqual(config.read_text(), have)
            self.assertTrue(any("未自动补齐" in warning and "cicd、notify、commit_gate" in warning
                                for warning in report.warnings))
            self.assert_yaml_value(config.read_text(), {
                "cicd": {"provider": "none", "auto_trigger": False},
                "notify": {"enabled": False, "channel": "local"},
                "commit_gate": {"enabled": False, "mode": "custom"}})

    def test_block_mapping_and_empty_commented_section_still_fill(self):
        have = "cicd: # keep comment\n  provider: none\nnotify: # empty\n"
        template = "cicd:\n  provider: github\n  auto_trigger: true\nnotify:\n  enabled: false\n"
        result, filled = S._fill_missing_sub_keys(have, template)
        self.assert_yaml_value(result, {
            "cicd": {"provider": "none", "auto_trigger": True}, "notify": {"enabled": False}})
        self.assertEqual(filled, ["cicd.auto_trigger", "notify.enabled"])
        self.assertIn("cicd: # keep comment", result)


class ConfigRetirementTest(unittest.TestCase):
    """构造已交付旧模板；只比较有来源的退休键，不猜测用户字段。"""

    def options(self, mode="upgrade"):
        return Namespace(mode=mode, agent="claude", user="alice", json=True,
                         version="V0.1.0", name_cn=None, force=False,
                         adapter_mode="copy", no_agent_sync=True,
                         keep_backups=1, keep_days=7, branch_policy=None)

    @staticmethod
    def sql_verify_fill():
        """新模板 deployment 段里的 sql_verify 子键：升级时作为缺失子键补进用户已有的 deployment 段（CRLF 项目保持 CRLF）。"""
        text = S.aidp_config.TEMPLATE
        block = re.search(r"(?ms)^deployment:\n(.*?)(?=^[A-Za-z_][\w-]*:)", text).group(1)
        return block.rstrip("\n").replace("\n", "\r\n").encode() + b"\r\n"

    def prepare_upgrade(self, root, modified=False):
        with mock.patch.object(S, "_install_native_skill"):
            S.run(root, self.options("init"))
        incoming = (L.SKILL_DIR / L.CONFIG_TPL_REL).read_bytes()
        # 旧模板 / 旧配置都早于 deployment.sql_verify：摘掉新模板自带的 deployment 段，只留退休键 deployment.backup
        legacy_incoming = re.sub(rb"(?ms)^deployment:\n.*?(?=^[A-Za-z_][\w-]*:)", b"", incoming, count=1)
        previous = legacy_incoming + b"\ndeployment:\n  backup: null\n"
        installed = root / ".claude/skills/aidp-code-engineer"
        path = installed / L.CONFIG_TPL_REL
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(previous)
        (installed / ".aidp-scaffold-generated").write_text("aidp-code-engineer\n")
        config = root / "memory/aidp-config.yaml"
        legacy_text = re.sub(r"(?ms)^deployment:\n.*?(?=^[A-Za-z_][\w-]*:)", "", config.read_text(), count=1)
        data = legacy_text + ("\n# deployment user note\ndeployment:\n"
                                    "  backup: " + ("custom-backup" if modified else "null") +
                                    "\n  custom_option: keep\ncustom_user:\n  note: keep exactly\n")
        config.write_bytes(data.replace("\n", "\r\n").encode())
        return config, path

    def test_upgrade_removes_old_default_keeps_users_and_is_idempotent(self):
        with H.TempRepo() as root:
            config, old_template = self.prepare_upgrade(root)
            before = config.read_bytes()
            result = S.run(root, self.options())
            self.assertNotIn(b"  backup: null", config.read_bytes())
            # 契约更新：退休键清掉后，新模板的 deployment.sql_verify 作为缺失子键补进用户已有的 deployment 段，其余字节一字不动
            self.assertEqual(config.read_bytes(), before.replace(b"  backup: null\r\n", b"").replace(
                b"  custom_option: keep\r\n", b"  custom_option: keep\r\n" + self.sql_verify_fill()))
            self.assertEqual(old_template.read_bytes(), (L.SKILL_DIR / L.CONFIG_TPL_REL).read_bytes())
            self.assertTrue(any("deployment.backup" in x.get("why", "") for x in result["actions"]))
            once = config.read_bytes()
            second = S.run(root, self.options())
            self.assertEqual(config.read_bytes(), once)
            self.assertFalse(any(x["path"] == "memory/aidp-config.yaml" for x in second["actions"]))

    def test_cross_version_upgrade_snapshots_config_before_runtime_replacement(self):
        with H.TempRepo() as root:
            config, old_template = self.prepare_upgrade(root)
            old_bytes = old_template.read_bytes()
            scaffold_marker.write_version(root, "V0.0.1")
            before = config.read_bytes()
            events = []
            render, sync = runtime_layout.render_runtime, S.sync_config

            def render_observed(*args, **kwargs):
                events.append("render")
                return render(*args, **kwargs)

            def sync_observed(*args, **kwargs):
                self.assertEqual(events, ["render"])
                self.assertEqual(kwargs["previous_template"], old_bytes)
                events.append("config")
                return sync(*args, **kwargs)

            with mock.patch.object(runtime_layout, "render_runtime", side_effect=render_observed), \
                    mock.patch.object(S, "sync_config", side_effect=sync_observed):
                result = S.run(root, self.options())
            self.assertEqual(result["contract_decision"], "overwrite")
            self.assertEqual(config.read_bytes(), before.replace(b"  backup: null\r\n", b"")
                             .replace(b"  custom_option: keep\r\n", b"  custom_option: keep\r\n" + self.sql_verify_fill())
                             .replace(b"version: V0.0.1", b"version: " + BUNDLE_VERSION.encode()))
            self.assertEqual(old_template.read_bytes(), (L.SKILL_DIR / L.CONFIG_TPL_REL).read_bytes())
            self.assertFalse(result["pending"], result["rewrite_queue"])

    def test_upgrade_preserves_changed_retired_key_and_warns(self):
        with H.TempRepo() as root:
            config, _ = self.prepare_upgrade(root, modified=True)
            before = config.read_bytes()
            result = S.run(root, self.options())
            # 契约更新：被改过的退休键原样保留；新模板的 sql_verify 子键照常补进该段
            self.assertEqual(config.read_bytes(), before.replace(
                b"  custom_option: keep\r\n", b"  custom_option: keep\r\n" + self.sql_verify_fill()))
            self.assertTrue(any("退休" in x and "deployment.backup" in x for x in result["warnings"]))
            self.assertFalse(result["pending"], result["rewrite_queue"])

    def test_missing_old_baseline_preserves_unknown_fields_with_notice(self):
        with H.TempRepo() as root:
            config, previous = self.prepare_upgrade(root)
            previous.unlink()
            # 不在静态退休表里的键没有任何来源可证明已退休：无旧基线时原样保留并提示。
            config.write_bytes(config.read_bytes() + b"team_extra:\r\n  note: keep\r\n")
            before = config.read_bytes()
            result = S.run(root, self.options())
            # 静态退休表里的 deployment.backup 即使没有旧基线也按确定性规则清理；其余字节一字不动。
            self.assertEqual(config.read_bytes(), before.replace(b"  backup: null\r\n", b"").replace(
                b"  custom_option: keep\r\n", b"  custom_option: keep\r\n" + self.sql_verify_fill()))
            self.assertTrue(any("旧配置模板" in x and "退休" in x
                                and "team_extra" in x for x in result["warnings"]))
            self.assertFalse(any("旧配置模板" in x and "deployment.backup" in x for x in result["warnings"]),
                             result["warnings"])

    def test_unsafe_structure_warns_with_full_retired_key_path(self):
        previous = "deployment:\n  nested:\n    backup: null\n"
        for have in ("deployment:\n  nested: &custom\n    backup: null\n",
                     "deployment:\n  nested:\n    backup: null\n    backup: custom\n"):
            with self.subTest(have=have):
                result, removed, review = S._retire_config_keys(have, previous, "deployment: {}\n")
                self.assertEqual(result, have)
                self.assertFalse(removed)
                self.assertTrue(any("deployment.nested.backup" in item for item in review), review)

    def test_alias_inside_list_makes_retirement_unsafe(self):
        previous = "deployment:\n  backup: [&shared old]\nother:\n  values: [*shared]\n"
        result, removed, review = S._retire_config_keys(previous, previous,
                                                       "other:\n  values: []\n")
        self.assertEqual(result, previous)
        self.assertFalse(removed)
        self.assertTrue(any("deployment.backup" in item for item in review))

    def test_multiline_retired_value_is_not_deleted_when_blank_lines_change(self):
        previous = "deployment:\n  backup: |\n    one\n\n    two\n"
        have = previous.replace("one\n\n", "one\n")
        result, removed, review = S._retire_config_keys(have, previous, "deployment:\n  keep: true\n")
        self.assertEqual(result, have)
        self.assertFalse(removed)
        self.assertTrue(any("deployment.backup" in item for item in review))

    def test_marker_same_values_preserve_commented_header_and_null_spelling(self):
        for header in ("scaffold:", "scaffold: # version stamps"):
            for null in ("~", ""):
                with self.subTest(header=header, null=null), H.TempRepo() as root:
                    path = root / "memory/aidp-config.yaml"
                    path.parent.mkdir()
                    original = (header + '\r\n  version: "V0.0.1" # pinned\r\n'
                                + "  pending: " + null + " # no upgrade\r\n").encode()
                    path.write_bytes(original)
                    with mock.patch.object(scaffold_marker, "_write", wraps=scaffold_marker._write) as write:
                        scaffold_marker.write_version(root, "V0.0.1")
                        write.assert_not_called()
                    self.assertEqual(path.read_bytes(), original)
                    self.assertEqual(scaffold_marker.read_version(root), "V0.0.1")
                    self.assertIsNone(scaffold_marker.read_pending(root))

    def test_marker_empty_scalar_keeps_comment_separated_when_set(self):
        with H.TempRepo() as root:
            path = root / "memory/aidp-config.yaml"
            path.parent.mkdir()
            path.write_bytes(b"scaffold:\r\n  pending: # keep comment\r\n")
            scaffold_marker.write_pending(root, "V0.0.2")
            self.assertEqual(path.read_bytes(), b"scaffold:\r\n  pending: V0.0.2 # keep comment\r\n")

    def test_unreadable_old_template_warns_with_candidate_paths(self):
        with H.TempRepo() as root:
            path = root / "memory/aidp-config.yaml"
            path.parent.mkdir()
            # 用不在静态退休表里的键：没有可信旧模板就没有任何来源能证明它已退休，只能保留并提示。
            path.write_text("legacy_section:\n  flag: null\ncustom_user:\n  keep: true\n")
            report = S.Report()
            S.sync_config(root, {}, report, S.Backup(root, report), previous_template=b"\xff")
            self.assertIn("legacy_section:\n  flag: null\n", path.read_text())
            self.assertTrue(any("legacy_section.flag" in warning for warning in report.warnings))
            self.assertFalse(any("custom_user.keep" in warning for warning in report.warnings))

    def test_marker_changes_only_values_preserving_comments_and_line_endings(self):
        with H.TempRepo() as root:
            config = root / "memory/aidp-config.yaml"
            config.parent.mkdir()
            original = (b"scaffold:\r\n  version: V0.0.1 # pinned\r\n"
                        b"  pending: null # review\r\ncustom_user: {x: keep}")
            config.write_bytes(original)
            scaffold_marker.write_pending(root, "V0.0.2")
            self.assertEqual(config.read_bytes(), original.replace(b"pending: null", b"pending: V0.0.2"))
            once = config.stat().st_mtime_ns
            scaffold_marker.write_pending(root, "V0.0.2")
            self.assertEqual(config.stat().st_mtime_ns, once)
            scaffold_marker.write_version(root, "V0.0.2")
            self.assertEqual(config.read_bytes(), original.replace(b"version: V0.0.1", b"version: V0.0.2"))

    def test_cleanup_failure_restores_original_bytes_and_old_snapshot(self):
        with H.TempRepo() as root:
            config, previous = self.prepare_upgrade(root)
            before, old_bytes = config.read_bytes(), previous.read_bytes()
            observed = []

            def fail_after_config(*args, **kwargs):
                observed.append(config.read_bytes())
                raise OSError("after config retirement")

            with mock.patch.object(S, "_install_native_skill", side_effect=fail_after_config):
                with self.assertRaisesRegex(OSError, "after config retirement"):
                    S.run(root, self.options())
            self.assertNotIn(b"  backup: null", observed[0])
            self.assertEqual(config.read_bytes(), before)
            self.assertEqual(previous.read_bytes(), old_bytes)


class MemoryBodyConflictTest(unittest.TestCase):
    def test_aidp_body_move_does_not_leave_a_conflicting_old_copy(self):
        with H.TempRepo() as root:
            ctx = {"project": "demo", "project_cn": "demo", "user": "alice",
                   "version": "V0.1.0", "date": "2026-11-12"}
            incoming = (L.SKILL_DIR / L.MEMORY_TPL_REL).read_text()
            previous = incoming.replace("开发者母语**中文**", "开发者母语**英文**")
            body = L.render(previous, ctx).replace("{{AIDP_HOME}}", ".agents")
            (root / "CLAUDE.md").write_text(body)
            rep = S.Report()
            S.sync_memory_file(root, ["claude", "codex"], ctx, "overwrite", True, rep,
                               S.Backup(root, rep), previous_template=previous.encode())
            self.assertEqual((root / "CLAUDE.md").read_text(), "@AGENTS.md\n")
            self.assertIn("开发者母语**中文**", (root / "AGENTS.md").read_text())
            S.agent_adapter.validate_memory_bodies(S.agent_adapter.memory_bodies(root))

    def test_upgrade_cli_folds_a_diverged_claude_md_into_custom_with_backup(self):
        """形态统一后，CLAUDE.md 另有内容不再拒绝升级：备份后并入 AGENTS.md「项目自定义」段，CLAUDE.md 转薄壳。"""
        with H.TempRepo() as root:
            scaffold(root, "--agent", "claude,codex")
            claude = "@AGENTS.md\n\n独有的项目规则\n"
            (root / "CLAUDE.md").write_text(claude)
            agents_before = (root / "AGENTS.md").read_text()
            result = H.run_script("scaffold.py", root, "--mode", "upgrade", "--agent", "claude,codex",
                                  "--user", "alice", "--json", check=False)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            merged = (root / "AGENTS.md").read_text()
            self.assertTrue(merged.startswith(agents_before.rstrip("\n")))
            self.assertEqual(L.custom_section(merged).count("独有的项目规则"), 1)
            self.assertEqual((root / "CLAUDE.md").read_text(), "@AGENTS.md\n")
            saved = [b for b, _ in L.scan_backups(root) if (b / "CLAUDE.md").is_file()]
            self.assertEqual((saved[0] / "CLAUDE.md").read_text(), claude)

    def test_migrate_failure_rolls_back_both_original_bodies(self):
        with H.TempRepo() as root:
            original = {"AGENTS.md": b"# Shared rules\nKeep shared text\n",
                        "CLAUDE.md": b"# Local rules\nKeep local text\n"}
            for name, data in original.items():
                (root / name).write_bytes(data)
            options = ConfigRetirementTest().options("migrate")
            options.agent = "claude,codex"
            observed = []

            def fail_after_merge(*args, **kwargs):
                observed.append((root / "CLAUDE.md").read_text())
                self.assertIn("Keep local text", (root / "AGENTS.md").read_text())
                raise OSError("after body merge")

            with mock.patch.object(S, "_install_native_skill", side_effect=fail_after_merge):
                with self.assertRaisesRegex(OSError, "after body merge"):
                    S.run(root, options)
            self.assertEqual(observed, ["@AGENTS.md\n"])
            for name, data in original.items():
                self.assertEqual((root / name).read_bytes(), data)
            self.assertFalse((root / "memory/aidp-config.yaml").exists())
            self.assertFalse((root / ".agents" / runtime_layout.RUNTIME_MANIFEST).exists())

    def test_migrate_converts_only_after_exact_custom_merge(self):
        with H.TempRepo() as root:
            a_body, c_body = "# Team rules\nKeep AGENTS content\n", "# Local rules\nKeep CLAUDE content\n"
            (root / "AGENTS.md").write_text(a_body)
            (root / "CLAUDE.md").write_text(c_body)
            result = scaffold(root, "--mode", "migrate", "--agent", "claude,codex")
            self.assertTrue(result["pending"])
            merged = (root / "AGENTS.md").read_text()
            self.assertIn(a_body.strip(), merged)
            self.assertIn(c_body.strip(), merged)
            self.assertEqual((root / "CLAUDE.md").read_text(), "@AGENTS.md\n")
            second = scaffold(root, "--mode", "upgrade", "--agent", "claude,codex")
            self.assertEqual((root / "AGENTS.md").read_text(), merged)
            self.assertFalse(any(a["path"] in ("AGENTS.md", "CLAUDE.md")
                                 for a in second["actions"]))


class BranchPolicyTest(unittest.TestCase):
    def setUp(self):
        # 随包模板必须就是最新配置真源的渲染结果（镜像一致时恒成立）；不再把 CONFIG_TPL_REL 补丁成越出
        # 受管边界的绝对路径——生产里它始终是相对路径，snapshot_config_template 的包含性检查必须保持严格。
        from mirror_to_bundle import render_config_tpl
        want = render_config_tpl((H.REPO / "memory/aidp-config.yaml").read_text(encoding="utf-8"))
        have = (L.SKILL_DIR / L.CONFIG_TPL_REL).read_text(encoding="utf-8")
        self.assertEqual(have, want, "随包 aidp-config.yaml.tpl 落后于 memory/aidp-config.yaml，先跑 mirror_to_bundle.py")

    def options(self, mode="init", policy=None):
        return Namespace(mode=mode, agent="claude", user="alice", json=True,
                         version="V0.1.0", name_cn=None, force=False,
                         adapter_mode="copy", no_agent_sync=True,
                         keep_backups=1, keep_days=7, branch_policy=policy)

    @staticmethod
    def snapshot(root):
        return {p.relative_to(root).as_posix():
                ("link", os.readlink(p)) if p.is_symlink() else
                ("dir", None) if p.is_dir() else ("file", p.read_bytes())
                for p in root.rglob("*")}

    def test_install_unset_upgrade_preserves_or_explicitly_changes(self):
        with H.TempRepo() as root, mock.patch.object(S, "_install_native_skill"):
            result = S.run(root, self.options())
            self.assertIsNone(result["branch_policy"])
            self.assertTrue(result["needs_choice"])
            self.assertIsNone(S.aidp_config.read_branch_policy(root))
            self.assertIn("branch_policy: null", (root / "memory/aidp-config.yaml").read_text())
            for policy in ("new", None, "current"):
                result = S.run(root, self.options("upgrade", policy))
                expected = policy or "new"
                self.assertEqual(result["branch_policy"], expected)
                self.assertFalse(result["needs_choice"])
                self.assertEqual(S.aidp_config.read_branch_policy(root), expected)

    def test_init_and_migrate_explicit_choices_do_not_change_git_branch(self):
        for mode, policy in (("init", "current"), ("migrate", "new")):
            with self.subTest(mode=mode), H.TempRepo() as root, \
                    mock.patch.object(S, "_install_native_skill"):
                git_before = self.snapshot(root / ".git")
                result = S.run(root, self.options(mode, policy))
                self.assertEqual(result["branch_policy"], policy)
                self.assertEqual(self.snapshot(root / ".git"), git_before)

    def test_detect_is_read_only_for_unset_selected_and_non_git(self):
        with H.TempRepo() as root:
            for policy in (None, "current", "new"):
                if policy is not None:
                    S.aidp_config.set_scalar(root, "development.branch_policy", policy)
                before = self.snapshot(root)
                result = scaffold(root, "--detect")
                self.assertEqual(result["vcs_mode"], "git")
                self.assertEqual(result["branch_policy"], policy)
                self.assertEqual(result["needs_choice"], policy is None)
                self.assertEqual(self.snapshot(root), before)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            result = scaffold(root, "--detect")
            self.assertEqual(result["vcs_mode"], "none")
            self.assertIsNone(result["branch_policy"])
            self.assertFalse(result["needs_choice"])
            self.assertEqual(list(root.iterdir()), [])

    def test_invalid_policy_rejected_before_any_install_write(self):
        with H.TempRepo() as root:
            before = self.snapshot(root)
            result = H.run_script("scaffold.py", root, "--branch-policy", "feature", check=False)
            self.assertEqual(result.returncode, 2)
            self.assertEqual(self.snapshot(root), before)
            S.aidp_config.ensure(root)
            path = root / "memory/aidp-config.yaml"
            path.write_text("development:\n  branch_policy: feature\n", encoding="utf-8")
            before = self.snapshot(root)
            with self.assertRaisesRegex(ValueError, "branch_policy"):
                S.run(root, self.options())
            result = H.run_script("scaffold.py", root, "--detect", check=False)
            self.assertEqual(result.returncode, 2)
            self.assertEqual(self.snapshot(root), before)

    def test_upgrade_inline_policy_preserves_extra_keys_and_comment(self):
        with H.TempRepo() as root, mock.patch.object(S, "_install_native_skill"):
            path = root / "memory/aidp-config.yaml"
            path.parent.mkdir()
            inline = "development: {branch_policy: current, extra: keep} # keep comment\n"
            path.write_text(inline, encoding="utf-8")
            result = S.run(root, self.options("upgrade", "new"))
            self.assertEqual(result["branch_policy"], "new")
            self.assertIn(inline.replace("current", "new"), path.read_text(encoding="utf-8"))
            self.assertEqual(S.aidp_config.get(root, "development.extra"), "keep")
            self.assertNotIn("  branch_policy:", path.read_text(encoding="utf-8"))
            result = S.run(root, self.options("upgrade"))
            self.assertEqual(result["branch_policy"], "new")
            self.assertIn(inline.replace("current", "new"), path.read_text(encoding="utf-8"))

    def test_policy_write_uses_install_rollback(self):
        with H.TempRepo() as root:
            S.aidp_config.set_scalar(root, "development.branch_policy", "current")
            path = root / "memory/aidp-config.yaml"
            before = path.read_bytes()
            with mock.patch.object(S, "_install_native_skill", side_effect=OSError("after config")):
                with self.assertRaisesRegex(OSError, "after config"):
                    S.run(root, self.options("upgrade", "new"))
            self.assertEqual(path.read_bytes(), before)
            self.assertEqual(S.aidp_config.read_branch_policy(root), "current")

    def test_policy_write_preserves_project_path_safety(self):
        with H.TempRepo() as root, tempfile.TemporaryDirectory() as external:
            target = Path(external)
            (root / "memory").symlink_to(target, target_is_directory=True)
            with self.assertRaisesRegex(ValueError, "symlink"):
                S.run(root, self.options(policy="new"))
            self.assertEqual(list(target.iterdir()), [])


class ProjectVisibilityTest(unittest.TestCase):
    """A3：项目性质 project.visibility 的一次性选择——init / migrate / upgrade 沿用现值，缺失时只提示待选择。"""

    def options(self, mode="init", visibility=None, version="V0.1.0"):
        return Namespace(mode=mode, agent="claude", user="alice", json=True,
                         version=version, name_cn=None, force=False,
                         adapter_mode="copy", no_agent_sync=True,
                         keep_backups=1, keep_days=7, branch_policy=None, visibility=visibility)

    def config(self, root):
        return (root / "memory/aidp-config.yaml").read_text(encoding="utf-8")

    def test_unset_install_reports_pending_choice_and_writes_null(self):
        with H.TempRepo() as root, mock.patch.object(S, "_install_native_skill"):
            result = S.run(root, self.options())
            self.assertIsNone(result["visibility"])
            self.assertTrue(result["visibility_needs_choice"])
            self.assertTrue(any("项目性质" in w for w in result["warnings"]), result["warnings"])
            self.assertIn("visibility: null", self.config(root))

    def test_explicit_choice_is_saved_and_later_runs_keep_or_change_it(self):
        for mode in ("init", "migrate"):
            with self.subTest(mode=mode), H.TempRepo() as root, mock.patch.object(S, "_install_native_skill"):
                result = S.run(root, self.options(mode, "internal"))
                self.assertEqual("internal", result["visibility"])
                self.assertFalse(result["visibility_needs_choice"])
                self.assertFalse(any("项目性质" in w for w in result["warnings"]))
                self.assertIn("visibility: internal", self.config(root))
                kept = S.run(root, self.options("upgrade"))            # 沿用现值，不再询问
                self.assertEqual("internal", kept["visibility"])
                self.assertFalse(kept["visibility_needs_choice"])
                changed = S.run(root, self.options("upgrade", "public"))
                self.assertEqual("public", changed["visibility"])

    def test_upgrade_of_legacy_config_without_the_key_asks_once(self):
        with H.TempRepo() as root, mock.patch.object(S, "_install_native_skill"):
            S.run(root, self.options())
            path = root / "memory/aidp-config.yaml"
            path.write_text("\n".join(l for l in self.config(root).splitlines()
                                      if not l.strip().startswith("visibility:")) + "\n", encoding="utf-8")
            self.assertNotIn("visibility:", self.config(root).replace("project.visibility", ""))
            result = S.run(root, self.options("upgrade"))
            self.assertIn("visibility: null", self.config(root), "升级补齐缺失的配置键")
            self.assertTrue(result["visibility_needs_choice"])

    def test_invalid_visibility_is_rejected_before_any_write(self):
        with H.TempRepo() as root, mock.patch.object(S, "_install_native_skill"):
            with self.assertRaisesRegex(ValueError, "visibility"):
                S.run(root, self.options(visibility="secret"))
            self.assertFalse((root / "memory").exists())
        with H.TempRepo() as root:
            p = H.run_script("scaffold.py", root, "--visibility", "secret", check=False)
            self.assertEqual(2, p.returncode)

    def test_detect_reports_state_and_stays_read_only(self):
        with H.TempRepo() as root:
            before = BranchPolicyTest.snapshot(root)
            result = scaffold(root, "--detect")
            self.assertIsNone(result["visibility"])
            self.assertTrue(result["visibility_needs_choice"])
            self.assertEqual(BranchPolicyTest.snapshot(root), before)
            S.aidp_config.set_scalar(root, "project.visibility", "internal")
            chosen = scaffold(root, "--detect")
            self.assertEqual("internal", chosen["visibility"])
            self.assertFalse(chosen["visibility_needs_choice"])

    def test_gitignore_credential_wording_follows_visibility(self):
        wording = "绝不入库"
        for visibility, expect in (("public", True), ("internal", False), (None, True)):
            with self.subTest(visibility=visibility), H.TempRepo() as root, \
                    mock.patch.object(S, "_install_native_skill"):
                S.run(root, self.options(visibility=visibility))
                text = (root / ".gitignore").read_text(encoding="utf-8")
                self.assertIn("env/.env", text, "忽略规则本身不随项目性质变化")
                self.assertEqual(expect, wording in text, text)

    def test_credential_tracking_is_downgraded_for_internal_in_verify(self):
        for visibility, expect_error in (("public", True), ("internal", False)):
            with self.subTest(visibility=visibility), H.TempRepo() as root:
                scaffold(root, "--version", "V0.1.0", "--agent", "claude", "--visibility", visibility)
                (root / "env").mkdir(exist_ok=True)
                (root / "env/.env").write_text("DB_PASSWORD=x\n", encoding="utf-8")
                subprocess.run(["git", "-C", str(root), "add", "-f", "env/.env"], check=True, capture_output=True)
                rc, errors, out = H.verify(root)
                self.assertEqual(expect_error, any("凭证类文件被 git 跟踪" in e for e in errors), out)
                if not expect_error:
                    self.assertIn("项目性质=内部", out)


class FirstVersionDeploymentSkeletonTest(unittest.TestCase):
    """A2：docs/deployment 下无更早版本即首版——不建增量目录；后续版本才建。"""

    def options(self, mode="init", version="V0.1.0"):
        return Namespace(mode=mode, agent="claude", user="alice", json=True,
                         version=version, name_cn=None, force=False,
                         adapter_mode="copy", no_agent_sync=True,
                         keep_backups=1, keep_days=7, branch_policy=None, visibility=None)

    def test_first_version_gets_full_track_dirs_only(self):
        with H.TempRepo() as root, mock.patch.object(S, "_install_native_skill"):
            S.run(root, self.options())
            base = root / "docs/deployment/V0.1.0"
            self.assertTrue((base / "sql/全量").is_dir() and (base / "配置文件/全量").is_dir())
            self.assertFalse((base / "sql/增量").exists())
            self.assertFalse((base / "配置文件/增量").exists())

    def test_later_version_gets_incremental_dirs(self):
        with H.TempRepo() as root, mock.patch.object(S, "_install_native_skill"):
            S.run(root, self.options())
            S.run(root, self.options("upgrade", "V0.2.0"))
            base = root / "docs/deployment/V0.2.0"
            self.assertTrue((base / "sql/增量").is_dir() and (base / "配置文件/增量").is_dir())
            self.assertFalse((root / "docs/deployment/V0.1.0/sql/增量").exists(), "已有首版不回头补建")

    def test_version_dirs_helper_and_numeric_ordering(self):
        self.assertNotIn("docs/deployment/V0.1.0/sql/增量", L.version_dirs("V0.1.0", "u", first=True))
        self.assertIn("docs/deployment/V0.1.0/sql/增量", L.version_dirs("V0.1.0", "u"))
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "docs/deployment/V0.11.0").mkdir(parents=True)
            self.assertTrue(L.is_first_deployment_version(root, "V0.9.0"), "V0.9.0 早于 V0.11.0")
            self.assertFalse(L.is_first_deployment_version(root, "V0.12.0"))
            (root / "docs/deployment/归档").mkdir()
            (root / "docs/deployment/tools").mkdir()
            self.assertTrue(L.is_first_deployment_version(root, "V0.9.0"), "归档 / tools 不是版本")

    def test_verify_does_not_demand_incremental_dirs_for_first_version(self):
        with H.TempRepo() as root:
            scaffold(root, "--version", "V0.1.0", "--agent", "claude")
            rc, errors, out = H.verify(root)
            self.assertEqual([], errors, out)
            self.assertFalse((root / "docs/deployment/V0.1.0/sql/增量").exists())


class InitSmokeTest(unittest.TestCase):
    def _init(self, agents):
        with H.TempRepo() as root:
            env = fake_dsh_env(root)[0] if "dsh" in agents.split(",") else None
            res = scaffold(root, "--version", "V0.1.0", "--agent", agents, env=env)
            self.assertEqual(res["mode"], "init")
            self.assertEqual(res["agent_source"], "argument")
            self.assertFalse(res["pending"], res["rewrite_queue"])
            self.assertEqual(scaffold_marker.read_version(root), BUNDLE_VERSION)
            for ag in agents.split(","):
                self.assertTrue((root / {"claude": ".claude", "codex": ".codex", "dsh": ".dsh"}[ag]).is_dir())
            rc, errors, out = H.verify(root)
            self.assertEqual(errors, [], out)
            self.assertEqual(rc, 0, out)
            rc, out = agent_sync_check(root)
            self.assertEqual(rc, 0, out)
            skill_root = root / (".claude/skills" if agents == "claude" else ".agents/skills")
            self.assertTrue((skill_root / "aidp-code-engineer/scripts/verify.py").is_file())
            self.assertTrue((root / ".gitignore").read_text().startswith(L.GITIGNORE_BEGIN))
            self.assertIn("name: demo", (root / "memory/aidp-config.yaml").read_text())
            # 幂等：同版本再跑不产生契约写入、不备份
            again = scaffold(root)
            self.assertEqual(again["mode"], "upgrade")
            self.assertEqual(again["contract_decision"], "fill")
            self.assertFalse([a for a in again["actions"] if a["op"] in ("create", "update", "backup", "queue")],
                             again["actions"])
            return {n: (root / n).read_text(encoding="utf-8") if (root / n).exists() else None
                    for n in ("CLAUDE.md", "AGENTS.md")}

    def test_claude_only(self):
        # 形态统一：只有 Claude Code 时正文同样在 AGENTS.md，CLAUDE.md 为 @AGENTS.md 薄壳
        files = self._init("claude")
        self.assertTrue(L.is_shell(files["CLAUDE.md"]))
        self.assertIn("# demo", files["AGENTS.md"])
        self.assertIn(L.CUSTOM_HEADING, files["AGENTS.md"])
        self.assertNotIn("{{", files["AGENTS.md"])

    def test_codex_only(self):
        files = self._init("codex")
        self.assertTrue(L.is_shell(files["CLAUDE.md"]))
        self.assertIn("# demo", files["AGENTS.md"])

    def test_all_agents(self):
        files = self._init("claude,codex,dsh")
        self.assertIn("# demo", files["AGENTS.md"])
        self.assertTrue(L.is_shell(files["CLAUDE.md"]))


class NativeRuntimeLayoutContractTest(unittest.TestCase):
    RUNTIME_DIRS = (
        "agents", "commands", "flows", "hooks", "plugins", "reference", "rules",
        "scripts", "skills", "templates",
    )

    def _assert_runtime_contract(self, root, rel):
        runtime = root / rel
        for dirname in self.RUNTIME_DIRS:
            self.assertTrue((runtime / dirname).is_dir(), f"runtime 缺目录: {rel}/{dirname}")
        # ★ 安装器与运行契约的边界改由 **manifest** 划，不再由目录位置划：
        #   运行根降层后 `<运行根>/skills/` 既放公共 SKILL、也放安装器自身（Agent 的发现位
        #   就是这里）。所以它**存在是正常的**，真正要守的是"它不进运行包清单"。
        manifest_path = runtime / runtime_layout.RUNTIME_MANIFEST
        if manifest_path.is_file():
            files = json.loads(manifest_path.read_text(encoding="utf-8"))["files"]
            leaked = sorted(k for k in files if k.startswith("skills/aidp-code-engineer/"))
            self.assertEqual(leaked, [], f"安装器不得进运行包清单：{leaked[:3]}")
        self.assertFalse((runtime / "memory").exists())
        self.assertFalse((runtime / "scripts/tests").exists())
        self.assertFalse((runtime / "scripts/design-goals-baseline.txt").exists())

    def _assert_fully_materialized(self, root, *relative_roots):
        for relative in relative_roots:
            managed_root = root / relative
            self.assertTrue(managed_root.exists(), f"受管根必须存在: {relative}")
            self.assertFalse(managed_root.is_symlink(), f"受管根不得为 symlink: {relative}")
            for descendant in managed_root.rglob("*"):
                self.assertFalse(
                    descendant.is_symlink(),
                    f"受管树后代不得为 symlink: {descendant.relative_to(root)}",
                )

    def _assert_tree_equal(self, left, right):
        left_files = {
            path.relative_to(left).as_posix(): path.read_bytes()
            for path in left.rglob("*") if path.is_file() and path.name != ".aidp-generated"
        }
        right_files = {
            path.relative_to(right).as_posix(): path.read_bytes()
            for path in right.rglob("*") if path.is_file() and path.name != ".aidp-generated"
        }
        self.assertEqual(left_files, right_files)

    def _assert_absent(self, path):
        self.assertFalse(os.path.lexists(path), f"路径必须完全不存在（含悬空 symlink）: {path}")

    def _assert_roots_absent(self, root, *relative_roots):
        for relative in relative_roots:
            self._assert_absent(root / relative)

    def _assert_target_runtime_paths(self, text, expected_home):
        self.assertIn(expected_home + "/", text)
        self.assertNotIn("{{AIDP_HOME}}", text)
        self.assertNotIn(".aidp/", text)

    @staticmethod
    def _manifest(root, rel):
        return json.loads((root / rel / ".aidp-runtime.json").read_text(encoding="utf-8"))

    @staticmethod
    def _normalized_runtime(root, rel, manifest):
        normalized = {}
        home = rel.as_posix()
        for name in manifest["files"]:
            path = root / rel / name
            data = path.read_bytes()
            try:
                normalized[name] = data.decode("utf-8").replace(home, "{{AIDP_HOME}}")
            except UnicodeDecodeError:
                normalized[name] = data
        return normalized

    def test_claude_only_uses_native_runtime_without_root_aidp(self):
        with H.TempRepo() as root:
            res = scaffold(root, "--version", "V0.1.0", "--agent", "claude")
            self._assert_absent(root / ".aidp")
            self.assertTrue((root / ".claude/scripts/agent_sync.py").is_file())
            self.assertTrue((root / ".claude/commands/sprint-dev.md").is_file())
            self.assertTrue((root / ".claude/skills/bugfix/SKILL.md").is_file())
            self.assertTrue((root / ".claude/plugins/chrome-devtools-mcp/.claude-plugin/plugin.json").is_file())
            self.assertTrue((root / ".claude/commands/sprint-dev.md").is_file())
            claude_command = (root / ".claude/commands/sprint-test.md").read_text(encoding="utf-8")
            self._assert_target_runtime_paths(claude_command, ".claude")
            self.assertTrue((root / ".claude/skills/aidp-code-engineer/SKILL.md").is_file())
            self.assertTrue((root / ".claude/skills/bugfix/SKILL.md").is_file())
            self.assertTrue((root / ".claude/plugins/chrome-devtools-mcp/.claude-plugin/plugin.json").is_file())
            self._assert_absent(root / ".agents")
            self._assert_roots_absent(root, ".codex/skills/aidp", ".dsh/commands")
            self._assert_fully_materialized(
                root, ".claude", ".claude/commands", ".claude/skills", ".claude/plugins",
            )
            self._assert_runtime_contract(root, Path(".claude"))
            manifest = self._manifest(root, Path(".claude"))
            self.assertEqual(manifest["schema"], "aidp.runtime/v1")
            self.assertEqual(manifest["source"], "claude")
            self.assertEqual(res["agents"], ["claude"])

    def test_installed_skill_renders_home_without_changing_bundle(self):
        source = (L.SKILL_DIR / "SKILL.md").read_text(encoding="utf-8")
        self.assertIn("{{AIDP_HOME}}", source)
        for agent, home, skill_dir in (
            ("claude", ".claude", ".claude/skills"),
            ("codex", ".agents", ".agents/skills"),
        ):
            with self.subTest(agent=agent), H.TempRepo() as root:
                scaffold(root, "--agent", agent)
                installed = (root / skill_dir / "aidp-code-engineer/SKILL.md").read_text(encoding="utf-8")
                self.assertNotIn("{{AIDP_HOME}}", installed)
                self.assertEqual(installed, source.replace("{{AIDP_HOME}}", home))
                bundled = (root / skill_dir / "aidp-code-engineer/assets/docs/init/README.md").read_text(
                    encoding="utf-8")
                self.assertIn("{{AIDP_HOME}}", bundled)

    def test_codex_and_dsh_share_native_runtime_and_nested_plugin_skills(self):
        with H.TempRepo() as root:
            env, _ = fake_dsh_env(root)
            scaffold(root, "--version", "V0.1.0", "--agent", "codex,dsh", env=env)
            self._assert_absent(root / ".aidp")
            self.assertTrue((root / ".agents/scripts/agent_sync.py").is_file())
            self.assertTrue((root / ".agents/commands/sprint-dev.md").is_file())
            self.assertTrue((root / ".agents/skills/bugfix/SKILL.md").is_file())
            self.assertTrue((root / ".agents/plugins/chrome-devtools-mcp/.claude-plugin/plugin.json").is_file())
            self.assertTrue((root / ".agents/skills/aidp-code-engineer/SKILL.md").is_file())
            self.assertTrue((root / ".agents/skills/bugfix/SKILL.md").is_file())
            self.assertTrue((root / ".codex/skills/aidp/sprint-dev/SKILL.md").is_file())
            codex_skill = (root / ".codex/skills/aidp/sprint-test/SKILL.md").read_text(encoding="utf-8")
            # Codex 入口是**指针**：权威正文留在运行根的 commands/ 下，本文件只做参数传递与串联。
            # 故这里核的是「指针指向的运行根对不对」——⛔ 不是「正文有没有被抄进来」。
            marker = "## 权威正文位置\n\n"
            self.assertIn(marker, codex_skill)
            self.assertNotIn("## 原始命令正文", codex_skill)   # 抄正文进入口 = 双份会各自演进
            self._assert_target_runtime_paths(codex_skill.split(marker, 1)[1], ".agents")
            self.assertTrue((root / ".dsh/commands/sprint-dev.md").is_file())
            dsh_command = (root / ".dsh/commands/sprint-test.md").read_text(encoding="utf-8")
            self._assert_target_runtime_paths(dsh_command, ".agents")
            self.assertTrue((root / ".agents/skills/chrome-devtools-mcp/skills/chrome-devtools/SKILL.md").is_file())
            self._assert_absent(root / ".codex/skills/chrome-devtools-mcp")
            self._assert_tree_equal(
                root / ".agents/skills/chrome-devtools-mcp/skills",
                root / ".agents/plugins/chrome-devtools-mcp/skills",
            )
            self.assertEqual(len(list(root.glob(".agents/.aidp-runtime.json"))), 1)
            self._assert_roots_absent(
                root, ".claude", ".claude/commands", ".claude/skills", ".claude/plugins",
            )
            self._assert_fully_materialized(
                root, ".agents", ".agents/skills", ".codex/skills/aidp", ".dsh/commands",
            )
            self._assert_runtime_contract(root, Path(".agents"))
            manifest = self._manifest(root, Path(".agents"))
            self.assertEqual(manifest["source"], "shared")

    def test_codex_only_uses_one_shared_runtime(self):
        with H.TempRepo() as root:
            scaffold(root, "--version", "V0.1.0", "--agent", "codex")
            self._assert_absent(root / ".aidp")
            self.assertTrue((root / ".agents/.aidp-runtime.json").is_file())
            self._assert_roots_absent(
                root, ".claude", ".claude/commands", ".claude/skills", ".claude/plugins",
                ".dsh/commands",
            )
            self.assertTrue((root / ".codex/skills/aidp/sprint-dev/SKILL.md").is_file())
            codex_skill = (root / ".codex/skills/aidp/sprint-test/SKILL.md").read_text(encoding="utf-8")
            # Codex 入口是**指针**：权威正文留在运行根的 commands/ 下，本文件只做参数传递与串联。
            # 故这里核的是「指针指向的运行根对不对」——⛔ 不是「正文有没有被抄进来」。
            marker = "## 权威正文位置\n\n"
            self.assertIn(marker, codex_skill)
            self.assertNotIn("## 原始命令正文", codex_skill)   # 抄正文进入口 = 双份会各自演进
            self._assert_target_runtime_paths(codex_skill.split(marker, 1)[1], ".agents")
            self._assert_absent(root / ".dsh/commands")
            self.assertTrue((root / ".agents/skills/chrome-devtools-mcp/skills/chrome-devtools/SKILL.md").is_file())
            self._assert_absent(root / ".codex/skills/chrome-devtools-mcp")
            self._assert_tree_equal(
                root / ".agents/skills/chrome-devtools-mcp/skills",
                root / ".agents/plugins/chrome-devtools-mcp/skills",
            )
            self._assert_fully_materialized(
                root, ".agents", ".agents/skills", ".codex/skills/aidp",
            )
            self._assert_runtime_contract(root, Path(".agents"))

    def test_dsh_only_uses_one_shared_runtime(self):
        with H.TempRepo() as root:
            env, _ = fake_dsh_env(root)
            scaffold(root, "--version", "V0.1.0", "--agent", "dsh", env=env)
            self._assert_absent(root / ".aidp")
            self.assertTrue((root / ".agents/.aidp-runtime.json").is_file())
            self._assert_roots_absent(
                root, ".claude", ".claude/commands", ".claude/skills", ".claude/plugins",
                ".codex/skills/aidp",
            )
            self.assertTrue((root / ".dsh/commands/sprint-dev.md").is_file())
            dsh_command = (root / ".dsh/commands/sprint-test.md").read_text(encoding="utf-8")
            self._assert_target_runtime_paths(dsh_command, ".agents")
            self._assert_absent(root / ".codex/skills/aidp")
            self._assert_absent(root / ".codex/skills/chrome-devtools-mcp")
            self.assertTrue((root / ".agents/skills/chrome-devtools-mcp/skills/chrome-devtools/SKILL.md").is_file())
            self._assert_tree_equal(
                root / ".agents/skills/chrome-devtools-mcp/skills",
                root / ".agents/plugins/chrome-devtools-mcp/skills",
            )
            self._assert_fully_materialized(
                root, ".agents", ".agents/skills", ".dsh/commands",
            )
            self._assert_runtime_contract(root, Path(".agents"))

    def test_dangling_legacy_root_symlink_is_cleaned_before_init(self):
        with H.TempRepo() as root:
            legacy = root / ".aidp"
            legacy.symlink_to(root / "missing-legacy-runtime", target_is_directory=True)
            scaffold(root, "--version", "V0.1.0", "--agent", "claude")
            self._assert_absent(legacy)
            self.assertTrue((root / ".claude/.aidp-runtime.json").is_file())

    def test_all_agents_render_equivalent_runtime_packages(self):
        with H.TempRepo() as root:
            env, _ = fake_dsh_env(root)
            scaffold(root, "--version", "V0.1.0", "--agent", "claude,codex,dsh", env=env)
            claude_rel = Path(".claude")
            shared_rel = Path(".agents")
            self._assert_runtime_contract(root, claude_rel)
            self._assert_runtime_contract(root, shared_rel)
            self._assert_fully_materialized(
                root,
                ".claude", ".claude/commands", ".claude/skills", ".claude/plugins",
                ".agents", ".agents/skills", ".codex/skills/aidp", ".dsh/commands",
            )
            self._assert_absent(root / ".codex/skills/chrome-devtools-mcp")
            self._assert_tree_equal(
                root / ".agents/skills/chrome-devtools-mcp/skills",
                root / ".agents/plugins/chrome-devtools-mcp/skills",
            )
            self.assertTrue((root / claude_rel / ".aidp-runtime.json").is_file())
            self.assertTrue((root / shared_rel / ".aidp-runtime.json").is_file())
            for family, skill_dir in ((".claude", ".claude/skills"),
                                      (".agents", ".agents/skills")):
                text = (root / skill_dir / "aidp-code-engineer/SKILL.md").read_text(encoding="utf-8")
                self.assertNotIn("{{AIDP_HOME}}", text)
                self.assertIn(family + "/reference/agent-tools.md", text)
            claude = self._manifest(root, claude_rel)
            shared = self._manifest(root, shared_rel)
            self.assertEqual(claude["version"], shared["version"])
            claude_command = (root / ".claude/commands/sprint-test.md").read_text(encoding="utf-8")
            shared_command = (root / ".dsh/commands/sprint-test.md").read_text(encoding="utf-8")
            self._assert_target_runtime_paths(claude_command, ".claude")
            self.assertNotIn(".agents/", claude_command)
            self._assert_target_runtime_paths(shared_command, ".agents")
            self.assertNotIn(".claude/", shared_command)
            rc, output = agent_sync_check(root)
            self.assertEqual(rc, 0, output)
            self.assertEqual(set(claude["files"]), set(shared["files"]))
            # ★ 双包一致性按**真源**判，不按"各自反解回 token 再比"：运行根降层后运行根
            #   字符串与 Agent 自有路径同名，契约正文里的字面量无法与渲染产物区分（结构性
            #   不可判定，见 runtime_layout._restore_home_token）。
            self.assertTrue(runtime_layout.packages_share_one_source(
                [(root / claude_rel, claude_rel.as_posix()),
                 (root / shared_rel, shared_rel.as_posix())],
                _runtime_source_for(root)), "双包与真源不一致")

    def test_link_mode_is_normalized_to_managed_copy(self):
        with H.TempRepo() as root:
            env, _ = fake_dsh_env(root)
            res = scaffold(
                root, "--version", "V0.1.0", "--agent", "claude,codex,dsh",
                "--adapter-mode", "link", env=env,
            )
            generated = (
                root / ".claude",
                root / ".claude/commands/sprint-dev.md",
                root / ".claude/skills/bugfix",
                root / ".claude/plugins/chrome-devtools-mcp",
                root / ".agents",
                root / ".agents/skills/aidp-code-engineer",
                root / ".agents/skills/bugfix",
                root / ".agents/skills/chrome-devtools-mcp",
                root / ".codex/skills/aidp/sprint-dev",
                root / ".dsh/commands/sprint-dev.md",
            )
            self.assertTrue(all(path.exists() and not path.is_symlink() for path in generated))
            self._assert_fully_materialized(
                root,
                ".claude", ".claude/commands", ".claude/skills", ".claude/plugins",
                ".agents", ".agents/skills", ".codex/skills/aidp", ".dsh/commands",
            )
            self._assert_absent(root / ".codex/skills/chrome-devtools-mcp")
            self._assert_tree_equal(
                root / ".agents/skills/chrome-devtools-mcp/skills",
                root / ".agents/plugins/chrome-devtools-mcp/skills",
            )
            self.assertTrue(any(
                action.get("action") == "normalized"
                and action.get("from") == "link"
                and action.get("to") == "managed-copy"
                for action in res["actions"]
            ), res["actions"])


class NonGitInitTest(unittest.TestCase):
    def test_plain_directory_initializes_without_git(self):
        import tempfile
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "plain"
            root.mkdir()
            res = scaffold(root, "--version", "V0.1.0", "--agent", "claude", "--user", "alice")
            self.assertEqual(res["vcs_mode"], "none")
            self.assertFalse(os.path.lexists(root / ".aidp"))
            self.assertTrue((root / ".claude/.aidp-runtime.json").is_file())
            self.assertFalse((root / ".git").exists())

    def test_missing_git_executable_does_not_block_init(self):
        import tempfile
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "plain"
            root.mkdir()
            bindir = Path(temp) / "empty-bin"
            bindir.mkdir()
            env = H.clean_env()
            env["PATH"] = str(bindir)
            res = scaffold(root, "--agent", "claude", "--user", "alice", env=env)
            self.assertEqual(res["vcs_mode"], "none")
            self.assertTrue((root / ".claude/.aidp-runtime.json").is_file())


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


class LegacyRuntimeMigrationTest(unittest.TestCase):
    @staticmethod
    def _legacy(root):
        command = root / ".aidp/commands/sprint-dev.md"
        command.parent.mkdir(parents=True)
        command.write_text("旧命令正文\n", encoding="utf-8")
        extra = root / ".aidp/reference/team-notes.md"
        extra.parent.mkdir(parents=True)
        extra.write_text("团队自定义内容\n", encoding="utf-8")
        scaffold_marker.write_version(root, BUNDLE_VERSION)
        return command, extra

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


class UpgradeTest(unittest.TestCase):
    def test_native_upgrade_keeps_project_content(self):
        with H.TempRepo() as root:
            scaffold(root, "--version", "V0.1.0", "--agent", "claude")
            custom = root / "docs/private/team.md"
            custom.parent.mkdir(parents=True)
            custom.write_text("团队规则\n", encoding="utf-8")
            scaffold_marker.write_version(root, "V0.0.1")
            result = scaffold(root, "--mode", "upgrade", "--agent", "claude")
            self.assertEqual(result["contract_decision"], "overwrite")
            self.assertEqual(custom.read_text(), "团队规则\n")
            self.assertFalse(os.path.lexists(root / ".aidp"))
            self.assertTrue((root / ".claude/.aidp-runtime.json").is_file())
            self.assertEqual(scaffold_marker.read_version(root), BUNDLE_VERSION)

    def test_newer_project_is_protected(self):
        with H.TempRepo() as root:
            scaffold(root, "--agent", "codex")
            scaffold_marker.write_version(root, "V99.0.0")
            skill = root / ".agents/skills/aidp-code-engineer/SKILL.md"
            skill.write_text("新版脚手架正文\n", encoding="utf-8")
            result = scaffold(root, "--mode", "upgrade", "--agent", "codex")
            self.assertEqual(result["contract_decision"], "protect")
            self.assertEqual(skill.read_text(), "新版脚手架正文\n")
            self.assertEqual(scaffold_marker.read_version(root), "V99.0.0")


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


class OptionalRuleRefreshTest(unittest.TestCase):
    def prepare_native(self, root, modified=False):
        source = root.parent / "optional-source"
        for directory in L.RUNTIME_DIRS:
            path = source / directory / "README.md"
            path.parent.mkdir(parents=True)
            path.write_text("# fixture\n")
        for template, _installed in L.OPTIONAL_RULES:
            path = source / template
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("old optional\n")
        runtime = root / ".claude"
        runtime_layout.render_runtime(source, runtime, ".claude", "V1.0.0", "claude")
        for _template, installed in L.OPTIONAL_RULES:
            (runtime / installed).write_text("user customization\n" if modified else "old optional\n")
        before = S.snapshot_optional_rules(root, [".claude"])
        for template, _installed in L.OPTIONAL_RULES:
            (source / template).write_text("new optional\n")
        report = S.Report()
        backup = S.Backup(root, report)
        runtime_layout.render_runtime(source, runtime, ".claude", "V1.0.1", "claude",
                                      backup_callback=lambda _: backup.save_tree(".claude"))
        runtime_layout.validate_runtime(runtime, expected_home=".claude")
        return runtime, before, report

    def test_native_refresh_keeps_manifest_consistent_through_final_validation(self):
        with H.TempRepo() as root:
            runtime, before, report = self.prepare_native(root)
            manifest_before = runtime_layout._read_manifest(runtime)
            S.refresh_optional_rules(root, [".claude"], before, report)
            for _template, installed in L.OPTIONAL_RULES:
                self.assertEqual((runtime / installed).read_text(), "new optional\n")
            manifest = runtime_layout.validate_runtime(runtime, expected_home=".claude")
            self.assertEqual(manifest["user_files"], manifest_before["user_files"])
            for relative, metadata in manifest_before["files"].items():
                if relative not in L.OPTIONAL_INSTALLED_CONTRACTS:
                    self.assertEqual(manifest["files"][relative], metadata)

    def test_native_refresh_is_idempotent(self):
        with H.TempRepo() as root:
            runtime, before, report = self.prepare_native(root)
            S.refresh_optional_rules(root, [".claude"], before, report)
            snapshot = S._complete_tree_state(runtime)
            second = S.Report()
            S.refresh_optional_rules(root, [".claude"], S.snapshot_optional_rules(root, [".claude"]), second)
            self.assertEqual(S._complete_tree_state(runtime), snapshot)
            self.assertEqual(second.actions, [])
            runtime_layout.validate_runtime(runtime, expected_home=".claude")

    def test_native_refresh_preserves_changes_made_after_snapshot(self):
        with H.TempRepo() as root:
            runtime, before, report = self.prepare_native(root)
            relative = L.OPTIONAL_RULES[0][1]
            (runtime / relative).write_text("edited after snapshot\n")
            old_meta = runtime_layout._read_manifest(runtime)["files"][relative]
            S.refresh_optional_rules(root, [".claude"], before, report)
            self.assertEqual((runtime / relative).read_text(), "edited after snapshot\n")
            self.assertEqual(runtime_layout._read_manifest(runtime)["files"][relative], old_meta)
            self.assertTrue(any(relative in warning for warning in report.warnings))
            with self.assertRaisesRegex(ValueError, relative):
                runtime_layout.validate_runtime(runtime, expected_home=".claude")

    def test_real_upgrade_refresh_and_manifest_failure_rollback(self):
        for fail in (False, True):
            with self.subTest(fail=fail), H.TempRepo() as root:
                runtime, before, report = self.prepare_native(root)
                S.refresh_optional_rules(root, [".claude"], before, report)
                original = S._complete_tree_state(runtime)
                source = root.parent / "optional-source"
                for template, _installed in L.OPTIONAL_RULES:
                    (source / template).write_text("third optional\n")
                options = ConfigRetirementTest().options()
                write = S.write_if_diff
                observed = []

                def checked_write(path, data):
                    if fail and path == runtime / runtime_layout.RUNTIME_MANIFEST:
                        observed.append((runtime / L.OPTIONAL_RULES[0][1]).read_text())
                        raise OSError("optional manifest write failed")
                    return write(path, data)

                with mock.patch.object(S, "_runtime_source", return_value=source), \
                        mock.patch.object(L, "bundle_version", return_value="V1.0.2"), \
                        mock.patch.object(S, "_install_native_skill"), \
                        mock.patch.object(S, "write_if_diff", side_effect=checked_write):
                    if fail:
                        with self.assertRaisesRegex(OSError, "optional manifest write failed"):
                            S.run(root, options)
                        self.assertEqual(observed, ["third optional\n"])
                        self.assertEqual(S._complete_tree_state(runtime), original)
                    else:
                        S.run(root, options)
                        for _template, installed in L.OPTIONAL_RULES:
                            self.assertEqual((runtime / installed).read_text(), "third optional\n")
                        once = S._complete_tree_state(runtime)
                        second = S.run(root, options)
                        self.assertEqual(S._complete_tree_state(runtime), once)
                        self.assertFalse(any(a["path"] in {".claude/" + rel for _, rel in L.OPTIONAL_RULES}
                                             for a in second["actions"]))
                runtime_layout.validate_runtime(runtime, expected_home=".claude")

    def test_native_refresh_preserves_user_changes_and_warns(self):
        with H.TempRepo() as root:
            runtime, before, report = self.prepare_native(root, modified=True)
            manifest_before = (runtime / runtime_layout.RUNTIME_MANIFEST).read_bytes()
            S.refresh_optional_rules(root, [".claude"], before, report)
            for _template, installed in L.OPTIONAL_RULES:
                self.assertEqual((runtime / installed).read_text(), "user customization\n")
            self.assertEqual((runtime / runtime_layout.RUNTIME_MANIFEST).read_bytes(), manifest_before)
            self.assertEqual(len(report.warnings), len(L.OPTIONAL_RULES))
            runtime_layout.validate_runtime(runtime, expected_home=".claude")

    def test_native_refresh_does_not_mask_unrelated_manifest_drift(self):
        with H.TempRepo() as root:
            runtime, before, report = self.prepare_native(root)
            (runtime / "rules/README.md").write_text("unexpected modification\n")
            S.refresh_optional_rules(root, [".claude"], before, report)
            with self.assertRaisesRegex(ValueError, "rules/README.md"):
                runtime_layout.validate_runtime(runtime, expected_home=".claude")

    def test_optional_rule_refresh(self):
        tpl_rel, inst_rel = L.OPTIONAL_RULES[0]
        with H.TempRepo() as root:
            LegacyRuntimeMigrationTest._legacy(root)
            old_tpl, installed = root / ".aidp" / tpl_rel, root / ".aidp" / inst_rel
            old_tpl.parent.mkdir(parents=True, exist_ok=True)
            installed.parent.mkdir(parents=True, exist_ok=True)
            old_tpl.write_text("旧版可选规则\n", encoding="utf-8")
            installed.write_text("项目改过的可选规则\n", encoding="utf-8")
            result = scaffold(root, "--mode", "upgrade", "--agent", "claude")
            backup = root / result["backup"] / ".aidp"
            self.assertEqual((backup / tpl_rel).read_text(), "旧版可选规则\n")
            self.assertEqual((backup / inst_rel).read_text(), "项目改过的可选规则\n")
            self.assertFalse(os.path.lexists(root / ".aidp"))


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


class NativeRuntimeVerifyTest(unittest.TestCase):
    def test_manifest_validation_on_minimal_native_runtime(self):
        with H.TempRepo() as root:
            home = root / ".claude"
            for dirname in runtime_layout.RUNTIME_DIRS:
                (home / dirname).mkdir(parents=True)
            target = home / "commands/example.md"
            target.write_text("valid\n", encoding="utf-8")
            manifest = runtime_layout.build_runtime_manifest(home, "V0.0.1", "claude", ".claude")
            (home / ".aidp-runtime.json").write_text(json.dumps(manifest), encoding="utf-8")
            scaffold_marker.write_version(root, "V0.0.1")
            result = V.VerifyResult()
            V.check_native_runtime(root, result)
            self.assertEqual(result.errors, [])
            self.assertTrue(any("完整" in note for note in result.info))
            target.chmod(target.stat().st_mode ^ 0o100)
            result = V.VerifyResult()
            V.check_native_runtime(root, result)
            self.assertTrue(any("指纹漂移" in error for error in result.errors))

    def test_native_runtime_variants_verify_cleanly(self):
        for agents in ("claude", "codex", "dsh", "claude,codex,dsh"):
            with self.subTest(agents=agents), H.TempRepo() as root:
                env = fake_dsh_env(root)[0] if "dsh" in agents else None
                scaffold(root, "--version", "V0.1.0", "--agent", agents, env=env)
                rc, errors, output = H.verify(root)
                self.assertEqual((rc, errors), (0, []), output)
                self.assertIn("Agent 原生运行包", output)

    def test_manifest_hash_and_mode_drift_are_errors(self):
        for change in ("content", "mode"):
            with self.subTest(change=change), H.TempRepo() as root:
                scaffold(root, "--version", "V0.1.0", "--agent", "claude")
                target = root / ".claude/commands/sprint-dev.md"
                if change == "content":
                    target.write_bytes(target.read_bytes() + b"\nchanged\n")
                else:
                    target.chmod(target.stat().st_mode ^ 0o100)
                rc, errors, output = H.verify(root)
                self.assertEqual(rc, 1, output)
                self.assertTrue(any("运行包" in error for error in errors), output)

    def test_manifest_source_and_version_are_errors(self):
        for field, value in (("source", "shared"), ("version", "V0.0.1")):
            with self.subTest(field=field), H.TempRepo() as root:
                scaffold(root, "--version", "V0.1.0", "--agent", "claude")
                path = root / ".claude/.aidp-runtime.json"
                manifest = json.loads(path.read_text(encoding="utf-8"))
                manifest[field] = value
                path.write_text(json.dumps(manifest), encoding="utf-8")
                rc, errors, output = H.verify(root)
                self.assertEqual(rc, 1, output)
                self.assertTrue(any("运行包" in error for error in errors), output)

    def test_dual_runtime_normalized_mismatch_is_error(self):
        with H.TempRepo() as root:
            scaffold(root, "--version", "V0.1.0", "--agent", "claude,codex")
            home = root / ".agents"
            target = home / "commands/sprint-dev.md"
            target.write_bytes(target.read_bytes() + b"\nshared-only\n")
            manifest = runtime_layout.build_runtime_manifest(home, BUNDLE_VERSION, "shared", ".agents")
            (home / ".aidp-runtime.json").write_text(json.dumps(manifest), encoding="utf-8")
            rc, errors, output = H.verify(root)
            self.assertEqual(rc, 1, output)
            self.assertTrue(any("双包" in error for error in errors), output)

    def test_runtime_unresolved_token_and_old_path_are_errors(self):
        for leak in ("{{AIDP_UNKNOWN}}", ".aidp/commands/sprint-dev.md"):
            with self.subTest(leak=leak), H.TempRepo() as root:
                scaffold(root, "--version", "V0.1.0", "--agent", "claude")
                home = root / ".claude"
                target = home / "commands/sprint-dev.md"
                target.write_bytes(target.read_bytes() + leak.encode())
                manifest = runtime_layout.build_runtime_manifest(home, BUNDLE_VERSION, "claude", ".claude")
                (home / ".aidp-runtime.json").write_text(json.dumps(manifest), encoding="utf-8")
                rc, errors, output = H.verify(root)
                self.assertEqual(rc, 1, output)
                self.assertTrue(any("运行包" in error for error in errors), output)

    def test_legacy_root_residue_is_error(self):
        with H.TempRepo() as root:
            scaffold(root, "--version", "V0.1.0", "--agent", "claude")
            (root / ".aidp").mkdir()
            rc, errors, output = H.verify(root)
            self.assertEqual(rc, 1, output)
            self.assertTrue(any(".aidp/" in error for error in errors), output)

    def test_forged_migration_failure_ledger_cannot_downgrade_legacy_residue(self):
        with H.TempRepo() as root:
            scaffold(root, "--version", "V0.1.0", "--agent", "claude")
            (root / ".aidp").mkdir()
            (root / ".aidp-migration-failure.json").write_text(
                json.dumps({"status": "failed", "version": BUNDLE_VERSION, "legacy_path": ".aidp"}),
                encoding="utf-8")
            result = V.VerifyResult()
            V.check_native_runtime(root, result)
            self.assertTrue(any(".aidp/" in error for error in result.errors), result.errors)

    def test_native_user_files_survive_upgrade_without_inventory_error(self):
        for agents, relative in (("claude", ".claude"), ("codex", ".agents")):
            with self.subTest(agents=agents), H.TempRepo() as root:
                scaffold(root, "--version", "V0.1.0", "--agent", agents)
                home = root / relative
                filled = home / "reference/子Agent必读.md"
                filled.write_text("# 项目约定\n保留本地填写内容\n", encoding="utf-8")
                private_reference = home / "reference/team-only.md"
                private_reference.write_text("# 项目参考\n", encoding="utf-8")
                private_skill = home / "skills/custom/local/SKILL.md"
                private_skill.parent.mkdir(parents=True)
                private_skill.write_text("---\nname: local\n---\n", encoding="utf-8")
                scaffold(root, "--mode", "upgrade", "--agent", agents, "--force")
                manifest = json.loads((home / ".aidp-runtime.json").read_text(encoding="utf-8"))
                self.assertEqual(
                    set(manifest["user_files"]),
                    {"reference/子Agent必读.md", "reference/team-only.md",
                     "skills/custom/local/SKILL.md"},
                )
                self.assertIn("保留本地填写内容", filled.read_text(encoding="utf-8"))
                result = V.VerifyResult()
                V.check_native_runtime(root, result)
                self.assertEqual(result.errors, [], result.errors)

    def test_user_files_cannot_hide_modified_template_reference(self):
        with H.TempRepo() as root:
            scaffold(root, "--version", "V0.1.0", "--agent", "claude")
            home = root / ".claude"
            target = home / "reference/skills.md"
            target.write_bytes(target.read_bytes() + b"\nchanged\n")
            manifest = runtime_layout.build_runtime_manifest(
                home, BUNDLE_VERSION, "claude", ".claude")
            manifest["user_files"] = ["reference/skills.md"]
            (home / ".aidp-runtime.json").write_text(json.dumps(manifest), encoding="utf-8")
            result = V.VerifyResult()
            V.check_native_runtime(root, result)
            self.assertTrue(any("文件与当前脚手架" in error for error in result.errors),
                            result.errors)

    def test_native_manifest_cannot_hide_deleted_file_at_current_version(self):
        with H.TempRepo() as root:
            scaffold(root, "--version", "V0.1.0", "--agent", "claude")
            home = root / ".claude"
            target = home / "commands/sprint-dev.md"
            target.unlink()
            manifest_path = home / ".aidp-runtime.json"
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            del manifest["files"]["commands/sprint-dev.md"]
            manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
            result = V.VerifyResult()
            V.check_native_runtime(root, result)
            self.assertTrue(any("文件清单" in error for error in result.errors), result.errors)

    def test_native_manifest_recomputed_after_tampering_is_still_error(self):
        with H.TempRepo() as root:
            scaffold(root, "--version", "V0.1.0", "--agent", "claude")
            home = root / ".claude"
            target = home / "commands/sprint-dev.md"
            target.write_bytes(target.read_bytes() + b"\nmodified\n")
            manifest = runtime_layout.build_runtime_manifest(home, BUNDLE_VERSION, "claude", ".claude")
            (home / ".aidp-runtime.json").write_text(json.dumps(manifest), encoding="utf-8")
            result = V.VerifyResult()
            V.check_native_runtime(root, result)
            self.assertTrue(any("文件与当前脚手架" in error for error in result.errors), result.errors)

    def test_older_native_runtime_warns_about_upgrade_without_inventory_error(self):
        with H.TempRepo() as root:
            scaffold(root, "--version", "V0.1.0", "--agent", "claude")
            home = root / ".claude"
            manifest_path = home / ".aidp-runtime.json"
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            manifest["version"] = "V0.0.1"
            manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
            scaffold_marker.write_version(root, "V0.0.1")
            result = V.VerifyResult()
            V.check_native_runtime(root, result)
            V.check_contract_drift(root, result)
            self.assertEqual(result.errors, [])
            self.assertTrue(any("低于当前脚手架" in warning for warning in result.warnings), result.warnings)

    def test_pending_upgrade_runtime_version_matches_pending(self):
        with H.TempRepo() as root:
            scaffold(root, "--version", "V0.1.0", "--agent", "claude")
            scaffold_marker.write_version(root, "V0.0.1")
            scaffold_marker.write_pending(root, BUNDLE_VERSION)
            result = V.VerifyResult()
            V.check_native_runtime(root, result)
            self.assertEqual(result.errors, [])

    def test_guard_runner_uses_native_runtime_script(self):
        with H.TempRepo() as root:
            scaffold(root, "--version", "V0.1.0", "--agent", "claude")
            data, error = V._run_guard(root, "check_ghost_flags")
            self.assertIsNone(error)
            self.assertIsInstance(data, dict)
            self.assertIn("undefined", data)

    def test_native_flow_size_guard_checks_runtime_flows(self):
        with H.TempRepo() as root:
            scaffold(root, "--version", "V0.1.0", "--agent", "claude")
            (root / ".claude/flows/oversized.md").write_text("x" * 20481, encoding="utf-8")
            result = V.VerifyResult()
            V.check_flow_slice_size(root, result)
            self.assertTrue(any("flows 分片超" in error for error in result.errors), result.errors)

    def test_native_scripts_readme_guard_checks_runtime_scripts(self):
        with H.TempRepo() as root:
            scaffold(root, "--version", "V0.1.0", "--agent", "codex")
            (root / ".agents/scripts/unlisted_probe.py").write_text("pass\n", encoding="utf-8")
            result = V.VerifyResult()
            V.check_scripts_readme_coverage(root, result)
            self.assertTrue(any("unlisted_probe.py" in warning for warning in result.warnings), result.warnings)

    def test_native_contract_drift_keeps_old_version_warning(self):
        with H.TempRepo() as root:
            scaffold(root, "--version", "V0.1.0", "--agent", "claude")
            scaffold_marker.write_version(root, "V0.0.1")
            result = V.VerifyResult()
            V.check_contract_drift(root, result)
            self.assertTrue(any("低于当前脚手架" in warning for warning in result.warnings), result.warnings)

    def test_plain_directory_vcs_mode_is_none(self):
        with tempfile.TemporaryDirectory() as temp:
            self.assertEqual(V._vcs_mode(Path(temp)), "none")

    def test_non_git_verify_marks_tracking_unsupported(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "plain"
            root.mkdir()
            scaffold(root, "--version", "V0.1.0", "--agent", "claude", "--user", "alice")
            rc, errors, output = H.verify(root, user="alice")
            self.assertEqual((rc, errors), (0, []), output)
            self.assertIn("vcs_mode=none", output)
            self.assertIn("unsupported:vcs-disabled", output)
            self.assertNotIn("运行时产物入库策略一致", output)


class NativeAdapterVerifyTest(unittest.TestCase):
    def test_copy_mode_detects_native_runtime_without_legacy_source(self):
        with H.TempRepo() as root:
            scaffold(root, "--version", "V0.1.0", "--agent", "claude")
            self.assertEqual(V._adapter_mode(root, None), "copy")

    def test_copy_mode_detects_codex_and_dsh_native_entries(self):
        with H.TempRepo() as root:
            source = root / ".aidp/commands/sprint-dev.md"
            source.parent.mkdir(parents=True)
            source.write_text("# sprint-dev\n", encoding="utf-8")
            codex = root / ".codex/skills/aidp/sprint-dev"
            codex.mkdir(parents=True)
            (codex / "SKILL.md").write_text("---\nname: sprint-dev\n---\n", encoding="utf-8")
            (codex / ".aidp-generated").write_text("native-command\n", encoding="utf-8")
            self.assertEqual(V._adapter_mode(root, None), "copy")

        with H.TempRepo() as root:
            source = root / ".aidp/commands/sprint-dev.md"
            source.parent.mkdir(parents=True)
            source.write_text("# sprint-dev\n", encoding="utf-8")
            dsh = root / ".dsh/commands"
            dsh.mkdir(parents=True)
            (dsh / "sprint-dev.md").write_text("# sprint-dev\n", encoding="utf-8")
            self.assertEqual(V._adapter_mode(root, None), "copy")

        with H.TempRepo() as root:
            source = root / ".aidp/plugins/chrome-devtools-mcp/skills/chrome-devtools"
            source.mkdir(parents=True)
            (source / "SKILL.md").write_text("---\nname: chrome-devtools\n---\n", encoding="utf-8")
            plugin = root / ".agents/skills/chrome-devtools-mcp/skills"
            plugin.mkdir(parents=True)
            (plugin / "chrome-devtools").mkdir()
            (plugin / "chrome-devtools/SKILL.md").write_text("---\nname: chrome-devtools\n---\n", encoding="utf-8")
            self.assertEqual(V._adapter_mode(root, None), "copy")

    def test_copy_mode_ignores_user_owned_symlink(self):
        with H.TempRepo() as root:
            source = root / ".aidp/commands/sprint-dev.md"
            source.parent.mkdir(parents=True)
            source.write_text("# sprint-dev\n", encoding="utf-8")
            generated = root / ".codex/skills/aidp/sprint-dev"
            generated.mkdir(parents=True)
            (generated / "SKILL.md").write_text("---\nname: sprint-dev\n---\n", encoding="utf-8")
            (generated / ".aidp-generated").write_text("native-command\n", encoding="utf-8")
            user_source = root / "user-skill"
            user_source.mkdir()
            (user_source / "SKILL.md").write_text("---\nname: user\n---\n", encoding="utf-8")
            user_link = root / ".codex/skills/user"
            user_link.parent.mkdir(parents=True, exist_ok=True)
            user_link.symlink_to(user_source)
            self.assertEqual(V._adapter_mode(root, None), "copy")

    def test_template_verify_has_no_router_source_check(self):
        self.assertFalse(hasattr(V, "check_router_source"))

    def test_navigation_check_excludes_maintenance_plan_subtree_only(self):
        with H.TempRepo() as root:
            for rel in (
                "docs/superpowers/specs/designs",
                "docs/superpowers/specs/decisions",
                "docs/superpowers/specs/reviews",
                "docs/init/guides",
                "docs/init/contracts",
                "docs/init/examples",
            ):
                (root / rel).mkdir(parents=True)
            result = V.VerifyResult()
            V.check_code_readme(root, result)
            self.assertFalse(
                any("docs/superpowers" in warning for warning in result.warnings),
                result.warnings,
            )
            self.assertTrue(
                any("docs/init" in warning for warning in result.warnings),
                result.warnings,
            )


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


class VerifyIsolationTest(unittest.TestCase):
    def test_foreign_version_user_dirs_not_created(self):
        with H.TempRepo() as root:
            scaffold(root, "--version", "V0.1.0", "--agent", "claude")
            p = H.run_script("verify.py", root, "V0.0.1", "alice", "--no-guards", check=False)
            self.assertFalse((root / "docs/implementation/V0.0.1").exists(), p.stdout)
            self.assertFalse((root / "memory/V0.0.1").exists(), p.stdout)
            (root / "docs/plans/V0.1.0").rmdir() if not any((root / "docs/plans/V0.1.0").iterdir()) else None
            H.run_script("verify.py", root, "V0.1.0", "tester", "--no-guards", check=False)
            self.assertTrue((root / "docs/plans/V0.1.0").is_dir(), "当前版本 × 本机开发者仍发现即修")


class MemoryFreshnessVerifyTest(unittest.TestCase):
    """同版本 fill 不刷新记忆正文；verify 只读地提示模板已变而项目记忆还停在旧合并基线。"""

    def verify_text(self, root):
        return H.run_script("verify.py", root, "V0.1.0", "tester", "--no-guards", "--read-only", check=False).stdout

    def test_stale_merge_baseline_warns_without_touching_files(self):
        with H.TempRepo() as root:
            scaffold(root, "--version", "V0.1.0", "--agent", "claude")
            self.assertNotIn("合并基线与当前脚手架模板指纹不一致", self.verify_text(root))
            ledger = root / ".aidp-user-fillable.json"
            data = json.loads(ledger.read_text(encoding="utf-8"))
            self.assertIn("template:main-memory", data)
            data["template:main-memory"] = "0" * 64  # 模拟：项目上次合并时的模板不同于现在的模板
            ledger.write_text(json.dumps(data), encoding="utf-8")
            memory_before = (root / "AGENTS.md").read_bytes()
            ledger_before = ledger.read_bytes()
            text = self.verify_text(root)
            self.assertIn("合并基线与当前脚手架模板指纹不一致", text)
            self.assertIn("upgrade --force", text)
            after = (root / "AGENTS.md").read_bytes()
            self.assertEqual(memory_before, after, "verify 只提示，不得改记忆文件")
            self.assertEqual(ledger_before, ledger.read_bytes())
            # 同版本 fill：upgrade 自己也要说清“记忆正文没刷新、要加 --force”，不能只靠 verify
            upgraded = scaffold(root, "--mode", "upgrade", "--agent", "claude")
            self.assertTrue(any("同版本 fill 不刷新记忆正文" in w for w in upgraded.get("warnings", [])), upgraded.get("warnings"))
            self.assertEqual(memory_before, (root / "AGENTS.md").read_bytes())


class VerifyHintsUseRealRuntimeHomeTest(unittest.TestCase):
    """下游安装后没有 .aidp/：修复提示必须写真实运行根，照写死的路径去找会找不到。"""

    def test_missing_script_hint_names_the_installed_runtime_home(self):
        with H.TempRepo() as root:
            scaffold(root, "--version", "V0.1.0", "--agent", "claude")
            home = ".claude"
            self.assertTrue((root / home / "scripts").is_dir())
            self.assertFalse((root / ".aidp").exists())
            name = V.REQUIRED_SCRIPTS[0]
            (root / home / "scripts" / name).unlink()
            out = H.run_script("verify.py", root, "V0.1.0", "tester", "--no-guards", "--read-only", check=False).stdout
            self.assertIn(f"缺失脚本: {home}/scripts/{name}", out)
            self.assertNotIn(f"缺失脚本: .aidp/scripts/{name}", out)

    def test_guard_fix_hints_use_the_runtime_home_helper(self):
        with H.TempRepo() as root:
            scaffold(root, "--version", "V0.1.0", "--agent", "claude")
            self.assertEqual(V._home_rel(root), ".claude")
        self.assertEqual(V._home_rel(H.REPO_ROOT if hasattr(H, "REPO_ROOT") else Path(__file__).resolve().parents[4]), ".aidp")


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


class UpgradeReportTest(unittest.TestCase):
    """升级报告必须如实说出：同版本门控新增未补齐、覆盖升级删掉的旧契约。"""

    def _options(self):
        return Namespace(mode="upgrade", agent="claude", user="alice", json=True,
                         version="V0.1.0", name_cn=None, force=False,
                         adapter_mode="copy", no_agent_sync=False,
                         keep_backups=5, keep_days=30)

    def test_same_version_upgrade_reports_unregistered_gated_additions(self):
        with H.TempRepo() as root:
            scaffold(root, "--agent", "claude", "--user", "alice")
            runtime = root / ".claude"
            rel = "flows/sprint-dev/verification-inputs.md"
            self.assertTrue((runtime / rel).is_file())
            (runtime / rel).unlink()
            manifest = json.loads((runtime / runtime_layout.RUNTIME_MANIFEST).read_text(encoding="utf-8"))
            del manifest["files"][rel]
            runtime_layout._write_manifest(runtime, manifest)
            res = S.run(root, self._options())
            self.assertEqual(res["contract_decision"], "fill")
            self.assertFalse((runtime / rel).exists(), "同版本不覆盖/不新增门控契约")
            self.assertEqual(res["unregistered_gated_additions"], [rel])
            text = "\n".join(res["warnings"] + res["notes"])
            self.assertIn(rel, text)
            self.assertIn("--force", text)

    def test_same_version_fill_warns_when_gated_contracts_differ_from_bundle(self):
        """D-02：同版本 fill 不覆盖门控契约，但 scripts/ 按字节覆盖 → 新旧混装必须有明确提示。"""
        with H.TempRepo() as root:
            scaffold(root, "--agent", "claude", "--user", "alice")
            runtime = root / ".claude"
            rel, script = "commands/sprint-test.md", "scripts/aidp_config.py"
            (runtime / rel).write_text((runtime / rel).read_text(encoding="utf-8") + "\n旧版残留\n", encoding="utf-8")
            (runtime / script).write_text((runtime / script).read_text(encoding="utf-8") + "\n# stale\n", encoding="utf-8")
            old = json.loads((runtime / runtime_layout.RUNTIME_MANIFEST).read_text(encoding="utf-8"))
            fresh = runtime_layout.build_runtime_manifest(runtime, old["version"], old["source"], ".claude")
            runtime_layout._write_manifest(runtime, fresh)
            res = S.run(root, self._options())
            self.assertEqual(res["contract_decision"], "fill")
            self.assertIn("旧版残留", (runtime / rel).read_text(encoding="utf-8"), "同版本不覆盖门控契约")
            self.assertNotIn("# stale", (runtime / script).read_text(encoding="utf-8"), "scripts 按字节覆盖")
            text = "\n".join(res["warnings"])
            self.assertIn(rel, text)
            self.assertIn("--force", text)

    def test_overwrite_upgrade_reports_removed_contracts_and_modified(self):
        with H.TempRepo() as root:
            scaffold(root, "--agent", "claude", "--user", "alice")
            runtime = root / ".claude"
            keep, mod = "skills/legacy-gone/a.md", "skills/legacy-gone/b.md"
            for rel in (keep, mod):
                (runtime / rel).parent.mkdir(parents=True, exist_ok=True)
                (runtime / rel).write_text("old\n", encoding="utf-8")
            old = json.loads((runtime / runtime_layout.RUNTIME_MANIFEST).read_text(encoding="utf-8"))
            fresh = runtime_layout.build_runtime_manifest(runtime, old["version"], old["source"], ".claude")
            runtime_layout._write_manifest(runtime, fresh)
            (runtime / mod).write_text("user edit\n", encoding="utf-8")
            scaffold_marker.write_version(root, "V0.0.1")
            res = S.run(root, self._options())
            self.assertEqual(res["contract_decision"], "overwrite")
            self.assertIn(keep, res["removed_contracts"])
            self.assertNotIn(mod, res["removed_contracts"])
            self.assertIn(mod, res["removed_modified"])
            self.assertTrue(res["backup"])
            self.assertEqual((root / res["backup"] / ".claude" / mod).read_text(encoding="utf-8"), "user edit\n")
            self.assertFalse((runtime / mod).exists())
            self.assertEqual(res["orphans"], [])

    def test_bundle_source_upgrade_does_not_flag_masked_skill_md_as_orphan(self):
        """真源为 bundle 时 SKILL.md 以 `SKILL.md.in` 遮名存放；升级对账必须先还原安装名，
        否则全部 SKILL.md 被误报为「新版已不提供」（孤儿 / 已删除契约）。"""
        with H.TempRepo() as root, mock.patch.object(S, "_runtime_source", return_value=L.BUNDLE_AIDP):
            init_opts = self._options()
            init_opts.mode = "init"
            S.run(root, init_opts)
            runtime = root / ".claude"
            skill_rel = "skills/bugfix/SKILL.md"
            self.assertTrue((runtime / skill_rel).is_file())
            scaffold_marker.write_version(root, "V0.0.1")
            res = S.run(root, self._options())
            self.assertEqual(res["contract_decision"], "overwrite")
            self.assertEqual(res["orphans"], [])
            self.assertEqual([r for r in res["removed_contracts"] if r.endswith("SKILL.md")], [])
            self.assertEqual([r for r in res["removed_modified"] if r.endswith("SKILL.md")], [])

    def test_bundle_source_upgrade_reports_locally_modified_skill_md_as_overwritten(self):
        """本地改过的 SKILL.md 在覆盖升级时必须进 `local_overwritten`（bundle 遮名同样要先还原）。"""
        with H.TempRepo() as root, mock.patch.object(S, "_runtime_source", return_value=L.BUNDLE_AIDP):
            init_opts = self._options()
            init_opts.mode = "init"
            S.run(root, init_opts)
            skill_rel = "skills/bugfix/SKILL.md"
            live = root / ".claude" / skill_rel
            live.write_text(live.read_text(encoding="utf-8") + "\n本地改动\n", encoding="utf-8")
            scaffold_marker.write_version(root, "V0.0.1")
            res = S.run(root, self._options())
            self.assertIn(skill_rel, res["local_overwritten"])


class TemplateOnlyHelpersTest(unittest.TestCase):
    def test_nav_purpose_deployment_is_not_sop_ledger(self):
        self.assertNotIn("SOP", S.NAV_PURPOSES["部署流程"])
        self.assertIn("仅确需时", S.NAV_PURPOSES["部署流程"])


if __name__ == "__main__":
    unittest.main()
