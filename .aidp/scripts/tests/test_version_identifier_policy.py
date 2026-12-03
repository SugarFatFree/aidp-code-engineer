#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""check_version_identifier.py 的项目级策略回归（A7）。

· 配置声明：`memory/aidp-config.yaml` 的 `version_identifier.exempt_paths / exempt_names / extra_names`
  （豁免路径、豁免常量名、额外按制品版本对待的名字），与 `.aidp-version-ignore` 合并生效。
· code-constant 默认只告警：默认档不改代码常量，并明确提示「可能影响外部契约」。
· `--apply` 后列出文档中残留的旧版本串（只列清单，不改文档）。
· 规则版本串（`ruleVersion` / `rule_version`）默认不检出（与发布版本无关，纳入即误报）；
  项目经 `extra_names` 显式声明后才作为落点。
"""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1]
VI_PATH = SCRIPTS / "check_version_identifier.py"
sys.path.insert(0, str(SCRIPTS))
import check_version_identifier as VI  # noqa: E402


def mk(files):
    root = Path(tempfile.mkdtemp())
    for rel, body in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(body, encoding="utf-8")
    return root


def cfg(root, body):
    (root / "memory").mkdir(exist_ok=True)
    (root / "memory/aidp-config.yaml").write_text("project:\n  name: demo\n" + body, encoding="utf-8")


def cli(root, *args):
    cp = subprocess.run([sys.executable, str(VI_PATH), "--root", str(root), *args],
                        capture_output=True, text=True)
    return cp


POM = ('<project xmlns="http://maven.apache.org/POM/4.0.0">'
       '<artifactId>mine</artifactId><version>0.2.0</version></project>')


class ConfigDeclarations(unittest.TestCase):
    def test_exempt_paths_from_config(self):
        root = mk({"code/b/mine/pom.xml": POM, "code/b/vendored/pom.xml": POM})
        self.assertEqual(VI.run(str(root), "V0.3.0", ["code"])["scanned"], 2)
        cfg(root, "version_identifier:\n  exempt_paths: [code/b/vendored]\n")
        r = VI.run(str(root), "V0.3.0", ["code"])
        self.assertEqual(r["scanned"], 1)
        self.assertEqual(r["mismatched"][0]["file"], "code/b/mine/pom.xml")

    def test_exempt_paths_merge_with_ignore_file(self):
        root = mk({"code/b/mine/pom.xml": POM, "code/b/v1/pom.xml": POM, "code/b/v2/pom.xml": POM,
                   ".aidp-version-ignore": "code/b/v1\n"})
        cfg(root, "version_identifier:\n  exempt_paths: [code/b/v2]\n")
        self.assertEqual(VI.run(str(root), "V0.3.0", ["code"])["scanned"], 1)

    def test_exempt_names_from_config(self):
        root = mk({"code/a/Rules.java": 'static final String RULE_VERSION = "1.1.0";\n'
                                        'static final String APP_VERSION = "0.2.0";\n'})
        self.assertEqual(len(VI.run(str(root), "V0.3.0", ["code"])["mismatched"]), 2)
        cfg(root, "version_identifier:\n  exempt_names: [RULE_VERSION]\n")
        r = VI.run(str(root), "V0.3.0", ["code"])
        self.assertEqual([h["name"] for h in r["mismatched"]], ["APP_VERSION"])

    def test_rule_version_strings_not_detected_by_default(self):
        files = {"code/a/rules.py": 'ruleVersion = "1.1.0"\nrule_version = "1.1.0"\n',
                 "code/a/rules.json.py": 'CFG = {"rule_version": "1.1.0"}\n'}
        root = mk(files)
        r = VI.run(str(root), "V0.3.0", ["code"])
        self.assertFalse(r["applicable"], "规则版本串默认不应被当作制品版本落点")

    def test_extra_names_opt_in(self):
        root = mk({"code/a/rules.py": 'ruleVersion = "1.1.0"\nCFG = {"rule_version": "1.1.0"}\n'})
        cfg(root, "version_identifier:\n  extra_names: [ruleVersion, rule_version]\n")
        r = VI.run(str(root), "V0.3.0", ["code"])
        self.assertEqual(sorted(h["name"] for h in r["mismatched"]), ["ruleVersion", "rule_version"])
        self.assertTrue(all(h["kind"] == "code-constant" for h in r["mismatched"]))

    def test_extra_names_never_in_default_apply_scope(self):
        root = mk({"code/a/rules.py": 'ruleVersion = "1.1.0"\n'})
        cfg(root, "version_identifier:\n  extra_names: [ruleVersion]\n")
        cp = cli(root, "--version", "V0.3.0", "--apply", "--json")
        out = json.loads(cp.stdout)
        self.assertEqual(out["applied"], [])
        self.assertEqual(len(out["skipped_out_of_scope"]), 1)
        self.assertIn('"1.1.0"', (root / "code/a/rules.py").read_text(encoding="utf-8"))

    def test_broken_config_value_is_ignored_not_crash(self):
        root = mk({"code/b/mine/pom.xml": POM})
        cfg(root, "version_identifier:\n  exempt_paths: 123\n  exempt_names: true\n")
        self.assertEqual(VI.run(str(root), "V0.3.0", ["code"])["scanned"], 1)


class CodeConstantAdvisory(unittest.TestCase):
    def setUp(self):
        self.root = mk({"code/a/Health.kt": 'const val SERVICE_VERSION = "0.2.0"\n',
                        "code/b/pom.xml": POM})

    def test_default_apply_leaves_constant_and_warns_external_contract(self):
        cp = cli(self.root, "--version", "V0.3.0", "--apply")
        self.assertIn('"0.2.0"', (self.root / "code/a/Health.kt").read_text(encoding="utf-8"))
        self.assertIn("外部契约", cp.stdout)

    def test_check_only_also_marks_risk(self):
        cp = cli(self.root, "--version", "V0.3.0")
        self.assertEqual(cp.returncode, 1)
        self.assertIn("外部契约", cp.stdout)

    def test_json_skipped_entry_carries_note(self):
        out = json.loads(cli(self.root, "--version", "V0.3.0", "--apply", "--json").stdout)
        notes = [h.get("note", "") for h in out["skipped_out_of_scope"]]
        self.assertTrue(notes and all("外部契约" in n for n in notes), notes)

    def test_all_scope_still_rewrites_constant(self):
        cli(self.root, "--version", "V0.3.0", "--apply", "--apply-scope", "all")
        self.assertIn('"0.3.0"', (self.root / "code/a/Health.kt").read_text(encoding="utf-8"))


class ResidualDocRefs(unittest.TestCase):
    def setUp(self):
        self.root = mk({
            "code/b/pom.xml": POM,
            "README.md": "当前版本 V0.2.0，镜像 app:0.2.0\n",
            "docs/deployment/部署说明.md": "部署 app-0.2.0.jar 到生产\n无关 10.2.0 与 0.2.01\n",
            "docs/V0.1.0/历史.md": "这里提到 0.2.0 属历史版本目录\n",
            "docs/版本更新日志.md": "- 0.2.0 发布\n",
            "docs/audit/V0.2.0/x.md": "审计 0.2.0\n",
        })

    def test_residual_refs_listed_after_apply(self):
        cp = cli(self.root, "--version", "V0.3.0", "--apply", "--json")
        out = json.loads(cp.stdout)
        files = sorted({r["file"] for r in out["residual_doc_refs"]})
        self.assertEqual(files, ["README.md", "docs/deployment/部署说明.md"])
        self.assertTrue(all(r["old"] == "0.2.0" for r in out["residual_doc_refs"]))
        self.assertIn("0.3.0", (self.root / "code/b/pom.xml").read_text(encoding="utf-8"))

    def test_docs_not_modified(self):
        before = (self.root / "README.md").read_text(encoding="utf-8")
        cli(self.root, "--version", "V0.3.0", "--apply")
        self.assertEqual((self.root / "README.md").read_text(encoding="utf-8"), before)

    def test_text_output_lists_residuals(self):
        cp = cli(self.root, "--version", "V0.3.0", "--apply")
        self.assertIn("残留旧版本串", cp.stdout)
        self.assertIn("README.md:1", cp.stdout)

    def test_no_residual_section_without_apply(self):
        out = json.loads(cli(self.root, "--version", "V0.3.0", "--json").stdout)
        self.assertNotIn("residual_doc_refs", out)

    def test_no_residual_when_nothing_applied(self):
        root = mk({"code/b/pom.xml": POM.replace("0.2.0", "0.3.0"), "README.md": "V0.2.0\n"})
        out = json.loads(cli(root, "--version", "V0.3.0", "--apply", "--json").stdout)
        self.assertEqual(out.get("residual_doc_refs", []), [])


if __name__ == "__main__":
    unittest.main()
