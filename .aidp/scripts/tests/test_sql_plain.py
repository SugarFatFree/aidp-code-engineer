#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""部署 SQL 只用普通 SQL（约定 37.3-11 / 37.3-12）：release_baseline_check 第 19 项「普通SQL」回归。

· A1 PL/SQL 匿名块 / 独占一行 `/` → ERROR；块内做 DDL 幂等不可豁免；存储过程 / 触发器须显式豁免（降 INFO）；
  注释与字符串里的 BEGIN / `/` 不误报。
· A2 无法幂等的语句（DROP / ADD CONSTRAINT）须在脚本末尾并注明「重复执行报不存在可忽略」（WARN）；
  DM8 下游实测不可用的 `DROP CONSTRAINT IF EXISTS` → ERROR（仅达梦方言）。
· A3 带 NOT EXISTS 保护的 UPDATE：脚本头须写明「冲突时不会报错，必须先看核对结果」（WARN）；不使用 RAISE_APPLICATION_ERROR。
· A5 「其他环境须替换共 N 处」由脚本按「替换项」统计，不一致 ERROR、没列替换项 WARN。
"""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from test_release_baseline_policy import build_root, run_check, by  # noqa: E402

BLOCK = ("DECLARE\n  v INT;\nBEGIN\n  SELECT COUNT(*) INTO v FROM USER_TABLES WHERE TABLE_NAME = 'T_X';\n"
         "  IF v = 0 THEN\n    EXECUTE IMMEDIATE 'CREATE TABLE T_X (ID INT)';\n  END IF;\nEND;\n/\n")
TRIGGER = ("CREATE OR REPLACE TRIGGER TRG_AUDIT BEFORE INSERT ON T_DEMO FOR EACH ROW\nBEGIN\n  :NEW.ID := 1;\nEND;\n/\n")


class PlainSqlBase(unittest.TestCase):
    def make(self, name, sql, track="增量", dialect=None):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = build_root(tmp.name, visibility="public")
        if dialect:
            (root / "memory/aidp-config.yaml").write_text(
                "project:\n  name: demo\n  visibility: public\n  sql_dialect: %s\n" % dialect, encoding="utf-8")
        d = root / "docs/deployment/V0.1.0/sql" / track
        d.mkdir(parents=True, exist_ok=True)
        (d / name).write_text(sql, encoding="utf-8")
        return run_check(root, "V0.1.0")

    def errs(self, out):
        return by(out, "errors", "普通SQL")

    def warns(self, out):
        return by(out, "warns", "普通SQL")


class BlockAndSlashTest(PlainSqlBase):
    def test_ddl_idempotency_block_is_error_and_cannot_be_exempted(self):
        out = self.make("02_块.sql", "-- sql-plain-exempt: 我想用块\n" + BLOCK)
        errs = self.errs(out)
        self.assertTrue(errs and "不可豁免" in errs[0] and "02_块.sql" in errs[0], errs)

    def test_stray_slash_is_error(self):
        errs = self.errs(self.make("02_斜杠.sql", "SELECT 1;\n/\nSELECT 2;\n"))
        self.assertTrue(errs and "独占一行的 `/`" in errs[0], errs)

    def test_comments_and_strings_with_begin_and_slash_do_not_trigger(self):
        sql = ("-- BEGIN 之前先备份 /\n/* DECLARE\n/\n*/\nINSERT INTO T_DEMO VALUES ('BEGIN');\nSELECT 'a' || '/' FROM T_DEMO;\n"
               "BEGIN;\nCOMMIT;\n")
        self.assertEqual(self.errs(self.make("02_ok.sql", sql)), [])

    def test_trigger_needs_explicit_exemption_with_reason_and_is_then_listed_as_info(self):
        errs = self.errs(self.make("03_触发器.sql", TRIGGER))
        self.assertTrue(errs and "sql-plain-exempt" in errs[0], errs)
        out = self.make("03_触发器.sql", "-- sql-plain-exempt: 审计触发器只能用块，由 DBA 在命令行执行\n" + TRIGGER)
        self.assertEqual(self.errs(out), [])
        notes = by(out, "notes", "普通SQL")
        self.assertTrue(notes and "审计触发器只能用块" in notes[0], notes)

    def test_full_track_is_scanned_too_and_old_dameng_block_form_fails(self):
        out = self.make("01_建表.sql", BLOCK, track="全量", dialect="dameng")
        self.assertTrue(self.errs(out), out)
        self.assertTrue([m for m in by(out, "warns", "SQL 环境绑定物") if "幂等" in m], out["warns"])


class IrrepeatableAndGuardedTest(PlainSqlBase):
    def test_non_idempotent_statements_at_tail_with_ignorable_comment_pass(self):
        sql = ("ALTER TABLE T_DEMO ADD COLUMN IF NOT EXISTS X INT;\n"
               "-- 以下语句无法幂等：重复执行报约束不存在，可忽略\nALTER TABLE T_DEMO DROP CONSTRAINT UQ_OLD;\n")
        out = self.make("04_改.sql", sql)
        self.assertEqual((self.errs(out), self.warns(out)), ([], []))

    def test_non_idempotent_without_ignorable_comment_or_not_at_tail_warns(self):
        w = self.warns(self.make("04_改.sql", "ALTER TABLE T_DEMO DROP CONSTRAINT UQ_OLD;\n"))
        self.assertTrue(w and "可忽略" in w[0], w)
        sql = ("-- 重复执行报不存在可忽略\nALTER TABLE T_DEMO DROP CONSTRAINT UQ_OLD;\n"
               "ALTER TABLE T_DEMO ADD COLUMN IF NOT EXISTS X INT;\n")
        w = self.warns(self.make("04_改.sql", sql))
        self.assertTrue(w and "放脚本末尾" in w[0], w)

    def test_drop_constraint_if_exists_is_error_only_for_dameng(self):
        sql = "ALTER TABLE T_DEMO DROP CONSTRAINT IF EXISTS UQ_OLD;\n"
        errs = self.errs(self.make("04_改.sql", sql, dialect="dm8"))
        self.assertTrue(errs and "DM8 下游实测语法错误" in errs[0], errs)
        self.assertEqual(self.errs(self.make("04_改.sql", sql, dialect="postgresql")), [])

    def test_guarded_update_requires_header_declaring_no_error_on_conflict(self):
        upd = ("UPDATE T_DEMO SET CODE = 'B' WHERE CODE = 'A' AND NOT EXISTS (SELECT 1 FROM T_DEMO WHERE CODE = 'B');\n")
        w = self.warns(self.make("05_改码.sql", upd))
        self.assertTrue(w and "冲突时不会报错" in w[0], w)
        hdr = "-- 冲突时不会报错：必须先看上面核对查询的结果（应返回 0 行）\nSELECT CODE FROM T_DEMO WHERE CODE = 'B';\n"
        self.assertEqual(self.warns(self.make("05_改码.sql", hdr + upd)), [])

    def test_raise_application_error_is_inside_a_block_and_therefore_error(self):
        sql = "BEGIN\n  RAISE_APPLICATION_ERROR(-20001, 'conflict');\nEND;\n/\n"
        self.assertTrue(self.errs(self.make("05_校验.sql", sql)))


class SkillDialectRoutingTest(unittest.TestCase):
    def test_aggregate_routes_same_dialect_in_serial_and_parallel(self):
        import importlib.util
        folder = HERE.parent.parent / 'skills/dev-logic-architect/scripts'
        spec = importlib.util.spec_from_file_location('qr_checks', folder / 'run_qr_checks.py')
        collector = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(collector)
        checks = (('check_sql_identifiers.py', (), False),
                  ('check_sql_script_portability.py', (), False))
        with tempfile.TemporaryDirectory() as td:
            design = Path(td)
            (design / 'design.md').write_text(
                '```sql\nALTER TABLE T_DEMO DROP CONSTRAINT IF EXISTS UQ_OLD;\n```\n', encoding='utf-8')
            for dialect in (*collector.DB_CHOICES, None):
                for workers in (1, 4):
                    with self.subTest(dialect=dialect, workers=workers):
                        rows = collector.collect(folder, design, checks=checks, db=dialect, workers=workers)
                        identifiers, portability = rows
                        self.assertEqual(identifiers['returncode'], 0, identifiers)
                        command = identifiers['command']
                        self.assertEqual('--db' in command, dialect == 'dameng', command)
                        if dialect == 'dameng':
                            self.assertEqual(command[command.index('--db') + 1], 'dameng')
                        self.assertEqual(portability['returncode'], 0 if dialect == 'postgresql' else 1,
                                         portability)
                        self.assertEqual(portability['parsed']['db'], dialect)
                        self.assertFalse(portability['incomplete'], portability)

    def test_portability_dialect_reaches_real_skill_without_widening_identifier_cli(self):
        scripts = HERE.parent
        checker = scripts.parent / "skills/dev-logic-architect/scripts/check_sql_script_portability.py"
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "memory").mkdir()
            design = root / "design.md"
            design.write_text("```sql\nALTER TABLE T_DEMO DROP CONSTRAINT IF EXISTS UQ_OLD;\n```\n", encoding="utf-8")
            for raw, expected, rc in (("PostgreSQL 16", "postgresql", 0), ("pg", "postgresql", 0),
                                      ("DM8", "dameng", 1), ("mysql", "mysql", 1),
                                      ("Oracle 19c", "oracle", 1), ("sqlserver", "sqlserver", 1),
                                      ("SQL Server 2022", "sqlserver", 1), ("mssql", "sqlserver", 1),
                                      ("sqlite", "", 1)):
                with self.subTest(raw=raw):
                    (root / "memory/aidp-config.yaml").write_text(
                        f"project:\n  sql_dialect: {raw}\n", encoding="utf-8")
                    command = [sys.executable, "-B", str(scripts / "aidp_config.py"),
                               "--root", tmp, "sql-db-flag"]
                    routed = subprocess.run(command + ["--consumer", "portability"],
                                            capture_output=True, text=True, timeout=10)
                    self.assertEqual(routed.returncode, 0, routed.stderr)
                    self.assertEqual(routed.stdout.strip(), expected)
                    legacy = subprocess.run(command, capture_output=True, text=True, timeout=10)
                    self.assertEqual(legacy.stdout.strip(), "dameng" if raw == "DM8" else "")
                    args = ["--db", expected] if expected else []
                    result = subprocess.run([sys.executable, "-B", str(checker), str(design),
                                             "--json", *args], capture_output=True, text=True, timeout=10)
                    self.assertEqual(result.returncode, rc, result.stdout + result.stderr)
                    self.assertEqual(json.loads(result.stdout)["db"], expected or None)


class ReplacementCountTest(PlainSqlBase):
    BODY = ("UPDATE T_DEMO SET P = 'agtos-lingo' WHERE Q = 'agtos-lingo';\nINSERT INTO T_DEMO VALUES ('agtos-lingo');\n")

    def test_declared_count_must_equal_script_count(self):
        sql = "-- 其他环境须替换共 2 处\n-- 替换项：'agtos-lingo'\n" + self.BODY
        errs = self.errs(self.make("06_值.sql", sql))
        self.assertTrue(errs and "实际 3 处" in errs[0] and "声明" in errs[0], errs)
        ok = "-- 其他环境须替换共 3 处\n-- 替换项：'agtos-lingo'\n" + self.BODY
        self.assertEqual(self.errs(self.make("06_值.sql", ok)), [])

    def test_declared_count_without_items_warns(self):
        w = self.warns(self.make("06_值.sql", "-- 其他环境须替换共 7 处\n" + self.BODY))
        self.assertTrue(w and "替换项" in w[0], w)


if __name__ == "__main__":
    unittest.main()
