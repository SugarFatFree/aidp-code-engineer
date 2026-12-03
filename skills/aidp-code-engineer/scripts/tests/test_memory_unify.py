#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""记忆文件形态统一：无论启用哪些 Agent，项目记忆正文恒在 `AGENTS.md`，`CLAUDE.md` 恒为一行 `@AGENTS.md` 薄壳。

覆盖：新装落点、旧项目三种形态的迁移（只有 CLAUDE.md 正文 / 只有 AGENTS.md 正文 / 两者并存且正文不同）、
同版本 fill 路径、备份、用户内容不丢、幂等、`verify.py` 与 `agent_env.py` 的消费口径。
"""
import json
import re
import subprocess
import sys
import unittest
from pathlib import Path

import _helpers as H
import scaffold_lib as L

SHELL = "@AGENTS.md\n"
NO_MEMORY_OPS = {"create", "update", "merge", "queue", "backup"}


def scaffold(root, *args):
    p = subprocess.run([sys.executable, str(H.SCRIPTS / "scaffold.py"), str(root), "--json", *map(str, args)],
                       capture_output=True, text=True, env=H.clean_env(), stdin=subprocess.DEVNULL)
    if p.returncode != 0:
        raise AssertionError(f"scaffold.py → exit {p.returncode}\n{p.stdout}\n{p.stderr}")
    return json.loads(p.stdout)


def init(root, agents="claude"):
    return scaffold(root, "--mode", "init", "--agent", agents, "--user", "alice")


def upgrade(root, agents="claude"):
    return scaffold(root, "--mode", "upgrade", "--agent", agents, "--user", "alice")


def read(root, name):
    p = Path(root) / name
    return p.read_text(encoding="utf-8") if p.exists() else None


def memory_ops(result):
    return [a for a in result["actions"] if a["op"] in NO_MEMORY_OPS]


def backups(root):
    return [p for p, _stamp in L.scan_backups(Path(root))]


def agent_env_memory_file(root, home=".claude"):
    p = subprocess.run([sys.executable, str(Path(root) / home / "scripts/agent_env.py"), "memory-file", "--root", str(root)],
                       capture_output=True, text=True, env=H.clean_env())
    return json.loads(p.stdout)["memory_file"]


class MemoryTargetTest(unittest.TestCase):
    def test_target_is_agents_md_whatever_the_agents_or_existing_bodies(self):
        with H.TempRepo() as root:
            for agents in (["claude"], ["codex"], ["dsh"], ["claude", "codex"], ["claude", "codex", "dsh"]):
                self.assertEqual(L.memory_target(root, agents), "AGENTS.md", agents)
            (root / "CLAUDE.md").write_text("# 旧正文\n只有 CLAUDE.md 有正文\n", encoding="utf-8")
            self.assertEqual(L.memory_target(root, ["claude"]), "AGENTS.md")
            (root / "AGENTS.md").write_text("# 正文\n", encoding="utf-8")
            self.assertEqual(L.memory_target(root, ["claude"]), "AGENTS.md")


class FreshInstallTest(unittest.TestCase):
    def test_claude_only_install_puts_body_in_agents_and_shell_in_claude(self):
        with H.TempRepo() as root:
            init(root, "claude")
            body = read(root, "AGENTS.md")
            self.assertTrue(L.looks_like_aidp_body(body))
            self.assertEqual(read(root, "CLAUDE.md"), SHELL)
            self.assertEqual(agent_env_memory_file(root), "AGENTS.md")
            rc, errors, out = H.verify(root, "V0.1.0", "alice")
            self.assertEqual(errors, [], out)
            ledger = L._uf_load(root)
            self.assertEqual(ledger.get("template:main-memory"),
                             L.sha256((L.SKILL_DIR / L.MEMORY_TPL_REL).read_bytes()))
            self.assertEqual(memory_ops(upgrade(root, "claude")), [])
            self.assertEqual(read(root, "AGENTS.md"), body)

    def test_every_agent_combination_gets_the_same_shape(self):
        for agents in ("codex", "dsh", "claude,codex", "claude,codex,dsh"):
            with self.subTest(agents=agents), H.TempRepo() as root:
                init(root, agents)
                self.assertTrue(L.looks_like_aidp_body(read(root, "AGENTS.md")))
                self.assertEqual(read(root, "CLAUDE.md"), SHELL)

    def test_adding_an_agent_later_needs_no_memory_migration(self):
        with H.TempRepo() as root:
            init(root, "claude")
            body = read(root, "AGENTS.md")
            res = upgrade(root, "claude,codex")
            self.assertEqual(read(root, "AGENTS.md"), body)
            self.assertEqual(read(root, "CLAUDE.md"), SHELL)
            self.assertFalse([a for a in res["actions"] if a["path"] in ("AGENTS.md", "CLAUDE.md")],
                             res["actions"])


class LegacyMigrationTest(unittest.TestCase):
    def installed(self, root, agents="claude"):
        init(root, agents)
        return read(root, "AGENTS.md")

    def test_a_only_claude_md_body_moves_into_agents_md_in_same_version_fill(self):
        with H.TempRepo() as root:
            body = self.installed(root) + "\n项目 custom：发布窗口为周五。\n"
            (root / "AGENTS.md").unlink()
            (root / "CLAUDE.md").write_text(body, encoding="utf-8")
            res = upgrade(root)
            self.assertEqual(res["contract_decision"], "fill", res)
            self.assertEqual(read(root, "AGENTS.md"), body)
            self.assertEqual(read(root, "CLAUDE.md"), SHELL)
            saved = [b for b in backups(root) if (b / "CLAUDE.md").is_file()]
            self.assertTrue(saved and (saved[0] / "CLAUDE.md").read_text(encoding="utf-8") == body)
            self.assertFalse([e for e in res["rewrite_queue"] if e.split("\t")[0] == "CLAUDE.md"])
            self.assertEqual(memory_ops(upgrade(root)), [])
            self.assertEqual(read(root, "AGENTS.md"), body)

    def test_a_non_aidp_claude_md_is_merged_into_custom_and_queued(self):
        with H.TempRepo() as root:
            user_md = "# 商城项目\n\n## 团队规则\n\n- 自定义规则 XYZ\n"
            (root / "CLAUDE.md").write_text(user_md, encoding="utf-8")
            (root / "web").mkdir()
            (root / "web/package.json").write_text('{"dependencies": {"vue": "^3"}}', encoding="utf-8")
            res = scaffold(root, "--version", "V1.0.0", "--agent", "claude", "--user", "alice")
            self.assertEqual(res["mode"], "migrate")
            body = read(root, "AGENTS.md")
            self.assertTrue(L.looks_like_aidp_body(body))
            self.assertIn("自定义规则 XYZ", L.custom_section(body))
            self.assertEqual(read(root, "CLAUDE.md"), SHELL)
            self.assertIn("AGENTS.md", {e.split("\t")[0] for e in res["rewrite_queue"]})
            self.assertEqual((backups(root)[0] / "CLAUDE.md").read_text(encoding="utf-8"), user_md)
            self.assertEqual(memory_ops(upgrade(root)), [])

    def test_b_only_agents_md_body_keeps_body_and_adds_shell(self):
        with H.TempRepo() as root:
            body = self.installed(root, "codex")
            (root / "CLAUDE.md").unlink()
            res = upgrade(root, "codex")
            self.assertEqual(read(root, "AGENTS.md"), body)
            self.assertEqual(read(root, "CLAUDE.md"), SHELL)
            self.assertFalse([a for a in res["actions"] if a["path"] == "AGENTS.md"], res["actions"])

    def test_b_non_shell_claude_md_extra_content_is_folded_once(self):
        with H.TempRepo() as root:
            body = self.installed(root)
            claude = "@AGENTS.md\n\n独有的项目规则\n"
            (root / "CLAUDE.md").write_text(claude, encoding="utf-8")
            res = upgrade(root)
            merged = read(root, "AGENTS.md")
            self.assertTrue(merged.startswith(body.rstrip("\n")))
            custom = L.custom_section(merged)
            self.assertEqual(custom.count("独有的项目规则"), 1)
            self.assertIn("### 原 CLAUDE.md 内容", custom)
            self.assertNotIn("@AGENTS.md", custom)
            self.assertEqual(read(root, "CLAUDE.md"), SHELL)
            self.assertEqual((backups(root)[0] / "CLAUDE.md").read_text(encoding="utf-8"), claude)
            self.assertIn("AGENTS.md", {e.split("\t")[0] for e in res["rewrite_queue"]})
            self.assertEqual(memory_ops(upgrade(root)), [])
            self.assertEqual(read(root, "AGENTS.md"), merged)

    def test_c_both_aidp_bodies_agents_is_primary_and_other_custom_is_kept(self):
        with H.TempRepo() as root:
            base = self.installed(root)
            agents_body = base + "\n团队规则 A：发布窗口周五。\n"
            claude_body = base + "\n个人规则 C：本地用 pnpm。\n"
            (root / "AGENTS.md").write_text(agents_body, encoding="utf-8")
            (root / "CLAUDE.md").write_text(claude_body, encoding="utf-8")
            upgrade(root)
            merged = read(root, "AGENTS.md")
            custom = L.custom_section(merged)
            self.assertIn("团队规则 A：发布窗口周五。", custom)
            self.assertEqual(custom.count("个人规则 C：本地用 pnpm。"), 1)
            self.assertEqual(read(root, "CLAUDE.md"), SHELL)
            saved = backups(root)
            self.assertTrue(any((b / "CLAUDE.md").is_file() and
                                (b / "CLAUDE.md").read_text(encoding="utf-8") == claude_body for b in saved))
            self.assertTrue(any((b / "AGENTS.md").is_file() and
                                (b / "AGENTS.md").read_text(encoding="utf-8") == agents_body for b in saved))
            self.assertEqual(memory_ops(upgrade(root)), [])
            self.assertEqual(read(root, "AGENTS.md"), merged)

    def test_c_aidp_form_wins_over_a_plain_agents_md(self):
        with H.TempRepo() as root:
            base = self.installed(root)
            claude_body = base + "\n个人规则 C：本地用 pnpm。\n"
            agents_plain = "# 旧团队约定\n\n团队旧规则 T：评审两人。\n"
            (root / "AGENTS.md").write_text(agents_plain, encoding="utf-8")
            (root / "CLAUDE.md").write_text(claude_body, encoding="utf-8")
            upgrade(root)
            merged = read(root, "AGENTS.md")
            self.assertTrue(L.looks_like_aidp_body(merged))
            custom = L.custom_section(merged)
            self.assertIn("个人规则 C：本地用 pnpm。", custom)
            self.assertIn("团队旧规则 T：评审两人。", custom)
            self.assertIn("### 原 AGENTS.md 内容", custom)
            self.assertEqual(read(root, "CLAUDE.md"), SHELL)
            saved = backups(root)
            self.assertTrue(any((b / "AGENTS.md").is_file() and
                                (b / "AGENTS.md").read_text(encoding="utf-8") == agents_plain for b in saved))
            self.assertEqual(memory_ops(upgrade(root)), [])

    def test_c_content_already_in_agents_md_is_not_duplicated(self):
        with H.TempRepo() as root:
            base = self.installed(root)
            shared = "共享规则 S：评审必须两人。"
            (root / "AGENTS.md").write_text(base + f"\n{shared}\n", encoding="utf-8")
            (root / "CLAUDE.md").write_text(f"# 本地\n\n{shared}\n", encoding="utf-8")
            upgrade(root)
            merged = read(root, "AGENTS.md")
            self.assertEqual(merged.count(shared), 1)
            self.assertNotIn("### 原 CLAUDE.md 内容", merged)
            self.assertEqual(read(root, "CLAUDE.md"), SHELL)

    def test_verify_flags_a_legacy_claude_md_body(self):
        with H.TempRepo() as root:
            body = self.installed(root)
            (root / "AGENTS.md").unlink()
            (root / "CLAUDE.md").write_text(body, encoding="utf-8")
            rc, errors, out = H.verify(root, "V0.1.0", "alice")
            self.assertTrue(any("AGENTS.md" in e and "正文" in e for e in errors), out)
            upgrade(root)
            rc, errors, out = H.verify(root, "V0.1.0", "alice")
            self.assertEqual(errors, [], out)


if __name__ == "__main__":
    unittest.main(verbosity=2)
