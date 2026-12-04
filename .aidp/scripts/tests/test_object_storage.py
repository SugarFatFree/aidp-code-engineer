#!/usr/bin/env python3
"""B5：配置、业务代码扫描、文档与 CLI 三组定向测试；不连接对象存储。"""
import importlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

SCRIPTS = Path(os.environ.get("AIDP_B5_SCRIPTS", Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(SCRIPTS))
import aidp_config as config

KEY = "object_storage.auto_create_bucket"


class Fixture(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def put(self, rel, text):
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def configure(self, value):
        self.put("memory/aidp-config.yaml", "object_storage:\n  auto_create_bucket: " + value + "\n")

    def scan(self):
        return importlib.import_module("check_object_storage").scan(self.root)

    def cli(self, script, *args):
        return subprocess.run([sys.executable, "-B", str(SCRIPTS / script), "--root", str(self.root), *args],
                              capture_output=True, text=True, timeout=20)


class ConfigReaderTests(Fixture):
    def test_missing_config_defaults_true_without_writing(self):
        state = config.object_storage(self.root)
        self.assertIs(state["auto_create_bucket"], True)
        self.assertEqual(state["status"], "default")
        self.assertFalse((self.root / "memory").exists())

    def test_explicit_bool_and_compatible_spellings(self):
        for raw, expected in (("true", True), ("false", False), ("yes", True), ("off", False), ("1", True), ("0", False)):
            with self.subTest(raw=raw):
                self.configure(raw)
                state = config.object_storage(self.root)
                self.assertIs(state["auto_create_bucket"], expected)
                self.assertEqual(state["status"], "ready")

    def test_missing_key_and_null_use_default(self):
        for text in ("project: {}\n", "object_storage: {}\n", "object_storage: null\n",
                     "object_storage:\n  auto_create_bucket: null\n"):
            with self.subTest(text=text):
                self.put("memory/aidp-config.yaml", text)
                self.assertEqual(config.object_storage(self.root)["status"], "default")
                self.assertIs(config.object_storage(self.root)["auto_create_bucket"], True)

    def test_invalid_scalar_section_and_decode_failure_visible(self):
        for text in ("object_storage:\n  auto_create_bucket: perhaps\n", "object_storage: false\n",
                     "object_storage: []\n", "object_storage:\n  auto_create_bucket: {}\n"):
            with self.subTest(text=text):
                self.put("memory/aidp-config.yaml", text)
                state = config.object_storage(self.root)
                self.assertEqual(state["status"], "invalid")
                self.assertIs(state["auto_create_bucket"], True)
                self.assertTrue(any("object_storage" in w for w in config.config_warnings(self.root)))
        (self.root / "memory/aidp-config.yaml").write_bytes(b"\xff\xfe")
        self.assertEqual(config.object_storage(self.root)["status"], "invalid")
        self.assertIs(config.object_storage(self.root)["auto_create_bucket"], True)

    def test_direct_set_rejects_invalid_before_creating_file(self):
        for raw in ("perhaps", 2, [], {}, 0.0):
            with self.subTest(raw=raw), self.assertRaisesRegex(ValueError, "object_storage.auto_create_bucket"):
                config.set_scalar(self.root, KEY, raw)
        self.assertFalse((self.root / "memory").exists())

    def test_direct_set_roundtrip_preserves_other_sections_and_comments(self):
        original = "# keep\nproject:\n  name: example # retain\nobject_storage:\n  # switch\n  auto_create_bucket: true\n"
        path = self.put("memory/aidp-config.yaml", original)
        for value, expected in ((False, False), ("on", True), (None, True)):
            config.set_scalar(self.root, KEY, value)
            self.assertIs(config.object_storage(self.root)["auto_create_bucket"], expected)
            self.assertTrue(path.read_text().startswith("# keep\nproject:\n  name: example # retain\n"))
            self.assertIn("  # switch\n", path.read_text())
        before = path.read_bytes()
        with self.assertRaises(ValueError):
            config.set_scalar(self.root, KEY, "unknown")
        self.assertEqual(path.read_bytes(), before)

    def test_inline_mapping_set_roundtrip(self):
        path = self.put("memory/aidp-config.yaml", "object_storage: {auto_create_bucket: true, note: keep} # retain\n")
        config.set_scalar(self.root, KEY, False)
        self.assertIs(config.object_storage(self.root)["auto_create_bucket"], False)
        self.assertIn("note: keep", path.read_text())
        self.assertIn("# retain", path.read_text())

    def test_set_empty_inline_and_null_sections(self):
        for section in ("{}", "null", "~", "{note: keep}"):
            with self.subTest(section=section):
                self.put("memory/aidp-config.yaml", f"object_storage: {section} # retain\n")
                config.set_scalar(self.root, KEY, False)
                self.assertIs(config.object_storage(self.root)["auto_create_bucket"], False)
                self.assertIn("# retain", (self.root / "memory/aidp-config.yaml").read_text())

    def test_template_and_known_key(self):
        config.ensure(self.root)
        self.assertIs(config.get(self.root, KEY), True)
        self.assertFalse(any("object_storage" in w for w in config.config_warnings(self.root)))

    def test_cli_set_reader_and_show(self):
        bad = self.cli("aidp_config.py", "set", KEY, "perhaps")
        self.assertEqual(bad.returncode, 2, bad.stdout + bad.stderr)
        self.assertIn(KEY, bad.stderr)
        self.assertFalse((self.root / "memory").exists())
        good = self.cli("aidp_config.py", "set", KEY, "false")
        self.assertEqual(good.returncode, 0, good.stderr)
        read = self.cli("aidp_config.py", "object-storage")
        self.assertEqual(read.returncode, 0, read.stderr)
        self.assertIs(json.loads(read.stdout)["auto_create_bucket"], False)
        show = self.cli("aidp_config.py", "show")
        self.assertIs(json.loads(show.stdout)["object_storage"]["auto_create_bucket"], False)
        self.configure("perhaps")
        bad_read = self.cli("aidp_config.py", "object-storage")
        self.assertEqual(bad_read.returncode, 2)
        self.assertEqual(json.loads(bad_read.stdout)["status"], "invalid")


class CodeScanTests(Fixture):
    def test_three_sdks_missing_ensure_warn(self):
        sources = {
            "Store.java": "class Store { MinioClient client; void save() { client.putObject(args); } }",
            "store.py": "import boto3\ns3 = boto3.client('s3')\ns3.upload_file(path, bucket, key)\n",
            "store.ts": "import OSS from 'ali-oss'; const client = new OSS(options); client.put(key, data);",
        }
        for name, code in sources.items():
            self.put("code/backend/app/" + name, code)
        result = self.scan()
        findings = result["findings"]
        self.assertEqual(len(findings), 3, findings)
        self.assertEqual({f["level"] for f in findings}, {"WARN"})
        self.assertEqual({f["rule"] for f in findings}, {"O1"})
        self.assertTrue(all("跨类" in f["message"] for f in findings))

    def test_actual_ensure_calls_and_read_only_do_not_warn(self):
        for index, call in enumerate(("client.bucketExists(bucket)", "client.makeBucket(args)", "ensureBucket(bucket)")):
            self.put(f"server/Store{index}.java", f"class Store{index} {{ MinioClient client; void save() {{ {call}; client.putObject(args); }} }}")
        self.put("server/read.py", "from minio import Minio\nclient.get_object(bucket, key)\n")
        self.assertEqual(self.scan()["findings"], [])

    def test_comments_and_strings_neither_writes_nor_ensure(self):
        self.put("server/Noise.java", 'class Noise { MinioClient client; String s = "client.putObject(args)"; /* client.putObject(args); */ }')
        self.put("server/Store.java", 'class Store { MinioClient client; String s = "client.makeBucket(args)"; /* client.bucketExists(b); */ void save() { client.putObject(args); } }')
        findings = self.scan()["findings"]
        self.assertEqual(len(findings), 1, findings)
        self.assertEqual(findings[0]["file"], "server/Store.java")

    def test_python_docstring_and_multiline_strings_not_calls(self):
        self.put("src/store.py", 'from minio import Minio\n"""client.put_object(b, k, d)"""\nnote = "client.make_bucket(b)"\nclient.put_object(b, k, d)\n')
        findings = self.scan()["findings"]
        self.assertEqual(len(findings), 1, findings)
        self.assertEqual(findings[0]["line"], 4)

    def test_only_client_names_in_comments_or_strings_not_usage(self):
        self.put("src/noise.js", 'const note = "S3Client"; // MinioClient\nother.upload(data);')
        self.assertEqual(self.scan()["findings"], [])

    def test_declarations_are_not_confirmation_calls(self):
        self.put("src/store.java", "class Store { MinioClient client; boolean bucketExists; void save() { client.putObject(args); } }")
        self.assertEqual(len(self.scan()["findings"]), 1)

    def test_cross_file_confirmation_does_not_silence_unrelated_writer(self):
        self.put("src/Init.java", "class Init { MinioClient client; void init() { client.makeBucket(args); } }")
        self.put("src/Store.java", "class Store { MinioClient client; void save() { helper.prepare(); client.putObject(args); } }")
        self.assertEqual(len(self.scan()["findings"]), 1)

    def test_other_class_in_same_file_does_not_confirm_writer(self):
        self.put("src/store.java", "import io.minio.MinioClient;\nclass Init { void init() { client.makeBucket(args); } }\nclass Store { void save() { client.putObject(args); } }\n")
        findings = self.scan()["findings"]
        self.assertEqual(len(findings), 1, findings)
        self.assertEqual(findings[0]["line"], 3)

    def test_uncalled_ensure_method_is_not_a_call(self):
        self.put("src/store.java", "class Store { MinioClient client; void ensureBucket() {} void save() { client.putObject(args); } }")
        self.assertEqual(len(self.scan()["findings"]), 1)

    def test_typed_typescript_method_declaration_does_not_confirm_writer(self):
        source = ("import { S3Client, PutObjectCommand } from '@aws-sdk/client-s3';\n"
                  "class Store { client = new S3Client({});\n"
                  "ensureBucket(): Promise<void> { return Promise.resolve(); }\n"
                  "save() { this.client.send(new PutObjectCommand(args)); } }\n")
        self.put('src/store.ts', source)
        findings = self.scan()['findings']
        self.assertEqual([f['rule'] for f in findings], ['O1'], findings)
        # 真正的同类确认调用仍可抵扣，不能为修漏报变成恒报。
        self.put('src/store.ts', source.replace('save() {', 'save() { this.ensureBucket();'))
        self.assertEqual(self.scan()['findings'], [])

    def test_go_receivers_do_not_share_confirmation(self):
        source = ('package storage\nimport "github.com/minio/minio-go/v7"\n'
                  'func (s *Init) prepare() { s.client.MakeBucket(ctx, bucket, opts) }\n'
                  'func (s *Store) save() { s.client.PutObject(ctx, bucket, key, data) }\n')
        self.put('src/store.go', source)
        findings = self.scan()['findings']
        self.assertEqual([f['rule'] for f in findings], ['O1'], findings)
        self.assertEqual(findings[0]['scope'], 'Store')
        self.assertEqual(findings[0]['line'], 4)
        self.put('src/store.go', source.replace('*Init', '*Store'))
        self.assertEqual(self.scan()['findings'], [])

    def test_aws_request_construction_without_dispatch_is_not_write(self):
        self.put('src/store.ts', "import { S3Client, PutObjectCommand } from '@aws-sdk/client-s3';\n"
                 "const command = new PutObjectCommand(args);\n")
        self.assertEqual(self.scan()['findings'], [])

    def test_aws_confirmation_request_without_dispatch_does_not_confirm_write(self):
        source = ("import { S3Client, PutObjectCommand, HeadBucketCommand } from '@aws-sdk/client-s3';\n"
                  "const client = new S3Client({});\n"
                  "const command = new HeadBucketCommand(args);\n"
                  "client.send(new PutObjectCommand(args));\n")
        self.put('src/store.ts', source)
        self.assertEqual([f['rule'] for f in self.scan()['findings']], ['O1'])
        self.put('src/store.ts', source.replace('const command = new HeadBucketCommand(args);',
                                               'client.send(new HeadBucketCommand(args));'))
        self.assertEqual(self.scan()['findings'], [])

    def test_import_text_in_string_is_not_sdk_import(self):
        self.put("src/noise.js", 'const text = "import OSS from \'ali-oss\'"; other.upload(data);')
        self.assertEqual(self.scan()["findings"], [])

    def test_disabled_uses_single_reader_not_business_config(self):
        self.put("src/store.py", "from minio import Minio\nclient.put_object(b, k, d)\n")
        self.put("src/application.yaml", "object_storage:\n  auto_create_bucket: false\n")
        self.assertEqual(self.scan()["findings"][0]["level"], "WARN")
        self.configure("false")
        self.assertEqual(self.scan()["findings"][0]["level"], "INFO")
        self.configure("perhaps")
        result = self.scan()
        self.assertEqual(result["policy"]["status"], "invalid")
        self.assertTrue(any(f["rule"] == "O1" and f["level"] == "WARN" for f in result["findings"]))
        with patch.object(config, "object_storage", return_value={"auto_create_bucket": False, "status": "ready", "error": None}) as reader:
            self.assertEqual(self.scan()["findings"][0]["level"], "INFO")
            reader.assert_called_once()

    def test_upstream_policy_read_path_and_secret_checks_are_consumed(self):
        self.put("src/Store.java", '''class Store { MinioClient client;
 void save() { client.makeBucket(args); client.setBucketPolicy(policy); client.putObject(args); }
 void read() { client.makeBucket(args); client.getObject(args); }
 void init() { try { client.makeBucket(args); } catch (Exception e) { log.error(secretKey); } }
}''')
        self.configure("false")
        result = self.scan()
        self.assertEqual({f["rule"] for f in result["findings"]},
                         {"SKILL:O2", "SKILL:O3", "SKILL:O4"})
        self.assertEqual({f["level"] for f in result["findings"]}, {"WARN"})
        self.assertTrue(all(f["source"] == "scan_object_storage_bucket.py" for f in result["findings"]))
        out = self.cli("check_object_storage.py", "--json", "--strict")
        self.assertEqual(out.returncode, 1, out.stderr)

    def test_missing_upstream_checker_is_incomplete_not_pass(self):
        import check_object_storage as checker
        self.put("src/store.py", "from minio import Minio\nclient.put_object(b,k,d)\n")
        with patch.object(checker, "_skill_checker", side_effect=OSError("missing checker")):
            result = self.scan()
        self.assertTrue(result["read_errors"])
        self.assertEqual(result['findings'], [])
        # 采集器缺失时扫描不完整，不能把零发现当通过。
        with patch.object(checker, '_skill_checker', side_effect=OSError('missing checker')):
            from contextlib import redirect_stdout
            import io
            with redirect_stdout(io.StringIO()):
                self.assertEqual(checker.main(['--root', str(self.root), '--json']), 2)

    def test_tests_vendor_and_symlinks_excluded(self):
        source = "from minio import Minio\nclient.put_object(b, k, d)\n"
        for rel in ("src/test_store.py", "src/tests/store.py", "src/vendor/store.py", ".aidp/skills/x/store.py"):
            self.put(rel, source)
        external = self.put("external/noise.py", source)
        (self.root / "src/link.py").symlink_to(external)
        self.assertEqual(self.scan()["findings"], [])


class DocumentAndCliTests(Fixture):
    def test_negative_statements_and_config_comments_warn(self):
        self.put("docs/deployment/guide.md", "应用不自动创建桶。\n桶必须提前手工创建。\n禁止自动建桶。\n")
        self.put("src/application.yaml", "# 对象存储不自动建桶\nbucket: private\n")
        self.put("src/app.properties", "storage.bucket=private # 桶需要预先创建\n")
        findings = self.scan()["findings"]
        self.assertEqual(len(findings), 5, findings)
        self.assertEqual({f["rule"] for f in findings}, {"O2"})
        self.assertEqual({f["level"] for f in findings}, {"WARN"})

    def test_user_source_or_explicit_disable_is_allowed(self):
        self.put("docs/guide.md", "不自动建桶。〔来源：用户确认 2026-12-03〕\n不自动建桶。〔来源：ADR-012〕\n")
        findings = self.scan()["findings"]
        self.assertEqual(len(findings), 1, findings)
        self.assertEqual(findings[0]["line"], 2)
        self.configure("false")
        self.assertEqual(self.scan()["findings"][0]["level"], "INFO")

    def test_source_marker_does_not_exempt_next_line(self):
        self.put("docs/guide.md", "用户确认见上文。〔来源：用户确认 2026-12-03〕\n系统不自动创建 bucket。\n")
        self.assertEqual(len(self.scan()["findings"]), 1)

    def test_user_source_on_other_sentence_does_not_exempt_claim(self):
        self.put("docs/guide.md", "用户选择私有权限。〔来源：用户确认 2026-12-03〕 系统不自动建桶。\n")
        self.assertEqual(len(self.scan()["findings"]), 1)

    def test_non_creation_wording_and_properties_comment(self):
        self.put("docs/guide.md", "对象存储 bucket 不自动创建。\n桶由运维预先创建。\n")
        self.put("src/app.properties", "! 不自动建桶\n")
        findings = self.scan()["findings"]
        self.assertEqual(len(findings), 3, findings)

    def test_fenced_examples_and_config_string_values_not_claims(self):
        self.put("docs/guide.md", "```text\n不自动建桶\n```\n~~~text\n不自动建桶\n~~~\n")
        self.put("src/application.yaml", 'message: "不自动建桶 # 桶必须提前手工创建"\n')
        self.assertEqual(self.scan()["findings"], [])

    def test_checker_cli_json_and_real_input_failure(self):
        self.put("src/store.py", "from minio import Minio\nclient.put_object(b, k, d)\n")
        out = self.cli("check_object_storage.py", "--json")
        self.assertEqual(out.returncode, 0, out.stderr)
        result = json.loads(out.stdout)
        self.assertEqual(result["warn"], 1)
        strict = self.cli("check_object_storage.py", "--json", "--strict")
        self.assertEqual(strict.returncode, 1, strict.stderr)
        failed = self.cli("check_object_storage.py", "--root", str(self.root / "missing"), "--json")
        self.assertEqual(failed.returncode, 2, failed.stderr)
        self.assertTrue(json.loads(failed.stdout)["read_errors"])

    def test_invalid_encoding_is_incomplete_scan_not_clean(self):
        self.put("src/store.py", "").write_bytes(b"\xff")
        result = self.scan()
        self.assertTrue(result["read_errors"])
        out = self.cli("check_object_storage.py", "--json")
        self.assertEqual(out.returncode, 2, out.stderr)

    def test_self_check_uses_registered_dual_probe(self):
        out = self.cli("check_object_storage.py", "--self-check", "--json")
        self.assertEqual(out.returncode, 0, out.stderr)
        result = json.loads(out.stdout)
        self.assertEqual(result["status"], "pass", result)
        import check_object_storage
        self.assertTrue(check_object_storage.self_check()["passed"])


class ReleaseIntegrationTests(Fixture):
    def test_release_report_obeys_switch_and_exposes_read_failures(self):
        import release_baseline_check as R
        self.put('src/store.py','from minio import Minio\nclient.put_object(b,k,d)\n')
        self.put('docs/storage.md','应用不自动建桶。\n')
        rep=R.Report();self.assertTrue(R.check_object_storage_policy(self.root,rep))
        self.assertEqual(len(rep.warns),2)
        self.configure('false');rep=R.Report()
        self.assertFalse(R.check_object_storage_policy(self.root,rep))
        self.assertEqual(len(rep.notes),2);self.assertEqual(rep.warns,[])
        (self.root/'src/store.py').write_bytes(b'\xff')
        rep=R.Report();R.check_object_storage_policy(self.root,rep)
        self.assertTrue(any('扫描不完整' in w['msg'] for w in rep.warns))

    def test_disabled_bucket_precondition_missing_source_is_info(self):
        import release_baseline_check as R
        self.put('docs/deployment/V1/README.md','| 资源 | 由谁创建 | 不存在时的后果 | 所需账号权限 | 来源 |\n| - | - | - | - | - |\n| 桶 | 部署前置 | 写失败 | 读写 |  |\n')
        rep=R.Report();R.check_external_resources(self.root/'docs/deployment/V1',rep,bucket_auto=False)
        self.assertEqual(rep.warns,[]);self.assertEqual(len(rep.notes),1)


if __name__ == "__main__":
    unittest.main()
