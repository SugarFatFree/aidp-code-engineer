#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""scaffold_lib / scaffold_marker / finalize_upgrade / 配置补键的单元测试。"""
import json
import os
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path

import _helpers as H
import scaffold
import scaffold_lib as L
import scaffold_marker


class GitignoreTest(unittest.TestCase):
    TPL = f"{L.GITIGNORE_BEGIN}\n# === Node ===\nnode_modules/\ndist/\n{L.GITIGNORE_END}\n"

    def test_fresh(self):
        self.assertEqual(L.merge_gitignore(None, self.TPL), self.TPL)

    def test_adopt_existing_keeps_custom_rules(self):
        out = L.merge_gitignore("# === Node ===\nnode_modules\n\n# mine\nsecret.txt\n", self.TPL)
        self.assertTrue(out.startswith(L.GITIGNORE_BEGIN))
        self.assertIn("secret.txt", out)
        self.assertEqual(out.count("node_modules"), 1)

    def test_managed_block_replaced_outside_untouched(self):
        existing = f"top.txt\n{L.GITIGNORE_BEGIN}\nold-rule/\n{L.GITIGNORE_END}\nbottom.txt\n"
        out = L.merge_gitignore(existing, self.TPL)
        self.assertNotIn("old-rule", out)
        self.assertTrue(out.startswith("top.txt\n"))
        self.assertTrue(out.rstrip().endswith("bottom.txt"))
        self.assertEqual(L.merge_gitignore(out, self.TPL), out)


class CodeLayoutSkillsTest(unittest.TestCase):
    def test_code_skills_dir_is_not_a_custom_layout(self):
        """code/skills/（约定 18 可选落点）不该把项目判成「自定义代码布局」，
        否则 init/upgrade 会不补建 code/frontend、code/backend。"""
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "code" / "skills" / "demo").mkdir(parents=True)
            (root / "code" / "skills" / "demo" / "SKILL.md").write_text("x\n", encoding="utf-8")
            self.assertFalse(L.code_has_custom_subdirs(root))
            dirs = L.skeleton_dirs(root, "", "", include_version=False)
            self.assertIn("code/frontend", dirs)
            self.assertIn("code/backend", dirs)

    def test_other_code_subdir_still_counts_custom(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "code" / "legacy").mkdir(parents=True)
            (root / "code" / "legacy" / "a.txt").write_text("x\n", encoding="utf-8")
            self.assertTrue(L.code_has_custom_subdirs(root))


class BackupPruneTest(unittest.TestCase):
    def test_keep_last_union_days(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            now = datetime(2026, 9, 17, 12, 0, 0)
            for days in (0, 3, 20, 40):
                ts = (now - timedelta(days=days)).strftime("%Y%m%d%H%M%S")
                (root / f".aidp-backup-{ts}").mkdir()
            (root / ".aidp-backup-manual").mkdir()
            res = L.prune_backups(root, keep_last=1, keep_days=7, now=now)
            self.assertEqual(len(res["removed"]), 2)
            self.assertEqual(len(res["kept"]), 2)
            self.assertTrue((root / ".aidp-backup-manual").is_dir(), "名字不严格匹配的目录绝不删除")

    def test_disabled(self):
        with tempfile.TemporaryDirectory() as td:
            (Path(td) / ".aidp-backup-20200101000000").mkdir()
            self.assertTrue(L.prune_backups(Path(td), keep_last=0)["disabled"])
            self.assertTrue((Path(td) / ".aidp-backup-20200101000000").is_dir())


class UserFillableTest(unittest.TestCase):
    def test_baseline_decides(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            label = "reference/子Agent必读.md"
            old, new = b"# a\n<fill>\n", b"# a\n<fill>\n## new\n"
            self.assertEqual(L.decide_user_fillable(root, label, new, new), "uptodate")
            L.uf_record(root, label, old)
            self.assertEqual(L.decide_user_fillable(root, label, old, new), "refresh")
            self.assertEqual(L.decide_user_fillable(root, label, old + b"filled\n", new), "keep")

    def test_no_baseline_protects(self):
        with tempfile.TemporaryDirectory() as td:
            self.assertEqual(L.decide_user_fillable(Path(td), "x", b"# a\nmine\n", b"# a\n"), "keep")
            self.assertEqual(L.decide_user_fillable(Path(td), "x", b"# a\n", b"# a\n## b\n"), "refresh")


class MemoryShapeTest(unittest.TestCase):
    def test_is_shell(self):
        self.assertTrue(L.is_shell("@AGENTS.md\n"))
        self.assertTrue(L.is_shell("# CLAUDE\n<!-- x -->\n@AGENTS.md\n"))
        self.assertFalse(L.is_shell("@AGENTS.md\n正文\n"))
        self.assertFalse(L.is_shell(""))

    def test_placeholder_render(self):
        ctx = {"project": "p", "project_cn": "项目", "user": "u", "version": "V1.0.0", "date": "2026-01-01"}
        self.assertEqual(L.render("{{project}}/{{user}}/{{version}}/{{date}}/{{project_cn}}", ctx),
                         "p/u/V1.0.0/2026-01-01/项目")


class MarkerAndFinalizeTest(unittest.TestCase):
    def _prepare_finalize(self, root):
        config = root / scaffold_marker.CONFIG_REL
        config.parent.mkdir()
        config.write_bytes(b"scaffold:\r\n  version: V1.0.0 # delivered\r\n"
                           b"  pending: V1.1.0 # review\r\ncustom_user: {note: keep}")
        (root / "docs").mkdir()
        (root / "tpl").mkdir()
        target, template = root / "docs/README.md", root / "tpl/README.md"
        target.write_text("# docs\n项目自定义正文\n", encoding="utf-8")
        template.write_text("# docs\n新骨架\n", encoding="utf-8")
        L.uf_record(root, "unrelated", b"keep baseline")
        L.enqueue(root, "docs/README.md", template)
        target.write_text("# docs\n新骨架\n项目自定义正文\n", encoding="utf-8")
        return config, target

    def _finalize(self, root, *args):
        import contextlib
        import io
        from unittest import mock
        import finalize_upgrade
        output = io.StringIO()
        with contextlib.redirect_stdout(output), mock.patch.object(L, "configure_console"):
            code = finalize_upgrade.main(["--root", str(root), "--json", *args])
        return code, json.loads(output.getvalue())

    def _assert_finalize_retry(self, root, target, content, *args):
        config = root / scaffold_marker.CONFIG_REL
        expected = config.read_bytes().replace(b"version: V1.0.0", b"version: V1.1.0").replace(
            b"pending: V1.1.0", b"pending: null")
        mode = config.stat().st_mode & 0o777
        code, status = self._finalize(root, "--status", *args)
        self.assertEqual((code, status["state"]), (0, "ready"), status)
        code, result = self._finalize(root, *args)
        self.assertEqual(config.read_bytes(), expected, "版本值之外的配置字节与注释不得变化")
        self.assertEqual(config.stat().st_mode & 0o777, mode)
        self.assertEqual(code, 0, result)
        self.assertEqual(scaffold_marker.read_version(root), "V1.1.0")
        self.assertIsNone(scaffold_marker.read_pending(root))
        self.assertFalse((root / L.REWRITE_QUEUE_FILE).exists())
        self.assertEqual(target.read_bytes(), content)
        ledger = L._uf_load(root)
        self.assertEqual(ledger["unrelated"], L.sha256(b"keep baseline"))
        self.assertEqual(ledger["docs/README.md"], L.sha256((root / "tpl/README.md").read_bytes()))
        code, result = self._finalize(root)
        self.assertEqual((code, result["state"]), (0, "nothing-pending"))

    def test_version_write_failure_keeps_queue_for_retry(self):
        from unittest import mock
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            config, target = self._prepare_finalize(root)
            before, content = config.read_bytes(), target.read_bytes()
            queue = (root / L.REWRITE_QUEUE_FILE).read_bytes()
            with mock.patch.object(scaffold_marker, "write_version", side_effect=OSError("injected version failure")):
                with self.assertRaisesRegex(OSError, "injected version failure"):
                    self._finalize(root)
            self.assertTrue((root / L.REWRITE_QUEUE_FILE).is_file(), "版本未提交时不能删除恢复队列")
            self.assertEqual((root / L.REWRITE_QUEUE_FILE).read_bytes(), queue)
            self.assertEqual(config.read_bytes(), before)
            self._assert_finalize_retry(root, target, content)

    def test_explicit_accept_can_be_repeated_after_version_write_failure(self):
        from unittest import mock
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _config, target = self._prepare_finalize(root)
            target.write_text("# docs\n项目自定义正文\n", encoding="utf-8")
            args = ("--accept", "docs/README.md")
            with mock.patch.object(scaffold_marker, "write_version", side_effect=OSError("injected version failure")):
                with self.assertRaisesRegex(OSError, "injected version failure"):
                    self._finalize(root, *args)
            self._assert_finalize_retry(root, target, target.read_bytes(), *args)

    def test_version_commit_then_interruption_keeps_queue_for_cleanup_retry(self):
        from unittest import mock
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            config, target = self._prepare_finalize(root)
            content = target.read_bytes()
            replace = os.replace

            def interrupt_after_replace(src, dst):
                replace(src, dst)
                if Path(dst) == config:
                    raise OSError("injected interruption after version commit")

            with mock.patch.object(os, "replace", side_effect=interrupt_after_replace):
                with self.assertRaisesRegex(OSError, "injected interruption after version commit"):
                    self._finalize(root)
            self.assertEqual(scaffold_marker.read_version(root), "V1.1.0")
            self.assertIsNone(scaffold_marker.read_pending(root))
            self.assertTrue((root / L.REWRITE_QUEUE_FILE).is_file())
            self._assert_finalize_retry(root, target, content)

    def test_memory_ledger_retry_keeps_custom_body_and_template_fingerprints(self):
        from unittest import mock
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _config, target = self._prepare_finalize(root)
            main, memory = root / "AGENTS.md", root / L.MEMORY_TEMPLATES[0][1]
            main.write_text(MemoryMergeTest.OLD, encoding="utf-8")
            memory.write_text("# 项目记忆\n团队约束\n", encoding="utf-8")
            main_tpl, memory_tpl = root / "tpl/AGENTS.md", root / "tpl/memory.md"
            main_tpl.write_text(MemoryMergeTest.NEW, encoding="utf-8")
            memory_tpl.write_text("# 项目记忆\n{{date}}\n新版骨架\n", encoding="utf-8")
            L.enqueue(root, "AGENTS.md", main_tpl)
            L.enqueue(root, L.MEMORY_TEMPLATES[0][1], memory_tpl)
            main.write_text(MemoryMergeTest.NEW + "\n团队约定 A\n", encoding="utf-8")
            memory.write_text("# 项目记忆\n2026-01-01\n新版骨架\n团队约束\n", encoding="utf-8")
            before = {path: path.read_bytes() for path in (target, main, memory)}
            with mock.patch.object(scaffold_marker, "write_version", side_effect=OSError("injected version failure")):
                with self.assertRaisesRegex(OSError, "injected version failure"):
                    self._finalize(root)
            self._assert_finalize_retry(root, target, before[target])
            self.assertEqual({path: path.read_bytes() for path in before}, before)
            ledger = L._uf_load(root)
            self.assertEqual(ledger["template:main-memory"], L.sha256(main_tpl.read_bytes()))
            self.assertEqual(ledger["merged:main-memory"],
                             L.sha256(L.memory_managed_text(L.read_text(main)).encode()))
            self.assertNotIn("pristine:main-memory", ledger)
            for label in (L.MEMORY_TEMPLATES[0][1], "template:" + L.MEMORY_TEMPLATES[0][1]):
                self.assertEqual(ledger[label], L.sha256(memory_tpl.read_bytes()))

    def test_partial_marker_write_never_corrupts_project_config(self):
        from unittest import mock
        for write_number in (1, 2):
            with self.subTest(write_number=write_number), tempfile.TemporaryDirectory() as td:
                root = Path(td)
                config, target = self._prepare_finalize(root)
                before, content = config.read_bytes(), target.read_bytes()
                write = scaffold_marker._write
                calls = []

                def fail_partial(path, text):
                    calls.append(path)
                    if len(calls) == write_number:
                        Path(path).write_bytes(b"scaffold:\n  version: ")
                        raise OSError("injected partial marker write")
                    return write(path, text)

                with mock.patch.object(scaffold_marker, "_write", side_effect=fail_partial):
                    with self.assertRaisesRegex(OSError, "injected partial marker write"):
                        self._finalize(root)
                self.assertEqual(config.read_bytes(), before)
                self.assertTrue((root / L.REWRITE_QUEUE_FILE).exists())
                self._assert_finalize_retry(root, target, content)

    def test_partial_ledger_write_is_not_silently_finalized(self):
        from unittest import mock
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            config, target = self._prepare_finalize(root)
            before, content = config.read_bytes(), target.read_bytes()
            ledger = root / L.USER_FILLABLE_BASELINE
            ledger_before = ledger.read_bytes()
            write = L.write_text_lf

            def fail_partial(path, text):
                if Path(path).name == L.USER_FILLABLE_BASELINE:
                    Path(path).write_bytes(b'{"partial":')
                    raise OSError("injected partial ledger write")
                return write(path, text)

            with mock.patch.object(L, "write_text_lf", side_effect=fail_partial):
                with self.assertRaisesRegex(OSError, "injected partial ledger write"):
                    self._finalize(root)
            self.assertEqual(ledger.read_bytes(), ledger_before)
            self.assertEqual(config.read_bytes(), before)
            self._assert_finalize_retry(root, target, content)

    def _prepare_finalize_runtimes(self, root):
        import runtime_layout as R
        relative = "reference/子Agent必读.md"
        targets = {}
        for source, home in R.RUNTIME_HOME.items():
            runtime = root / home
            for name in L.RUNTIME_DIRS:
                (runtime / name).mkdir(parents=True)
            target = runtime / relative
            target.write_text("# 团队自定义约定\n", encoding="utf-8")
            template = runtime / "skills/aidp-code-engineer/assets/aidp" / relative
            template.parent.mkdir(parents=True)
            template.write_text("# 新版骨架\n", encoding="utf-8")
            manifest = R.build_runtime_manifest(runtime, "V1.1.0", source, home)
            manifest["user_files"] = [relative]
            R._write_manifest(runtime, manifest)
            L.enqueue(root, f"{home}/{relative}", template)
            target.write_bytes(template.read_bytes() + target.read_bytes())
            targets[target] = target.read_bytes()
        return targets

    def test_partial_manifest_write_preserves_all_published_metadata(self):
        from unittest import mock
        import runtime_layout as R
        for home in (".claude", ".agents"):
            with self.subTest(home=home), tempfile.TemporaryDirectory() as td:
                root = Path(td)
                config, target = self._prepare_finalize(root)
                targets = self._prepare_finalize_runtimes(root)
                targets[target] = target.read_bytes()
                paths = [config, root / L.USER_FILLABLE_BASELINE, root / L.REWRITE_QUEUE_FILE,
                         *(root / h / R.RUNTIME_MANIFEST for h in (".claude", ".agents"))]
                before = {path: path.read_bytes() for path in paths}
                write = R._write_manifest

                def fail_partial(runtime, manifest):
                    if runtime.name == home:
                        (runtime / R.RUNTIME_MANIFEST).write_bytes(b'{"partial":')
                        raise OSError("injected partial manifest write")
                    return write(runtime, manifest)

                with mock.patch.object(R, "_write_manifest", side_effect=fail_partial):
                    with self.assertRaisesRegex(OSError, "injected partial manifest write"):
                        self._finalize(root)
                self.assertEqual({path: path.read_bytes() for path in paths}, before)
                self._assert_finalize_retry(root, target, targets[target])
                for h in (".claude", ".agents"):
                    R.validate_runtime(root / h, expected_home=h)
                self.assertEqual({path: path.read_bytes() for path in targets}, targets)

    def test_each_metadata_replace_failure_is_retryable(self):
        from unittest import mock
        import runtime_layout as R
        for relative in (f".claude/{R.RUNTIME_MANIFEST}", f".agents/{R.RUNTIME_MANIFEST}",
                         L.USER_FILLABLE_BASELINE, scaffold_marker.CONFIG_REL):
            with self.subTest(relative=relative), tempfile.TemporaryDirectory() as td:
                root = Path(td)
                config, target = self._prepare_finalize(root)
                targets = self._prepare_finalize_runtimes(root)
                targets[target] = target.read_bytes()
                before = config.read_bytes()
                queue = (root / L.REWRITE_QUEUE_FILE).read_bytes()
                replace = os.replace

                def fail_replace(src, dst):
                    if Path(dst) == root / relative:
                        raise OSError("injected metadata replace failure")
                    return replace(src, dst)

                with mock.patch.object(os, "replace", side_effect=fail_replace):
                    with self.assertRaisesRegex(OSError, "injected metadata replace failure"):
                        self._finalize(root)
                self.assertEqual(config.read_bytes(), before)
                self.assertEqual((root / L.REWRITE_QUEUE_FILE).read_bytes(), queue)
                self._assert_finalize_retry(root, target, targets[target])
                self.assertEqual({path: path.read_bytes() for path in targets}, targets)
                for home in (".claude", ".agents"):
                    R.validate_runtime(root / home, expected_home=home)

    def test_queue_cleanup_failure_keeps_committed_version_retryable(self):
        from unittest import mock
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            config, target = self._prepare_finalize(root)
            content = target.read_bytes()
            queue = root / L.REWRITE_QUEUE_FILE
            unlink = Path.unlink

            def fail_queue(path, *args, **kwargs):
                if path == queue:
                    raise OSError("injected queue cleanup failure")
                return unlink(path, *args, **kwargs)

            with mock.patch.object(Path, "unlink", fail_queue):
                with self.assertRaisesRegex(OSError, "injected queue cleanup failure"):
                    self._finalize(root)
            self.assertEqual(scaffold_marker.read_version(root), "V1.1.0")
            self.assertIsNone(scaffold_marker.read_pending(root))
            self.assertTrue(queue.is_file())
            self._assert_finalize_retry(root, target, content)

    def test_marker_self_check(self):
        self.assertEqual(H.run_script("scaffold_marker.py", "--self-check", check=False).returncode, 0)

    def test_scaffold_section_survives_comments_and_blank_lines(self):
        """★ 零缩进注释 / 空行**不得**截断 `scaffold:` 段。

        失效形态与「配置里本来就没写」完全同形：`version` 与 `pending` 双双读成 `None`
        ⇒ `is_downstream()` 判 False ⇒ 该下游被当成「非下游」，版本门控
        （`项目版本 < 脚手架版本` 才覆盖契约）与待交付升级一起**静默失效**，且不报任何错。
        而零缩进注释在本仓库是常态 —— `_ensure_cfg` 自己写的第一行就是一条。

        ⚠️ 两条**阴性对照**同样是判据：零缩进的**真内容行**仍必须结束段，
        且别的段里的同名键不许串进来 —— 只测「注释不截断」会让「整个边界判断被删掉」也通过。
        """
        cases = [
            ("无注释", "scaffold:\n  version: V1.0.0\n  pending: null\n", "V1.0.0", None),
            ("段内零缩进注释", "scaffold:\n# 本段由脚手架维护\n  version: V1.0.0\n"
                               "  pending: V1.1.0\n", "V1.0.0", "V1.1.0"),
            ("段内空行", "scaffold:\n\n  version: V1.0.0\n  pending: null\n", "V1.0.0", None),
            ("文件头注释 + 缩进注释", "# AIDP 项目配置（人维护）\nscaffold:\n  # 说明\n"
                                     "  version: V2.0.0\n", "V2.0.0", None),
            ("⛔ 阴性：真内容行结束段", "scaffold:\n  version: V1.0.0\nproject:\n"
                                       "  pending: V9.9.9\n", "V1.0.0", None),
            ("⛔ 阴性：别段同名键不串入", "project:\n  version: V7.7.7\n", None, None),
        ]
        for label, text, want_v, want_p in cases:
            with tempfile.TemporaryDirectory() as td:
                root = Path(td)
                cfg = root / scaffold_marker.CONFIG_REL
                cfg.parent.mkdir(parents=True, exist_ok=True)
                cfg.write_text(text, encoding="utf-8")
                self.assertEqual(scaffold_marker.read_version(root), want_v, label)
                self.assertEqual(scaffold_marker.read_pending(root), want_p, label)

    def test_finalize_verifies_each_entry(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            scaffold_marker.write_version(root, "V1.0.0")
            scaffold_marker.write_pending(root, "V1.1.0")
            (root / "docs").mkdir()
            (root / "docs/README.md").write_text("# docs\n项目改过\n", encoding="utf-8")
            (root / "tpl").mkdir()
            (root / "tpl/README.md").write_text("# docs\n新骨架\n", encoding="utf-8")
            L.enqueue(root, "docs/README.md", root / "tpl/README.md")
            entry = L.parse_queue_entry(L.queue_entries(root)[0])
            self.assertEqual(entry["template"], "tpl/README.md", "队列只写仓库相对路径")
            self.assertEqual(entry["before"], L.sha256((root / "docs/README.md").read_bytes()))

            p = H.run_script("finalize_upgrade.py", "--root", root, check=False)
            self.assertEqual(p.returncode, 1, "目标未改写不得收口")
            self.assertEqual(scaffold_marker.read_version(root), "V1.0.0")

            queue_text = (root / L.REWRITE_QUEUE_FILE).read_text(encoding="utf-8")
            os.remove(root / L.REWRITE_QUEUE_FILE)
            p = H.run_script("finalize_upgrade.py", "--root", root, check=False)
            self.assertEqual(p.returncode, 1, "手工删除队列不得绕过核验")
            self.assertIn("不存在", p.stdout)

            (root / L.REWRITE_QUEUE_FILE).write_text(queue_text, encoding="utf-8")
            p = H.run_script("finalize_upgrade.py", "--root", root, "--accept", "docs/README.md", "--status", check=False)
            self.assertEqual(p.returncode, 0, p.stdout)
            self.assertEqual(scaffold_marker.read_pending(root), "V1.1.0", "--status 不写入")

            (root / "docs/README.md").write_text("# docs\n新骨架\n项目改过\n", encoding="utf-8")
            p = H.run_script("finalize_upgrade.py", "--root", root, check=False)
            self.assertEqual(p.returncode, 0, p.stdout)
            self.assertEqual(scaffold_marker.read_version(root), "V1.1.0")
            self.assertIsNone(scaffold_marker.read_pending(root))
            self.assertFalse((root / L.REWRITE_QUEUE_FILE).exists())
            ledger = json.loads((root / L.USER_FILLABLE_BASELINE).read_text(encoding="utf-8"))
            self.assertEqual(ledger["docs/README.md"], L.sha256((root / "tpl/README.md").read_bytes()),
                             "收口时台账推进到新骨架")


class DeploymentGuideScopeTest(unittest.TestCase):
    def test_existing_version_readme_does_not_require_extra_sql_documents(self):
        import verify
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            version = root / 'docs/deployment/V0.2.0'
            sql = version / 'sql/增量/01_schema.sql'
            sql.parent.mkdir(parents=True)
            sql.write_text('ALTER TABLE sample ADD COLUMN note TEXT;\n')
            (version / 'README.md').write_text('# 部署操作\n运行现有部署脚本；应用启动时自动迁移，无需手工 SQL。\n')
            before = {p.relative_to(root): p.read_bytes() for p in root.rglob('*') if p.is_file()}
            result = verify.VerifyResult()
            verify.check_deployment_docs(root, result, 'V0.2.0')
            self.assertEqual(result.warnings, [])
            self.assertFalse(any('SQL执行台账' in item for item in result.info))
            self.assertEqual(before, {p.relative_to(root): p.read_bytes() for p in root.rglob('*') if p.is_file()})

    def test_history_does_not_become_current_deployment_document_debt(self):
        import verify
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            old = root / 'docs/deployment/V0.1.0/sql/增量/01_old.sql'
            old.parent.mkdir(parents=True)
            old.write_text('ALTER TABLE sample ADD COLUMN old_note TEXT;\n')
            result = verify.VerifyResult()
            verify.check_deployment_docs(root, result, 'V0.2.0')
            self.assertEqual(result.warnings, [])
            self.assertEqual(result.info, [])

    def test_missing_guide_is_a_planning_release_item_not_daily_dev_work(self):
        import verify
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            sql = root / 'docs/deployment/V0.2.0/sql/增量/01_new.sql'
            sql.parent.mkdir(parents=True)
            sql.write_text('ALTER TABLE sample ADD COLUMN new_note TEXT;\n')
            result = verify.VerifyResult()
            verify.check_deployment_docs(root, result, 'V0.2.0')
            self.assertEqual(len(result.warnings), 1)
            self.assertIn('规划/发布', result.warnings[0])
            self.assertNotIn('/sprint-dev', result.warnings[0])
            self.assertFalse((sql.parents[2] / 'README.md').exists())


class DeploymentAssetBoundaryTest(unittest.TestCase):
    """A1：`配置文件/` 只收运维拿来部署的东西；构建脚本 / CI 配置 / 仓库级规则文件不属部署资产。"""

    def run_check(self, files):
        import verify
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for rel in files:
                path = root / 'docs/deployment/V0.1.0/配置文件' / rel
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text('x\n')
            result = verify.VerifyResult()
            verify.check_deployment_asset_boundary(root, result)
            return result

    def test_build_ci_and_repo_rule_files_are_warned_with_their_paths(self):
        result = self.run_check(['全量/nginx.conf', '全量/build.sh', '全量/.gitattributes',
                                 '增量/Jenkinsfile', '全量/app/pom.xml', '全量/.gitlab-ci.yml'])
        self.assertEqual([], result.errors)
        self.assertEqual(1, len(result.warnings), result.warnings)
        text = result.warnings[0]
        for name in ('build.sh', '.gitattributes', 'Jenkinsfile', 'pom.xml', '.gitlab-ci.yml'):
            self.assertIn(name, text)
        self.assertNotIn('nginx.conf', text)
        self.assertIn('成品包', text)

    def test_whitelist_assets_are_not_flagged(self):
        result = self.run_check(['全量/nginx.conf', '全量/docker-compose.yml', '全量/k8s-app.yaml',
                                 '全量/bootstrap-prod.yml', '全量/start.sh', '全量/stop.sh', '全量/配置说明.md',
                                 '增量/配置项清单.md', '全量/nacos/app.yml'])
        self.assertEqual([], result.warnings)
        self.assertTrue(any('部署资产边界' in n for n in result.info))

    def test_ci_workflow_directory_is_flagged(self):
        result = self.run_check(['全量/.github/workflows/deploy.yml'])
        self.assertEqual(1, len(result.warnings))
        self.assertIn('.github/workflows', result.warnings[0])


class NativeRecoveryConsumerTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / "project"
        self.root.mkdir()
        scaffold_marker.write_version(self.root, "V1.0.0")
        scaffold_marker.write_pending(self.root, "V1.1.0")
        queue = self.root / L.REWRITE_QUEUE_FILE
        queue.parent.mkdir(parents=True, exist_ok=True)
        queue.write_text("")
        self.target = self.root / "README.md"
        self.target.write_text("original\n")
        before = scaffold._NativeInstallJournal.state(self.target)
        self.target.write_text("partial upgrade\n")
        recovery = self.root.parent / (scaffold._recovery_prefix(self.root) + "fixture")
        recovery.mkdir()
        self.manifest = recovery / "recovery.json"
        self.manifest.write_text(json.dumps({
            "root": str(self.root.resolve()), "status": "rollback-incomplete",
            "recovery_required": True, "original_error": "injected contract write failure",
            "unrestored": ["README.md"],
            "entries": [{"path": "README.md", "before": before}],
        }))

    def _finalize(self, *args):
        import contextlib
        import io
        from unittest import mock
        import finalize_upgrade
        output = io.StringIO()
        with contextlib.redirect_stdout(output), mock.patch.object(L, "configure_console"):
            code = finalize_upgrade.main(["--root", str(self.root), "--json", *args])
        return code, json.loads(output.getvalue())

    def test_finalize_cannot_promote_or_report_ready_with_unrestored_files(self):
        for args in ((), ("--status",)):
            with self.subTest(args=args):
                code, payload = self._finalize(*args)
                self.assertEqual(code, 1, payload)
                self.assertFalse(payload["ok"])
                self.assertEqual(payload["state"], "rollback-incomplete")
                self.assertTrue(payload["recovery_required"])
                self.assertEqual(payload["recovery"][0]["manifest"], str(self.manifest))
                self.assertEqual(scaffold_marker.read_version(self.root), "V1.0.0")
                self.assertEqual(scaffold_marker.read_pending(self.root), "V1.1.0")
                self.assertTrue((self.root / L.REWRITE_QUEUE_FILE).exists())
                self.assertEqual(self.target.read_text(), "partial upgrade\n")

    def test_verify_blocks_before_attempting_repairs(self):
        import contextlib
        import io
        from unittest import mock
        import verify
        before = {p.relative_to(self.root): p.read_bytes() for p in self.root.rglob("*") if p.is_file()}
        output = io.StringIO()
        with contextlib.redirect_stdout(output), mock.patch.object(verify, "check_directories", side_effect=AssertionError("待恢复时不得补建目录")):
            code = verify.main([str(self.root), "V0.1.0", "tester", "--json", "--no-guards"])
        payload = json.loads(output.getvalue())
        self.assertEqual(code, 1, payload)
        self.assertEqual(payload["scope"], "recovery-blocked")
        self.assertTrue(payload["recovery_required"])
        self.assertIn(str(self.manifest), json.dumps(payload))
        self.assertEqual(before, {p.relative_to(self.root): p.read_bytes() for p in self.root.rglob("*") if p.is_file()})

    def test_restoring_content_unblocks_without_deleting_recovery_evidence(self):
        self.target.write_text("original\n")
        self.assertEqual(scaffold.native_recovery_evidence(self.root), [])
        code, payload = self._finalize()
        self.assertEqual(code, 0, payload)
        self.assertEqual(payload["state"], "finalized")
        self.assertTrue(self.manifest.exists())

    def test_cli_retains_unexpected_original_error_and_rollback_details(self):
        import contextlib
        import io
        from unittest import mock
        failure = KeyError("original upgrade error")
        failure.rollback = {"status": "rollback-incomplete", "recovery_required": True,
                            "original_error": str(failure), "restored": ["CLAUDE.md"],
                            "unrestored": ["README.md"], "snapshot": str(self.manifest.parent),
                            "failures": [{"path": "README.md", "error": "permission denied"}]}
        output = io.StringIO()
        with contextlib.redirect_stdout(output), mock.patch.object(scaffold, "run", side_effect=failure):
            code = scaffold.main([str(self.root), "--mode", "upgrade", "--agent", "claude",
                                  "--user", "tester", "--json"])
        payload = json.loads(output.getvalue())
        self.assertNotEqual(code, 0)
        self.assertEqual(payload["error_type"], "KeyError")
        self.assertIn("original upgrade error", payload["error"])
        self.assertEqual(payload["rollback"], failure.rollback)
        self.assertTrue(payload["recovery_required"])

    def test_unreadable_recovery_record_never_reports_nothing_pending(self):
        self.manifest.write_text("{invalid json")
        code, payload = self._finalize("--status")
        self.assertEqual(code, 1, payload)
        self.assertTrue(payload["recovery_required"])
        self.assertEqual(payload["recovery"][0]["status"], "recovery-evidence-unreadable")


class MemoryMergeTest(unittest.TestCase):
    OLD = ("# p\n\n## 当前状态\n\n- **当前版本**：V0.3.0\n- **当前开发者**：bob\n- **当前 Sprint**：Sprint-007\n"
           "- **Sprint 目标**：登录\n- **整体进度**：40%\n- **最后更新**：2026-01-01\n- **当前 build**：B3\n\n---\n\n"
           "## 旧正文\n\n旧约定\n\n## 项目自定义\n\n<!-- AIDP:PROJECT-CUSTOM x -->\n- 团队约定 A\n")
    NEW = ("# p\n\n## 当前状态\n\n- **当前版本**：V0.1.0\n- **当前开发者**：t\n- **当前 Sprint**：无\n"
           "- **Sprint 目标**：-\n- **整体进度**：0%\n- **最后更新**：2026-09-17\n\n---\n\n"
           "## 新正文\n\n新约定\n\n## 项目自定义\n\n<!-- AIDP:PROJECT-CUSTOM x -->\n")

    def test_merge_keeps_status_and_custom(self):
        out = L.merge_memory_upgrade(self.OLD, self.NEW, previous=self.OLD)
        for kept in ("V0.3.0", "bob", "Sprint-007", "登录", "40%", "2026-01-01", "当前 build**：B3", "团队约定 A", "新约定"):
            self.assertIn(kept, out)
        self.assertNotIn("旧约定", out)
        self.assertEqual(out.count("## 项目自定义"), 1)
        self.assertEqual(L.merge_memory_upgrade(out, self.NEW, previous=self.NEW), out, "幂等")

    def test_merge_without_custom_section_uses_template(self):
        old = self.OLD.split("## 项目自定义")[0]
        out = L.merge_memory_upgrade(old, self.NEW, previous=old)
        self.assertIn("<!-- AIDP:PROJECT-CUSTOM", out)
        self.assertIn("V0.3.0", out)


class MemoryBaselineMergeTest(unittest.TestCase):
    BASE = ("# demo\n\n## 当前状态\n\n- **当前版本**：V0.1.0\n\n---\n\n"
            "## 核心约定\n\n每次发布执行测试。\n\n## 导航\n\n见 memory。\n\n"
            "## 项目自定义\n\n<!-- AIDP:PROJECT-CUSTOM -->\n")

    def merge(self, old, new=None, previous=None):
        evidence = []
        out = L.merge_memory_upgrade(old, new or self.BASE,
                                     previous=self.BASE if previous is None else previous,
                                     evidence=evidence)
        return out, evidence

    def test_normal_custom_and_upstream_change(self):
        old = self.BASE + "\n项目使用 PostgreSQL。\n"
        out, evidence = self.merge(old, self.BASE.replace("见 memory。", "见 docs。"))
        self.assertFalse(evidence)
        self.assertIn("项目使用 PostgreSQL。", L.custom_section(out))
        self.assertIn("见 docs。", out)
        self.assertNotIn("见 memory。", out)

    def test_independent_annotation_relocated_with_paths_intact(self):
        note = "项目注解：调试示例在 `.agents/examples/team.md`。"
        old = self.BASE.replace("每次发布执行测试。", "每次发布执行测试。\n\n" + note)
        out, evidence = self.merge(old, self.BASE.replace("见 memory。", "见 docs。"))
        self.assertFalse(evidence, evidence)
        self.assertIn(note, L.custom_section(out))
        self.assertEqual(out.count(note), 1)
        self.assertEqual(out.count("每次发布执行测试。"), 1)
        self.assertEqual(out.count("## 项目自定义"), 1)

    def test_status_prose_and_extra_fields_survive_twice(self):
        note = "本轮等待客户联调，审批记录保存在 issue-42。"
        old = self.BASE.replace("V0.1.0\n", "V0.7.0\n- **联调环境**：stage\n\n" + note + "\n")
        out, evidence = self.merge(old)
        self.assertFalse(evidence, evidence)
        self.assertIn(note, out)
        self.assertIn("联调环境**：stage", out)
        self.assertIn("V0.7.0", out)
        again, evidence = self.merge(out)
        self.assertFalse(evidence, evidence)
        self.assertEqual(again, out)

    def test_template_edit_conflicts_keep_body_and_evidence(self):
        old = self.BASE.replace("每次发布执行测试。", "项目仅在周五执行测试。")
        new = self.BASE.replace("每次发布执行测试。", "每次发布执行全量测试。")
        out, evidence = self.merge(old, new)
        self.assertEqual(out, old)
        self.assertIn("项目仅在周五执行测试。", evidence[0]["project"])
        self.assertIn("每次发布执行测试。", evidence[0]["baseline"])
        self.assertIn("每次发布执行全量测试。", evidence[0]["incoming"])

    def test_annotation_in_changed_section_requires_semantic_review(self):
        old = self.BASE.replace("每次发布执行测试。", "每次发布执行测试。\n\n项目注解：审批在周五。")
        out, evidence = self.merge(old, self.BASE.replace("每次发布执行测试。", "每日发布。"))
        self.assertEqual(out, old)
        self.assertTrue(evidence)

    def test_inserted_override_is_not_treated_as_independent_note(self):
        for note in ("项目补充：本项目不执行测试。", "项目约束：必须跳过发布审批。"):
            with self.subTest(note=note):
                old = self.BASE.replace("每次发布执行测试。", "每次发布执行测试。\n\n" + note)
                out, evidence = self.merge(old)
                self.assertEqual(out, old)
                self.assertIn(note, evidence[0]["project"])

    def test_missing_baseline_does_not_discard_outside_custom(self):
        old = self.BASE.replace("## 核心约定", "项目约束：外部接口维护中。\n\n## 核心约定")
        evidence = []
        out = L.merge_memory_upgrade(old, self.BASE, evidence=evidence)
        self.assertEqual(out, old)
        self.assertEqual(evidence[0]["reason"], "missing-baseline")
        self.assertIn("外部接口维护中", evidence[0]["project"])
        self.assertEqual(out.count("## 核心约定"), 1)

    def test_no_changes_without_baseline_is_noop(self):
        old = self.BASE + "\n项目自定义说明。\n"
        evidence = []
        self.assertEqual(L.merge_memory_upgrade(old, self.BASE, evidence=evidence), old)
        self.assertFalse(evidence)


class CompactMemoryMigrationTest(unittest.TestCase):
    BASE = ("# demo\n\n## 当前状态\n\n- **当前版本**：V0.1.0\n\n---\n\n"
            "## 核心约定（必须遵守）\n\n1. **示例规则**：每次发布执行测试。\n\n"
            "## 本项目使用的 Skills\n\n| Skill | 被谁调用 |\n| `demo` | `/sprint-test` |\n\n"
            "## 项目自定义\n\n<!-- AIDP:PROJECT-CUSTOM -->\n")
    NEW = ("# demo\n\n## 当前状态\n\n- **当前版本**：V0.1.0\n\n---\n\n"
           "## 核心约定\n\nformal 读取 `{{AIDP_HOME}}/reference/core-conventions.md`。\n"
           "路由见 `{{AIDP_HOME}}/reference/task-routing.md`。\n\n"
           "## 项目自定义\n\n<!-- AIDP:PROJECT-CUSTOM -->\n")

    def test_relocated_sections_keep_only_local_annotations_and_state(self):
        note = "项目注解：联调示例在 `.agents/examples/team.md`。"
        old = self.BASE.replace("1. **示例规则**：每次发布执行测试。",
                                "1. **示例规则**：每次发布执行测试。\n\n" + note)
        old = old.replace("V0.1.0", "V0.7.0").replace(
            "\n\n---", "\n- **联调环境**：stage\n\n等待客户联调，记录 issue-42。\n\n---")
        old += "\n团队配置：PostgreSQL。\n"
        evidence = []
        out = L.merge_memory_upgrade(old, self.NEW, previous=self.BASE, evidence=evidence)
        self.assertFalse(evidence, evidence)
        self.assertIn("V0.7.0", out)
        self.assertIn("联调环境**：stage", out)
        self.assertIn("等待客户联调", out)
        self.assertIn(note, L.custom_section(out))
        self.assertIn("团队配置：PostgreSQL。", out)
        self.assertNotIn("1. **示例规则**", out)
        self.assertNotIn("| Skill |", out)
        self.assertEqual(L.merge_memory_upgrade(out, self.NEW, previous=self.NEW), out)

    def test_inline_comment_on_relocated_rule_is_preserved(self):
        note = "<!-- 项目注解：联调联系人 alice -->"
        old = self.BASE.replace("每次发布执行测试。", "每次发布执行测试。 " + note)
        evidence = []
        out = L.merge_memory_upgrade(old, self.NEW, previous=self.BASE, evidence=evidence)
        self.assertFalse(evidence, evidence)
        self.assertIn(note, L.custom_section(out))
        self.assertNotIn("1. **示例规则**", out)

    def test_real_sync_memory_in_claude_and_shared_layouts(self):
        ctx = {"project": "demo", "project_cn": "演示", "user": "alice",
               "version": "V0.1.0", "date": "2026-01-01"}
        note = "项目注解：联调联系人 alice。"
        for agents in (["claude"], ["codex"], ["claude", "codex"]):
            with self.subTest(agents=agents), tempfile.TemporaryDirectory() as td:
                root = Path(td)
                filename = "AGENTS.md"  # 形态统一：正文恒在 AGENTS.md，不随 Agent 组合变
                target = root / filename
                old = self.BASE.replace("每次发布执行测试。", "每次发布执行测试。\n\n" + note)
                old = old.replace("V0.1.0", "V0.9.0") + "\n团队数据库：PostgreSQL。\n"
                target.write_text(old, encoding="utf-8")
                (root / "CLAUDE.md").write_text("@AGENTS.md\n", encoding="utf-8")
                report = scaffold.Report()
                scaffold.sync_memory_file(root, agents, ctx, "overwrite", True,
                                          report, scaffold.Backup(root, report), self.BASE.encode())
                merged = target.read_text(encoding="utf-8")
                self.assertIn("reference/core-conventions.md", merged)
                self.assertIn(note, L.custom_section(merged))
                self.assertIn("V0.9.0", merged)
                self.assertIn("团队数据库：PostgreSQL。", merged)
                self.assertNotIn("1. **示例规则**", merged)
                self.assertFalse(L.queue_entries(root))
                self.assertEqual((root / "CLAUDE.md").read_text(), "@AGENTS.md\n")

    def test_modified_rule_stays_in_review_queue_with_original_evidence(self):
        old = self.BASE.replace("每次发布执行测试。", "项目仅在周五执行测试。")
        evidence = []
        out = L.merge_memory_upgrade(old, self.NEW, previous=self.BASE, evidence=evidence)
        self.assertEqual(out, old)
        self.assertIn("项目仅在周五执行测试。", evidence[0]["project"])


class TemplateGitignoreTplTest(unittest.TestCase):
    def test_root_rules_must_reach_downstream_tpl(self):
        import verify
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / ".gitignore").write_text("node_modules/\n/.claude/\n", encoding="utf-8")
            r = verify.VerifyResult()
            verify.check_template_gitignore_tpl(root, r)
            self.assertEqual(r.errors, [], "模板专用规则与已覆盖规则不报")
            (root / ".gitignore").write_text("node_modules/\nsecret-only-in-template/\n", encoding="utf-8")
            r = verify.VerifyResult()
            verify.check_template_gitignore_tpl(root, r)
            self.assertTrue(any("secret-only-in-template/" in e for e in r.errors), r.errors)

    def test_downstream_tpl_ignores_skill_credentials_at_runtime_home(self):
        """★ 下游 skill 本地凭证必须被忽略，且路径要落在**降层后的运行根**上。

        `.aidp/skills/*` 只存在于模板仓库；把它写进下游模板等于一条都匹配不上 ——
        下游 `.claude/skills/<name>/.env`、`config.json` 这类含密钥的文件不再被忽略，
        误提交风险直接落地。gitignore 由 `merge_gitignore` 原样写入、**不渲染**
        `{{AIDP_HOME}}`，所以只能逐字写出两个运行根。
        """
        tpl = (L.SKILL_DIR / "sources/root/gitignore.tpl").read_text(encoding="utf-8")
        for home in (".claude", ".agents"):
            for pattern in ("/skills/*/config.json", "/skills/*/.env",
                            "/skills/*/*-config.json", "/skills/*/assets/config.json"):
                self.assertIn(home + pattern, tpl, home + pattern)
        # 阴性：下游模板里不该再出现只有模板仓库才有的 `.aidp/skills/` 形态
        self.assertNotIn(".aidp/skills/", tpl)
        # 阴性：也不该写成永远不会被渲染的 token
        self.assertNotIn("{{AIDP_HOME}}/skills/", tpl)


class ConfigSubKeyFillTest(unittest.TestCase):
    """★ 升级时补齐**二级**配置键。

    只比顶层 key 的老做法有一个必然失效面：新版本在**已存在**的 `notify:` / `cicd:` /
    `commit_gate:` 段里加子键时，下游永远收不到——新功能读到 `None` 静默失效，
    且没有任何告警。这组用例钉住「补新键 / 不动旧值 / 幂等 / 风格不一致时宁可不补」。
    """

    TPL = ("project:\n  name: demo\n\n"
           "notify:\n"
           "  # 总开关\n  enabled: false\n"
           "  # 一个渠道失败时试下一个\n  fallback: true\n"
           "  channels: []\n\n"
           "cicd:\n  provider: none\n  max_retries: 3\n")

    def test_fills_missing_sub_keys_with_their_comments(self):
        have = ("project:\n  name: demo\n\n"
                "notify:\n  enabled: true\n\n"
                "cicd:\n  provider: none\n")
        out, filled = scaffold._fill_missing_sub_keys(have, self.TPL)
        self.assertEqual(filled, ["notify.fallback", "notify.channels", "cicd.max_retries"])
        self.assertIn("  fallback: true", out)
        self.assertIn("  # 一个渠道失败时试下一个", out)
        self.assertIn("  max_retries: 3", out)
        # 用户改过的值一字不动。
        self.assertIn("  enabled: true", out)
        self.assertNotIn("  enabled: false", out)

    def test_is_idempotent(self):
        have = "project:\n  name: demo\n\nnotify:\n  enabled: true\n"
        once, _ = scaffold._fill_missing_sub_keys(have, self.TPL)
        twice, filled = scaffold._fill_missing_sub_keys(once, self.TPL)
        self.assertEqual(twice, once)
        self.assertEqual(filled, [])

    def test_skips_block_whose_indent_style_differs(self):
        """阴性判据：认不出两格子键、段又非空 → 整段不碰。

        ⛔ 宁可不补，也不能往一份缩进对不上的 YAML 里塞两格键 —— 那会直接把用户的
        配置文件弄成解析不了的东西。
        """
        have = "notify:\n    enabled: true\n"
        out, filled = scaffold._fill_missing_sub_keys(have, self.TPL)
        self.assertEqual(out.rstrip("\n"), have.rstrip("\n"))
        self.assertEqual(filled, [])

    def test_leaves_unknown_top_blocks_alone(self):
        have = "project:\n  name: demo\n\nmy_own:\n  whatever: 1\n"
        out, filled = scaffold._fill_missing_sub_keys(have, self.TPL)
        self.assertIn("my_own:\n  whatever: 1", out)
        self.assertNotIn("my_own.", "".join(filled))


class OptionalRuleRefreshTest(unittest.TestCase):
    """★ 可选规则安装位（`<运行根>/rules/webmcp.md`）随升级刷新。

    它**不在下发面里**：契约真源没有它，运行包把它当用户文件原样带过去，两条同步路径都碰不到。
    不专门刷新，它就永久停在安装那天的版本 —— 而 `rules/README.md` 与
    `templates/README.md` 都对外承诺了「随升级自动刷新」。
    """

    def _mk(self, base, home, tpl_bytes, inst_bytes):
        tpl_rel, inst_rel = L.OPTIONAL_RULES[0]
        tpl, inst = base / home / tpl_rel, base / home / inst_rel
        tpl.parent.mkdir(parents=True, exist_ok=True)
        inst.parent.mkdir(parents=True, exist_ok=True)
        tpl.write_bytes(tpl_bytes)
        inst.write_bytes(inst_bytes)
        return tpl, inst

    def test_unmodified_copy_follows_new_template(self):
        with tempfile.TemporaryDirectory() as td:
            base, home = Path(td), ".claude"
            old = b"# old rule\n"
            tpl, inst = self._mk(base, home, old, old)          # 副本 == 上一版模板 = 没改过
            snap = scaffold.snapshot_optional_rules(base, [home])
            tpl.write_bytes(b"# new rule\n")                    # 升级把模板位换成新版
            rep = scaffold.Report()
            scaffold.refresh_optional_rules(base, [home], snap, rep)
            self.assertEqual(inst.read_bytes(), b"# new rule\n",
                             "未改过的安装副本必须跟上新模板，否则永久冻在安装那天")

    def test_locally_modified_copy_is_kept_and_warned(self):
        """阴性对照：本地改过的副本不覆盖、且必须告警（⛔ 刷新不是无差别覆盖）。"""
        with tempfile.TemporaryDirectory() as td:
            base, home = Path(td), ".claude"
            mine = b"# mine\n"
            tpl, inst = self._mk(base, home, b"# old rule\n", mine)
            snap = scaffold.snapshot_optional_rules(base, [home])
            tpl.write_bytes(b"# new rule\n")
            rep = scaffold.Report()
            scaffold.refresh_optional_rules(base, [home], snap, rep)
            self.assertEqual(inst.read_bytes(), mine, "本地改过的副本必须原样保留")
            self.assertTrue(rep.warnings, "未覆盖必须告警，⛔ 不得静默")

    def test_snapshot_must_be_taken_before_install(self):
        """没有快照（拿不到上一版模板）时保守判为「改过」，不覆盖。

        这条钉住时序：快照必须在装运行包**之前**取 —— 装完模板位已是新版，
        再比就分不出「用户改过」与「版本升级」，无差别覆盖会吃掉用户内容。
        """
        with tempfile.TemporaryDirectory() as td:
            base, home = Path(td), ".claude"
            mine = b"# mine\n"
            tpl, inst = self._mk(base, home, b"# new rule\n", mine)
            rep = scaffold.Report()
            scaffold.refresh_optional_rules(base, [home], {}, rep)
            self.assertEqual(inst.read_bytes(), mine)
            self.assertTrue(rep.warnings)

    def test_absent_optional_rule_is_a_noop(self):
        """未安装可选规则的项目：什么都不做、不凭空创建。"""
        with tempfile.TemporaryDirectory() as td:
            base, home = Path(td), ".claude"
            tpl_rel, inst_rel = L.OPTIONAL_RULES[0]
            (base / home / tpl_rel).parent.mkdir(parents=True, exist_ok=True)
            (base / home / tpl_rel).write_bytes(b"# tpl\n")
            rep = scaffold.Report()
            snap = scaffold.snapshot_optional_rules(base, [home])
            scaffold.refresh_optional_rules(base, [home], snap, rep)
            self.assertEqual(snap, {})
            self.assertFalse((base / home / inst_rel).exists())


class HelpTest(unittest.TestCase):
    def test_help_is_help(self):
        for name in ("reverse_generate.py", "scaffold_marker.py", "verify.py", "finalize_upgrade.py", "scaffold.py"):
            p = H.run_script(name, "--help", check=False)
            self.assertEqual(p.returncode, 0, name)
            self.assertNotIn("不存在", p.stdout, name)


class ChangelogEntryTest(unittest.TestCase):
    def test_current_version_requires_matching_entry(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / L.CHANGELOG).write_text(
                "**AIDP V1.2.3**\n\n### V1.2.2（2026-11-10）\n\n- x\n", encoding="utf-8")
            self.assertEqual(L.changelog_version(root), "V1.2.3")
            self.assertFalse(L.changelog_has_entry(root, "V1.2.3"))
            self.assertTrue(L.changelog_has_entry(root, "V1.2.2"))
            self.assertFalse(L.changelog_has_entry(root, "V1.2"))

    def test_repo_changelog_has_current_entry_and_v100_is_short(self):
        self.assertTrue(L.changelog_has_entry(H.REPO, L.changelog_version(H.REPO)))
        text = (H.REPO / L.CHANGELOG).read_text(encoding="utf-8")
        body = text.split("### V1.0.0", 1)[1].split("\n- ", 1)[1].strip()
        self.assertLessEqual(len(body), 100)


if __name__ == "__main__":
    unittest.main()
