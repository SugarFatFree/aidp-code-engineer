#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""sprint-selftest 补充模式（--supplement）正向消费者链路 + fresh 基线不被覆盖的定向测试。

真实执行 step-1-2.md 中的两段 bash 块（fresh 主归一块 / 补充模式归一块），不复述实现：
  fresh 基线落盘 → 补充轮真实新增增量文件 → 平铺续编（NN 递增）→ 索引仅追加登记 → parse-handoff 同档通过；
  既有 00/01/02 字节级不变；无基线 / 无增量 / 并发双候选 / 旧产物 均拒绝且不动任何文件。
"""
import hashlib
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
STEP = REPO / ".aidp/flows/sprint-selftest/step-1-2.md"
QO = REPO / ".aidp/skills/dev-manual-testcase/scripts/qr_orchestration.py"
VERSION = "V1.2.3"


def _blocks():
    text = STEP.read_text(encoding="utf-8")
    fences = re.findall(r"```(?:bash|sh)\n(.*?)\n```", text, re.S)
    fresh = next(f for f in fences if "selftest_move() {" in f and "DST_DIR=" in f and "补充模式归一块" not in f)
    supp = next(f for f in fences if "[补充模式归一块]" in f)
    render = lambda code: code.replace("{version}", VERSION).replace("{{AIDP_HOME}}", str(REPO / ".aidp"))
    return render(fresh), render(supp)


class SelftestSupplementChain(unittest.TestCase):
    def setUp(self):
        self.fresh, self.supp = _blocks()
        self.root = Path(tempfile.mkdtemp(prefix="aidp-selftest-supp-"))
        self.addCleanup(shutil.rmtree, self.root, True)
        self.env = dict(os.environ)
        self.version_dir = self.root / "docs/testing" / VERSION
        self.dst = self.version_dir / "研发自测"
        self.level_file = self.root / f"memory/.aidp/selftest-qr-{VERSION}.level"
        self.level_file.parent.mkdir(parents=True, exist_ok=True)
        self.level_file.write_text("scripts\n", encoding="utf-8")   # step-1-1 落盘的有效档位

    # ---------- helpers ----------
    def anchor(self, age=None):
        """调用前时间锚。age=None：真实落锚（内核 mtime，同真实 touch）后等待，保证随后产物严格更晚；
        age=N：人为置为 N 秒前，用于模拟「早于本次调用的旧产物」。"""
        path = self.root / f"memory/.aidp/selftest-run-{VERSION}.start"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("", encoding="utf-8")
        if age is None:
            time.sleep(0.05)
        else:
            t = time.time() - age
            os.utime(path, (t, t))

    def produce(self, sub, files):
        d = self.version_dir / sub
        d.mkdir(parents=True, exist_ok=True)
        for name, body in files.items():
            (d / name).write_text(body, encoding="utf-8")
        return d

    def handoff(self, index):
        gen = subprocess.run([sys.executable, str(QO), "handoff", "--qr-level", "scripts", "--write", str(index)],
                             capture_output=True, text=True, timeout=60)
        self.assertEqual(gen.returncode, 0, gen.stdout + gen.stderr)

    def run_block(self, code):
        return subprocess.run(["bash", "-c", code], cwd=str(self.root), capture_output=True, text=True,
                              env=self.env, timeout=120)

    def digests(self):
        return {str(p.relative_to(self.dst)): hashlib.sha256(p.read_bytes()).hexdigest()
                for p in sorted(self.dst.glob("*.md"))}

    def parse_handoff(self):
        return subprocess.run([sys.executable, str(QO), "parse-handoff", str(self.dst / "00_索引.md"),
                               "--expect-level", "scripts"], capture_output=True, text=True, timeout=60)

    def build_fresh(self):
        self.anchor(age=60)
        product = self.produce("demo-proj", {
            "01_研发自测方案.md": "# 方案 基线\n", "02_全量自测用例.md": "# 用例 基线\n", "00_索引.md": "# 索引 基线\n"})
        self.handoff(product / "00_索引.md")
        done = self.run_block(self.fresh)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(sorted(p.name for p in self.dst.glob("*.md")),
                         ["00_索引.md", "01_研发自测方案.md", "02_全量自测用例.md"])
        return self.digests()

    # ---------- positive chain ----------
    def test_fresh_baseline_then_supplement_rounds_append_only_and_validate(self):
        base = self.build_fresh()
        index_before = (self.dst / "00_索引.md").read_text(encoding="utf-8")

        # 补充轮 1：SKILL 只产出增量（+ 同时附带 SKILL 自己的索引/方案副本，不得覆盖基线）
        self.anchor(age=10)
        self.produce("supp-proj", {"02_增量自测用例.md": "# 增量 用例 A\n", "00_索引.md": "# SKILL 副本索引\n",
                                   "01_研发自测方案.md": "# SKILL 副本方案\n"})
        r1 = self.run_block(self.supp)
        self.assertEqual(r1.returncode, 0, r1.stdout + r1.stderr)
        self.assertTrue((self.dst / "03_增量自测用例.md").is_file(), "增量平铺续编为 03_（现存最大 02 + 1）")
        self.assertEqual((self.dst / "03_增量自测用例.md").read_text(encoding="utf-8"), "# 增量 用例 A\n")
        now = self.digests()
        self.assertEqual(now["01_研发自测方案.md"], base["01_研发自测方案.md"], "方案字节不变")
        self.assertEqual(now["02_全量自测用例.md"], base["02_全量自测用例.md"], "基线用例字节不变")
        index_after = (self.dst / "00_索引.md").read_text(encoding="utf-8")
        self.assertTrue(index_after.startswith(index_before), "索引只追加，不改已有行与交付块")
        self.assertIn("补充增量：03_增量自测用例.md", index_after)
        self.assertNotIn("# SKILL 副本方案", (self.dst / "01_研发自测方案.md").read_text(encoding="utf-8"))
        self.assertEqual(self.parse_handoff().returncode, 0, "补充后索引仍由 parse-handoff 同档通过")

        # 补充轮 2：序号继续递增，已有 03 不被覆盖；本轮锚晚于轮 1 的 SKILL 残留（残留不属于本轮）
        self.anchor()
        self.produce("supp-proj-2", {"02_增量二.md": "# 增量 用例 B\n"})
        r2 = self.run_block(self.supp)
        self.assertEqual(r2.returncode, 0, r2.stdout + r2.stderr)
        self.assertEqual((self.dst / "04_增量二.md").read_text(encoding="utf-8"), "# 增量 用例 B\n")
        self.assertEqual((self.dst / "03_增量自测用例.md").read_text(encoding="utf-8"), "# 增量 用例 A\n")
        self.assertEqual(self.parse_handoff().returncode, 0)
        self.assertEqual(self.digests()["02_全量自测用例.md"], base["02_全量自测用例.md"])

    # ---------- negatives: nothing may move ----------
    def test_supplement_refuses_without_fresh_baseline_and_moves_nothing(self):
        self.anchor(age=60)
        self.produce("supp-proj", {"02_增量自测用例.md": "# 增量\n"})
        r = self.run_block(self.supp)
        self.assertNotEqual(r.returncode, 0)
        self.assertFalse(self.dst.exists(), "无 fresh 基线时不得凭空建研发自测目录")
        self.assertTrue((self.version_dir / "supp-proj" / "02_增量自测用例.md").is_file())

    def test_supplement_refuses_when_no_increment_or_concurrent_candidates(self):
        base = self.build_fresh()
        self.anchor(age=10)
        self.produce("only-index", {"00_索引.md": "# 仅索引\n", "01_研发自测方案.md": "# 仅方案\n"})
        r = self.run_block(self.supp)
        self.assertNotEqual(r.returncode, 0, "无增量用例文件必须拒绝")
        self.assertEqual(self.digests(), base, "拒绝后基线与索引字节完全不变")
        shutil.rmtree(self.version_dir / "only-index")
        self.anchor(age=10)
        self.produce("conc-a", {"02_增量A.md": "a\n"})
        self.produce("conc-b", {"02_增量B.md": "b\n"})
        r = self.run_block(self.supp)
        self.assertNotEqual(r.returncode, 0, "同版本并发双候选硬停")
        self.assertEqual(self.digests(), base)
        self.assertTrue((self.version_dir / "conc-a" / "02_增量A.md").is_file())

    def test_supplement_refuses_without_or_with_invalid_qr_level(self):
        base = self.build_fresh()
        self.anchor()
        self.produce("supp-q", {"02_增量Q.md": "q\n"})
        self.level_file.unlink()
        r = self.run_block(self.supp)
        self.assertNotEqual(r.returncode, 0, "缺档位文件必须拒绝")
        self.level_file.write_text("bogus\n", encoding="utf-8")
        self.assertNotEqual(self.run_block(self.supp).returncode, 0, "非法档位必须拒绝")
        self.assertEqual(self.digests(), base)
        self.assertTrue((self.version_dir / "supp-q" / "02_增量Q.md").is_file())

    def test_supplement_ignores_product_older_than_anchor(self):
        base = self.build_fresh()
        self.produce("stale", {"02_旧增量.md": "旧\n"})     # 产物早于本次锚：不属于本次调用
        self.anchor()
        r = self.run_block(self.supp)
        self.assertNotEqual(r.returncode, 0)
        self.assertEqual(self.digests(), base)
        self.assertTrue((self.version_dir / "stale" / "02_旧增量.md").is_file())


if __name__ == "__main__":
    unittest.main()
