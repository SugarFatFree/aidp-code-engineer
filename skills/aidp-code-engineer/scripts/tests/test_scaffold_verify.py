#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""运行包校验、Agent 入口适配与验证提示。"""
from pathlib import Path
import json
import tempfile
import unittest

import _helpers as H
import scaffold as S
import scaffold_lib as L
import scaffold_marker
import runtime_layout
import verify as V
from _scaffold_modes_common import (
    BUNDLE_VERSION,
    scaffold,
    fake_dsh_env,
)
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


class TemplateOnlyHelpersTest(unittest.TestCase):
    def test_nav_purpose_deployment_is_not_sop_ledger(self):
        self.assertNotIn("SOP", S.NAV_PURPOSES["部署流程"])
        self.assertIn("仅确需时", S.NAV_PURPOSES["部署流程"])


if __name__ == "__main__":
    unittest.main()


if __name__ == "__main__":
    unittest.main()
