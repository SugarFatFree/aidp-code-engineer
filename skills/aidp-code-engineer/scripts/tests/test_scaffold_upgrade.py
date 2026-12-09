#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""upgrade：覆盖与用户填充型保护、配置退役、分支策略、可选规则刷新。"""
from argparse import Namespace
from pathlib import Path
import json
from unittest import mock
import os
import re
import subprocess
import tempfile
import unittest

import _helpers as H
import scaffold as S
import scaffold_lib as L
import scaffold_marker
import runtime_layout
from _scaffold_modes_common import (
    legacy_tree,
    BUNDLE_VERSION,
    scaffold,
    fake_dsh_env,
    assert_no_runtime,
    initialized_repo,
)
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
                # P2：init 基线用共享基树（省一次从零渲染）。codex/dsh/组合依赖假 dsh 环境，
                # 由 env_factory 在基树 init 时提供；基树只缓存 root 内容（不含 parent 的 .test-bin），
                # 用例内仍用新 root 重建 env 供后续 upgrade。
                def _env_factory(r, _a=agents):
                    return fake_dsh_env(r, preinstalled=True)[0]
                if agents == "claude":
                    ctx = initialized_repo("claude", "alice")
                else:
                    ctx = initialized_repo(agents, "alice", env_factory=_env_factory)
                with self.subTest(agents=agents, scenario=scenario), ctx as root:
                    env, _log = fake_dsh_env(root, preinstalled=True)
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
            legacy_tree(root)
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

    def test_retired_optional_rule_installed_copy_removed_when_unmodified(self):
        """上游把某可选规则移出 OPTIONAL_RULES 后，下游「随升级自动装上的副本」
        必须被清理——否则它永久停在无来源旧版、且没有任何告警通道（M1）。

        判据与 refresh 同构：安装副本 == 退役前模板（没被用户改过）才删。"""
        from unittest import mock
        with H.TempRepo() as root:
            source = root.parent / "optional-source"
            for directory in L.RUNTIME_DIRS:
                path = source / directory / "README.md"
                path.parent.mkdir(parents=True)
                path.write_text("# fixture\n")
            tpl_rel, inst_rel = L.OPTIONAL_RULES[0]
            # 退役前：模板位与安装副本都存在、内容一致（随升级自动装上的原样副本）。
            (source / tpl_rel).parent.mkdir(parents=True, exist_ok=True)
            (source / tpl_rel).write_text("retired rule body\n")
            runtime = root / ".claude"
            runtime_layout.render_runtime(source, runtime, ".claude", "V1.0.0", "claude")
            (runtime / inst_rel).write_text("retired rule body\n")
            before = S.snapshot_optional_rules(root, [".claude"])
            # 新版不再提供该模板位（上游移除了这条 OPTIONAL_RULES）。
            (source / tpl_rel).unlink()
            report = S.Report()
            with mock.patch.object(L, "OPTIONAL_RULES", ()):
                S.refresh_optional_rules(root, [".claude"], before, report)
            self.assertFalse((runtime / inst_rel).exists(),
                             "退役可选规则的未改动安装副本应被删除")
            self.assertTrue(any(inst_rel in a.get("path", "") for a in report.actions))

    def test_retired_optional_rule_modified_copy_kept_with_warning(self):
        """退役可选规则的安装副本若被本地改过，不删、告警并留证据。"""
        from unittest import mock
        with H.TempRepo() as root:
            source = root.parent / "optional-source"
            for directory in L.RUNTIME_DIRS:
                path = source / directory / "README.md"
                path.parent.mkdir(parents=True)
                path.write_text("# fixture\n")
            tpl_rel, inst_rel = L.OPTIONAL_RULES[0]
            (source / tpl_rel).parent.mkdir(parents=True, exist_ok=True)
            (source / tpl_rel).write_text("retired rule body\n")
            runtime = root / ".claude"
            runtime_layout.render_runtime(source, runtime, ".claude", "V1.0.0", "claude")
            (runtime / inst_rel).write_text("local customization\n")
            before = S.snapshot_optional_rules(root, [".claude"])
            (source / tpl_rel).unlink()
            report = S.Report()
            with mock.patch.object(L, "OPTIONAL_RULES", ()):
                S.refresh_optional_rules(root, [".claude"], before, report)
            self.assertEqual((runtime / inst_rel).read_text(), "local customization\n")
            self.assertTrue(any(inst_rel in w for w in report.warnings))


if __name__ == "__main__":
    unittest.main()
