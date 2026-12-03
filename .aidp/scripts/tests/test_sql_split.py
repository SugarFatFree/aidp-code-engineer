#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""sql_split.py 回归：安全拆分 / PL/SQL 块与独占一行 `/` 检测 / 豁免标注 / 替换点统计。

关键对照：注释、字符串里的 `;` `/` `BEGIN` 不算语法（误报反例），真块必须识别（阳性）。
"""
import sys
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))
import sql_split as S  # noqa: E402


class SplitTest(unittest.TestCase):
    def test_semicolons_in_comments_and_strings_do_not_split(self):
        text = ("-- 说明; 含分号\n"
                "CREATE TABLE IF NOT EXISTS T (A VARCHAR(10) DEFAULT 'a;b'); /* x; y */\n"
                "INSERT INTO T VALUES ('it''s;ok');\n"
                'SELECT "a;b" FROM T;\n')
        stmts = S.split_statements(text)
        self.assertEqual(len(stmts), 3, stmts)
        self.assertEqual([s["start_line"] for s in stmts], [2, 3, 4])
        self.assertTrue(stmts[1]["text"].endswith("'it''s;ok')"))

    def test_trailing_statement_without_semicolon_is_kept_and_comment_only_tail_dropped(self):
        stmts = S.split_statements("SELECT 1;\nSELECT 2;\n-- 结尾注释;\nSELECT 3\n-- 尾\n")
        self.assertEqual([s["text"].split("\n")[0] for s in stmts], ["SELECT 1", "SELECT 2", "SELECT 3"])

    def test_q_quote_and_dollar_quote_hide_semicolons(self):
        stmts = S.split_statements("INSERT INTO T VALUES (q'[a;b]');\nSELECT $$x;y$$;\n")
        self.assertEqual(len(stmts), 2, stmts)

    def test_mask_keeps_length_and_newlines(self):
        text = "a -- c\n'x\ny' /* m\nn */ b"
        m = S.mask_sql(text)
        self.assertEqual(len(m), len(text))
        self.assertEqual(m.count("\n"), text.count("\n"))
        self.assertNotIn("c", m.replace("\n", ""))


class BlockTest(unittest.TestCase):
    DM_BLOCK = ("DECLARE\n  v INT;\nBEGIN\n  SELECT COUNT(*) INTO v FROM USER_TABLES WHERE TABLE_NAME = 'T';\n"
                "  IF v = 0 THEN\n    EXECUTE IMMEDIATE 'CREATE TABLE T (ID INT)';\n  END IF;\nEND;\n/\n")

    def test_anonymous_ddl_block_and_its_slash_are_one_block_not_stray(self):
        r = S.find_blocks(self.DM_BLOCK)
        self.assertEqual(len(r["anon"]), 1, r)
        self.assertTrue(r["anon"][0]["ddl"], r)
        self.assertEqual(r["stray_slashes"], [], r)

    def test_stray_slash_is_reported(self):
        r = S.find_blocks("SELECT 1;\n/\nSELECT 2;\n")
        self.assertEqual(r["stray_slashes"], [2], r)
        self.assertEqual((r["anon"], r["objects"]), ([], []))

    def test_begin_in_comment_string_identifier_and_transaction_are_not_blocks(self):
        text = ("-- BEGIN 说明\n/* DECLARE x */\nINSERT INTO T VALUES ('BEGIN');\n"
                "BEGIN;\nSELECT 1;\nCOMMIT;\nSELECT 'a' || '/' FROM DUAL;\n"
                "-- /\n/* \n/\n*/\n")
        r = S.find_blocks(text)
        self.assertEqual(r, {"anon": [], "objects": [], "stray_slashes": []})

    def test_division_slash_inside_statement_is_not_a_block_terminator(self):
        r = S.find_blocks("SELECT A\n/\nB FROM T;\n")      # 换行拆开的除号：保守起见仍按独占一行报，避免漏报
        self.assertEqual(r["stray_slashes"], [2])
        r = S.find_blocks("SELECT A / B FROM T;\n")
        self.assertEqual(r["stray_slashes"], [])

    def test_trigger_object_is_recognised_with_its_slash(self):
        text = ("CREATE OR REPLACE TRIGGER TRG BEFORE INSERT ON T FOR EACH ROW\nBEGIN\n  :NEW.A := 1;\nEND;\n/\n"
                "SELECT 1;\n")
        r = S.find_blocks(text)
        self.assertEqual([o["kind"] for o in r["objects"]], ["TRIGGER"], r)
        self.assertEqual((r["anon"], r["stray_slashes"]), ([], []), r)

    def test_non_ddl_anonymous_block_is_not_marked_ddl(self):
        r = S.find_blocks("BEGIN\n  UPDATE T SET A = 1;\nEND;\n/\n")
        self.assertEqual(len(r["anon"]), 1)
        self.assertFalse(r["anon"][0]["ddl"], r)


class ExemptionAndCountTest(unittest.TestCase):
    def test_exemption_only_counts_inside_a_comment_and_needs_a_reason(self):
        self.assertEqual(S.exemption_reason("-- sql-plain-exempt: 审计触发器必须用块\nSELECT 1;"), "审计触发器必须用块")
        self.assertIsNone(S.exemption_reason("SELECT 'sql-plain-exempt: 理由理由';"))
        self.assertIsNone(S.exemption_reason("-- sql-plain-exempt:\nSELECT 1;"))

    def test_statement_kind(self):
        k = lambda t: S.statement_kind(S.strip_comments(t))
        self.assertEqual(k('ALTER TABLE "T" DROP CONSTRAINT C1'), "drop_constraint")
        self.assertEqual(k("ALTER TABLE T DROP CONSTRAINT IF EXISTS C1"), "drop_constraint_if_exists")
        self.assertEqual(k("ALTER TABLE T ADD CONSTRAINT C2 UNIQUE (A)"), "add_constraint")
        self.assertEqual(k("UPDATE T SET A = 1 WHERE NOT EXISTS (SELECT 1 FROM T WHERE B = 2)"), "guarded_update")
        self.assertEqual(k("UPDATE T SET A = 1"), "dml")
        self.assertEqual(k("CREATE TABLE IF NOT EXISTS T (A INT)"), "ddl_or_other")

    def test_replacement_count_is_computed_from_listed_literals_in_code_only(self):
        text = ("-- 其他环境须替换共 3 处\n-- 替换项：'agtos-lingo', http://old.example\n"
                "UPDATE T SET P = 'agtos-lingo' WHERE Q = 'agtos-lingo'; -- agtos-lingo 的注释出现不计\n"
                "INSERT INTO C VALUES ('http://old.example/x');\n")
        r = S.count_replacements(text)
        self.assertEqual(r["declared"], 3)
        self.assertEqual(r["items"], ["agtos-lingo", "http://old.example"])
        self.assertEqual(r["actual"], 3, r)

    def test_no_items_means_no_actual(self):
        r = S.count_replacements("-- 其他环境须替换共 7 处\nSELECT 1;\n")
        self.assertEqual((r["declared"], r["actual"]), (7, None))
        self.assertEqual(S.count_replacements("SELECT 1;")["declared"], None)


if __name__ == "__main__":
    unittest.main()
