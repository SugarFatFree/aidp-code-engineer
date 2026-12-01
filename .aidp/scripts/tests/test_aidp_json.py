#!/usr/bin/env python3
"""aidp_json.py：取值语义、缺字段退出码，以及命令/流程里不再新增手写单字段取值。"""
import re
import subprocess
import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
TOOL = REPO / ".aidp/scripts/aidp_json.py"
# 单字段取值的手写形态：python3 -c '…json.load(sys.stdin)["k"] / .get("k")…' 且只有一个 print。
HAND_ROLLED = re.compile(
    r"""python3 -c (['"])import json,sys; ?print\(.{0,40}json\.loads?\("""
    r"""(?:sys\.stdin|open\(sys\.argv\[1\][^)]*\)(?:\.readlines\(\)\[-1\])?)\)(?:\[|\.get\()""")


def get(payload, *args):
    proc = subprocess.run([sys.executable, str(TOOL), "get", *args], input=payload, capture_output=True, text=True)
    return proc.returncode, proc.stdout.strip(), proc.stderr.strip()


class AidpJsonTests(unittest.TestCase):
    def test_plain_value_and_nested_path(self):
        self.assertEqual(get('{"a":"x"}', "a"), (0, "x", ""))
        self.assertEqual(get('{"slot":{"slot_id":"s1"}}', "slot.slot_id")[:2], (0, "s1"))
        self.assertEqual(get('{"open":["Sprint-3"]}', "open.0")[:2], (0, "Sprint-3"))

    def test_missing_field_fails_closed_unless_default_given(self):
        for payload in ("{}", '{"a":null}'):
            code, out, err = get(payload, "a")
            self.assertEqual((code, out), (2, ""))
            self.assertIn("aidp_json:", err)
        self.assertEqual(get("{}", "a", "--default", "")[:2], (0, ""))
        self.assertEqual(get('{"a":null}', "a", "--default", "none")[:2], (0, "none"))

    def test_invalid_json_is_an_input_error_not_a_traceback(self):
        code, out, err = get("not json", "a")
        self.assertEqual((code, out), (2, ""))
        self.assertNotIn("Traceback", err)

    def test_shapes(self):
        self.assertEqual(get('{"u":true}', "u", "--lower")[:2], (0, "true"))
        self.assertEqual(get('{"u":true}', "u", "--flag")[:2], (0, "1"))
        self.assertEqual(get('{"u":"yes"}', "u", "--flag")[:2], (0, "0"))  # 恰为 true 才算
        self.assertEqual(get("{}", "u", "--flag")[:2], (0, "0"))
        self.assertEqual(get('{"acts":["push","deploy"]}', "acts", "--contains", "push")[:2], (0, "1"))
        self.assertEqual(get('{"acts":["push"]}', "acts", "--contains", "live-tests")[:2], (0, "0"))
        self.assertEqual(get('{"acts":3}', "acts", "--contains", "x")[0], 2)
        self.assertEqual(get('{"h":[1,2]}', "h", "--len", "--default", "0")[:2], (0, "2"))
        self.assertEqual(get("{}", "h", "--len", "--default", "0")[:2], (0, "0"))
        self.assertEqual(get('{"t":["a","b"]}', "t", "--join", " ")[:2], (0, "a b"))
        self.assertEqual(get("{}", "t", "--join", " ", "--default", "")[:2], (0, ""))

    def test_jsonl_last_line_and_strict_int(self):
        self.assertEqual(get('{"run_ids":["a"]}\n{"run_ids":["b","c"]}\n\n', "run_ids", "--last-line", "--join", " ")[:2], (0, "b c"))
        self.assertEqual(get("\n", "x", "--last-line")[0], 2)
        self.assertEqual(get('{"c":true}', "c", "--as-int")[:2], (0, "1"))
        self.assertEqual(get('{"c":0}', "c", "--as-int")[:2], (0, "0"))
        for payload in ("{}", '{"c":"yes"}', '{"c":null}'):
            self.assertEqual(get(payload, "c", "--as-int")[0], 2, payload)  # 缺字段/非布尔不得当作 0

    def test_commands_and_flows_do_not_hand_roll_single_field_lookups(self):
        offenders = []
        for base in (REPO / ".aidp/commands", REPO / ".aidp/flows"):
            for path in sorted(base.rglob("*.md")):
                for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
                    if HAND_ROLLED.search(line):
                        offenders.append(f"{path.relative_to(REPO)}:{number}")
        self.assertEqual(offenders, [], "单字段取值请用 aidp_json.py get（缺字段退出码 2、不静默打印 None）")


    def test_no_here_string_consumer_that_the_entry_guard_cannot_prove(self):
        """入口护栏的静态分析不认 `aidp_json.py ... <<< 变量`（here-string 消费方须是已知只读 stdin 的工具），改用管道。"""
        offenders = []
        for base in (REPO / ".aidp/commands", REPO / ".aidp/flows"):
            for path in sorted(base.rglob("*.md")):
                for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
                    if re.search(r"aidp_json\.py get [^|)]*<<<", line):
                        offenders.append(f"{path.relative_to(REPO)}:{number}")
        self.assertEqual(offenders, [], "改成 printf '%s' \"$VAR\" | python3 …/aidp_json.py get …")


if __name__ == "__main__":
    unittest.main()
