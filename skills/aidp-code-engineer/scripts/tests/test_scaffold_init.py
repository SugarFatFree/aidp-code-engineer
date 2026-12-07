#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""init 冒烟：三种 Agent 组合、首版部署骨架、运行包布局契约。"""
from argparse import Namespace
from pathlib import Path
import json
from unittest import mock
import os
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
    fake_dsh_env,
    agent_sync_check,
    _runtime_source_for,
)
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


if __name__ == "__main__":
    unittest.main()
