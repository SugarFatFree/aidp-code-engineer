#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""migrate.py 探测回归：子项目名取访问前缀（A5）、非标准目录落点与路径对照表（A6）。"""
import json
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import _helpers as H  # noqa: E402
import migrate  # noqa: E402


def write(root: Path, rel: str, text: str = "x\n"):
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def unit(units, path):
    return next(u for u in units if u["path"] == path)


class NameHintTest(unittest.TestCase):
    def test_backend_prefers_context_path_over_repo_name(self):
        with H.TempRepo("lingo-meeting-system") as root:
            write(root, "server/pom.xml", "<project/>\n")
            write(root, "server/src/main/resources/application.yml",
                  "server:\n  port: 8080\n  servlet:\n    context-path: /agtos-lingo-meeting\n"
                  "spring:\n  application:\n    name: lingo-meeting-service\n")
            item = unit(migrate.detect_code_units(root, "lingo-meeting-system"), "server")
            self.assertEqual(item["suggested"], "code/backend/agtos-lingo-meeting")
            self.assertEqual(item["name_source"], "context-path")
            self.assertEqual([h["value"] for h in item["name_hints"]],
                             ["agtos-lingo-meeting", "lingo-meeting-service"])
            self.assertIn("git mv server code/backend/agtos-lingo-meeting", item["command"])

    def test_root_unit_uses_hint_instead_of_derived_server_name(self):
        with H.TempRepo("lingo-meeting-system") as root:
            write(root, "pom.xml", "<project/>\n")
            write(root, "src/main/resources/application.properties",
                  "server.servlet.context-path=/agtos-lingo-meeting\nspring.application.name=svc\n")
            item = unit(migrate.detect_code_units(root, "lingo-meeting-system"), ".")
            self.assertEqual(item["suggested"], "code/backend/agtos-lingo-meeting")

    def test_application_name_is_second_choice_and_env_defaults_resolve(self):
        with H.TempRepo("proj") as root:
            write(root, "api/pom.xml", "<project/>\n")
            write(root, "api/src/main/resources/bootstrap.yml",
                  "spring:\n  application:\n    name: ${APP_NAME:meeting-core}\nserver:\n  servlet:\n"
                  "    context-path: ${CTX}\n")
            item = unit(migrate.detect_code_units(root, "proj"), "api")
            self.assertEqual(item["suggested"], "code/backend/meeting-core")
            self.assertEqual(item["name_source"], "spring.application.name")

    def test_frontend_uses_vite_base_then_package_name(self):
        with H.TempRepo("proj") as root:
            write(root, "web/package.json", json.dumps({"name": "meeting-ui-pkg", "devDependencies": {"vite": "5"}}))
            write(root, "web/vite.config.ts", "export default defineConfig({\n  base: '/agtos-lingo-meeting/',\n})\n")
            write(root, "admin/package.json", json.dumps({"name": "@org/admin-console",
                                                          "dependencies": {"vue": "3"}}))
            units = migrate.detect_code_units(root, "proj")
            web = unit(units, "web")
            self.assertEqual(web["suggested"], "code/frontend/agtos-lingo-meeting-web")
            self.assertEqual(web["name_source"], "vite-base")
            admin = unit(units, "admin")
            self.assertEqual(admin["suggested"], "code/frontend/admin-console")
            self.assertEqual(admin["name_source"], "package-name")

    def test_no_hints_keeps_previous_derivation(self):
        with H.TempRepo("lingo-meeting-system") as root:
            write(root, "pom.xml", "<project/>\n")
            item = unit(migrate.detect_code_units(root, "lingo-meeting-system"), ".")
            self.assertEqual(item["suggested"], "code/backend/lingo-meeting-system-server")
            self.assertNotIn("name_hints", item)
            self.assertNotIn("name_source", item)

    def test_unsafe_prefix_is_not_used_as_directory_name(self):
        with H.TempRepo("proj") as root:
            write(root, "svc/pom.xml", "<project/>\n")
            write(root, "svc/src/main/resources/application.yml",
                  "server:\n  servlet:\n    context-path: /我的 服务\n")
            item = unit(migrate.detect_code_units(root, "proj"), "svc")
            self.assertEqual(item["suggested"], "code/backend/svc")
            self.assertNotIn("name_hints", item)


class SkillPackageAndDocsTest(unittest.TestCase):
    def test_skill_package_dirs_suggest_code_skills(self):
        with H.TempRepo("proj") as root:
            write(root, "agtos-skill/SKILL.md", "---\nname: x\n---\n")
            write(root, "mcp-pack/manifest.json", "{}\n")
            write(root, "skills/one/SKILL.md", "---\nname: one\n---\n")
            write(root, "web/package.json", json.dumps({"dependencies": {"vue": "3"}}))
            write(root, "web/public/manifest.json", "{}\n")          # 前端单元内的 PWA manifest 不是技能包
            write(root, ".claude/skills/dev/SKILL.md", "x\n")        # 隐藏目录不扫
            found = {item["path"]: item for item in migrate.scan_skill_packages(root)}
            self.assertEqual(set(found), {"agtos-skill", "mcp-pack", "skills"})
            self.assertEqual(found["agtos-skill"]["suggested"], "code/skills/agtos-skill")
            self.assertEqual(found["mcp-pack"]["marker"], "manifest.json")
            self.assertEqual(found["skills"]["suggested"], "code/skills")
            self.assertTrue(found["agtos-skill"]["command"].endswith("git mv agtos-skill code/skills/agtos-skill"))

    def test_projects_without_skill_packages_are_unaffected(self):
        with H.TempRepo("proj") as root:
            write(root, "pom.xml", "<project/>\n")
            write(root, "code/skills/ok/SKILL.md", "x\n")             # 已在可选落点
            self.assertEqual(migrate.scan_skill_packages(root), [])

    def test_code_skills_dir_with_build_descriptor_is_not_a_code_unit(self):
        # code/skills/<id>/package.json 是技能自带的构建描述，不是业务代码单元——
        # 不得被 detect_code_units 建议迁入 code/frontend|backend（否则会提示错误的迁移命令）。
        with H.TempRepo("proj") as root:
            write(root, "code/skills/tool/package.json", '{"name": "tool"}\n')
            units = migrate.detect_code_units(root, "proj")
            self.assertFalse(any(u["path"].startswith("code/skills") for u in units), units)
            rows = [r for r in migrate.path_map_preview(root, "V0.1.0", "proj")
                    if "code/skills" in r["old"]]
            self.assertEqual(rows, [], rows)

    def test_nonstandard_docs_files_get_heuristic_suggestions(self):
        with H.TempRepo("proj") as root:
            write(root, "docs/integration/接口契约.md")
            write(root, "docs/integration/对接说明.md")
            write(root, "docs/integration/升级与验收.md")
            write(root, "docs/integration/随笔.md")
            item = next(d for d in migrate.scan_docs(root, "V1.0.0") if d["path"] == "docs/integration")
            by_name = {Path(f["path"]).name: f for f in item["files"]}
            self.assertEqual(by_name["接口契约.md"]["suggested"], "docs/design/detail/V1.0.0/")
            self.assertEqual(by_name["对接说明.md"]["suggested"], "docs/references/V1.0.0/")
            self.assertEqual(by_name["升级与验收.md"]["suggested"], "docs/deployment/V1.0.0/部署流程/")
            self.assertIsNone(by_name["随笔.md"]["suggested"])
            self.assertIsNone(item["suggested"])        # 目录级仍无统一落点，由逐文件建议承接


class MoveTableTest(unittest.TestCase):
    def test_record_moves_is_idempotent_and_updates_same_source(self):
        with H.TempRepo("proj") as root:
            first = migrate.record_moves(root, "V1.0.0", [("server", "code/backend/a"), ("web", "code/frontend/b")])
            self.assertEqual(first["rows"], 2)
            table = root / "docs/references/V1.0.0/路径迁移对照表.md"
            before = table.read_text(encoding="utf-8")
            self.assertIn("| `server` | `code/backend/a` |", before)
            migrate.record_moves(root, "V1.0.0", [("server", "code/backend/a")])
            self.assertEqual(table.read_text(encoding="utf-8"), before, "同一移动重复记录不改文件")
            migrate.record_moves(root, "V1.0.0", [("server", "code/backend/c")])
            after = table.read_text(encoding="utf-8")
            self.assertIn("`code/backend/c`", after)
            self.assertNotIn("`code/backend/a`", after)
            self.assertEqual(after.count("| `server` |"), 1)

    def test_cli_record_moves_and_detect_outputs(self):
        with H.TempRepo("proj") as root:
            write(root, "agtos-skill/SKILL.md", "x\n")
            write(root, "docs/integration/接口契约.md")
            out = H.run_json("migrate.py", "scan", root, "--version", "V1.0.0", "--json")
            self.assertEqual(out["skill_packages"][0]["suggested"], "code/skills/agtos-skill")
            olds = {row["old"]: row for row in out["path_map"]}
            self.assertEqual(olds["agtos-skill"]["new"], "code/skills/agtos-skill")
            self.assertEqual(olds["docs/integration/接口契约.md"]["new"], "docs/design/detail/V1.0.0/接口契约.md")
            cp = H.run_script("migrate.py", "record-moves", root, "--version", "V1.0.0",
                              "--move", "agtos-skill=code/skills/agtos-skill", "--json")
            self.assertEqual(json.loads(cp.stdout)["rows"], 1)
            bad = H.run_script("migrate.py", "record-moves", root, "--version", "V1.0.0", "--move", "oops", check=False)
            self.assertEqual(bad.returncode, 2)
            detect = H.run_json("scaffold.py", root, "--detect")
            self.assertIn("skill_packages", detect)
            self.assertIn("path_map", detect)

    def test_place_inputs_records_real_moves_only(self):
        with H.TempRepo("proj") as root:
            write(root, "产品需求PRD.md", "# prd\n")
            acts = migrate.place_inputs(root, "V1.0.0", copy=True)
            self.assertEqual(acts[0]["op"], "copy")
            self.assertFalse((root / "docs/references/V1.0.0/路径迁移对照表.md").exists())
            (root / "docs/requirements").parent.mkdir(exist_ok=True)
            import shutil
            shutil.rmtree(root / "docs/requirements")
            acts = migrate.place_inputs(root, "V1.0.0")
            self.assertIn(acts[0]["op"], ("git mv", "move"))
            table = (root / "docs/references/V1.0.0/路径迁移对照表.md").read_text(encoding="utf-8")
            self.assertIn("| `产品需求PRD.md` | `docs/requirements/V1.0.0/产品提供/产品需求PRD.md` |", table)


class SyncPathsTest(unittest.TestCase):
    """C1-2：按对照表生成「旧路径 → 新路径」替换清单；可选确定性应用，清单恒先落盘。"""

    def _seed(self, root):
        migrate.record_moves(root, "V1.0.0", [("server", "code/backend/app"), ("web", "code/frontend/ui")])
        write(root, ".gitignore", "node_modules/\n/server/target/\nweb/dist\n")
        write(root, ".dockerignore", "server/logs\n")
        write(root, "Dockerfile", "FROM x\nCOPY server/target/app.jar /app.jar\nWORKDIR /srv\n")
        write(root, "scripts/build.sh", "#!/bin/sh\ncd server && mvn package\nnpm --prefix web run build\necho the web server is up\n")
        write(root, ".github/workflows/ci.yml", "jobs:\n  b:\n    steps:\n      - run: cd web && npm ci\n")
        write(root, "README.md", "见 [后端](server/README.md) 与 `web/src`；这是一台 server 的 web 页面。\n")
        write(root, "docs/notes.md", "历史上目录叫 server，现已迁移。\n")

    def test_plan_lists_entries_without_touching_files(self):
        with H.TempRepo("proj") as root:
            self._seed(root)
            before = (root / "Dockerfile").read_text(encoding="utf-8")
            out = H.run_json("migrate.py", "sync-paths", root, "--version", "V1.0.0", "--json")
            self.assertFalse(out["applied"])
            keyed = {(e["file"], e["old"]) for e in out["entries"]}
            for want in ((".gitignore", "server"), (".gitignore", "web"), (".dockerignore", "server"),
                         ("Dockerfile", "server"), ("scripts/build.sh", "server"), ("scripts/build.sh", "web"),
                         (".github/workflows/ci.yml", "web"), ("README.md", "server"), ("README.md", "web")):
                self.assertIn(want, keyed)
            self.assertNotIn(("docs/notes.md", "server"), keyed, "正文里孤立的单词不当路径")
            self.assertEqual((root / "Dockerfile").read_text(encoding="utf-8"), before)
            sheet = root / "docs/references/V1.0.0/路径引用同步清单.md"
            self.assertTrue(sheet.is_file())
            self.assertIn("| `Dockerfile` | 2 | `server` | `code/backend/app` |", sheet.read_text(encoding="utf-8"))
            kinds = {e["file"]: e["kind"] for e in out["entries"]}
            self.assertEqual(kinds[".gitignore"], "ignore")
            self.assertEqual(kinds["Dockerfile"], "docker")
            self.assertEqual(kinds["scripts/build.sh"], "script")
            self.assertEqual(kinds[".github/workflows/ci.yml"], "ci")
            self.assertEqual(kinds["README.md"], "doc")

    def test_bare_word_in_script_is_not_a_path(self):
        with H.TempRepo("proj") as root:
            self._seed(root)
            out = H.run_json("migrate.py", "sync-paths", root, "--version", "V1.0.0", "--json")
            lines = [e["line"] for e in out["entries"] if e["file"] == "scripts/build.sh" and e["old"] == "web"]
            self.assertEqual(lines, [3], "只有 `--prefix web` 是路径引用，`the web server` 不是")

    def test_apply_rewrites_deterministically_and_is_idempotent(self):
        with H.TempRepo("proj") as root:
            self._seed(root)
            out = H.run_json("migrate.py", "sync-paths", root, "--version", "V1.0.0", "--apply", "--json")
            self.assertTrue(out["applied"])
            self.assertEqual((root / ".gitignore").read_text(encoding="utf-8"),
                             "node_modules/\n/code/backend/app/target/\ncode/frontend/ui/dist\n")
            self.assertIn("COPY code/backend/app/target/app.jar", (root / "Dockerfile").read_text(encoding="utf-8"))
            sh = (root / "scripts/build.sh").read_text(encoding="utf-8")
            self.assertIn("cd code/backend/app && mvn", sh)
            self.assertIn("the web server is up", sh)
            readme = (root / "README.md").read_text(encoding="utf-8")
            self.assertIn("](code/backend/app/README.md)", readme, "文档只改 markdown 链接目标")
            self.assertIn("`web/src`", readme, "文档里的行内引用只列清单、不自动改")
            sheet = (root / "docs/references/V1.0.0/路径引用同步清单.md").read_text(encoding="utf-8")
            self.assertIn("已应用", sheet)
            self.assertIn("待人工", sheet)
            again = H.run_json("migrate.py", "sync-paths", root, "--version", "V1.0.0", "--apply", "--json")
            self.assertEqual([e for e in again["entries"] if e["status"] == "applied"], [])

    def test_table_and_sheet_themselves_are_never_rewritten(self):
        with H.TempRepo("proj") as root:
            self._seed(root)
            H.run_json("migrate.py", "sync-paths", root, "--version", "V1.0.0", "--apply", "--json")
            table = (root / "docs/references/V1.0.0/路径迁移对照表.md").read_text(encoding="utf-8")
            self.assertIn("| `server` | `code/backend/app` |", table)

    def test_missing_table_is_a_usage_error(self):
        with H.TempRepo("proj") as root:
            cp = H.run_script("migrate.py", "sync-paths", root, "--version", "V1.0.0", check=False)
            self.assertEqual(cp.returncode, 2)

    def test_no_references_writes_no_sheet(self):
        with H.TempRepo("proj") as root:
            migrate.record_moves(root, "V1.0.0", [("server", "code/backend/app")])
            out = H.run_json("migrate.py", "sync-paths", root, "--version", "V1.0.0", "--json")
            self.assertEqual(out["entries"], [])
            self.assertFalse((root / "docs/references/V1.0.0/路径引用同步清单.md").exists())


class InitOnNonEmptyRepoTest(unittest.TestCase):
    """C1-1：显式 init 遇到已有代码的仓库 → 转 migrate（并保全），而不是当空项目覆盖。"""

    def _run(self, root, *extra):
        cp = H.run_script("scaffold.py", root, "--json", "--version", "V0.1.0", "--agent", "claude",
                          "--no-agent-sync", *extra, check=False)
        return cp, (json.loads(cp.stdout) if cp.stdout.strip().startswith("{") else None)

    def test_explicit_init_with_code_is_converted_to_migrate(self):
        with H.TempRepo("proj") as root:
            write(root, "server/pom.xml", "<project/>\n")
            write(root, "server/src/Main.java", "class Main {}\n")
            cp, res = self._run(root, "--mode", "init")
            self.assertEqual(cp.returncode, 0, cp.stdout + cp.stderr)
            self.assertEqual(res["mode"], "migrate")
            self.assertEqual(res["mode_converted"]["from"], "init")
            self.assertTrue(any("已有代码" in n for n in res["notes"]), res["notes"])
            self.assertTrue((root / "server/src/Main.java").is_file(), "已有代码一字不动")

    def test_explicit_init_on_empty_repo_stays_init(self):
        with H.TempRepo("proj") as root:
            cp, res = self._run(root, "--mode", "init")
            self.assertEqual(cp.returncode, 0, cp.stdout + cp.stderr)
            self.assertEqual(res["mode"], "init")
            self.assertNotIn("mode_converted", res)

    def test_detect_flags_nonempty_repo(self):
        with H.TempRepo("proj") as root:
            write(root, "web/package.json", '{"name":"w","dependencies":{"vue":"3"}}\n')
            det = H.run_json("scaffold.py", root, "--detect")
            self.assertEqual(det["mode"], "migrate")
            self.assertTrue(det["non_empty"])


if __name__ == "__main__":
    unittest.main()
