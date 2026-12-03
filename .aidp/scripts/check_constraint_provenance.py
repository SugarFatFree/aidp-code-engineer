#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""check_constraint_provenance.py — 约束 / 「会自动做某事」类陈述的来源标记检查（约定 17 同族：写下的断言要有出处）。

## 为什么需要

逆向生成（`/sprint-init*`、`/version --reverse`）只能看见**代码当前的样子**。代码里没有自动建桶，
文档就写成「桶必须提前手工创建，禁止自动建桶」——「现状」被悄悄升级成了「约束」，
再被写进《架构约束》和 ADR，之后的开发者照着它拒绝实现自动建桶（下游真实回流）。

三类陈述必须分开写：

  · **现状**：代码当前不做 X（「当前未实现自动建桶」）——逆向生成**只能写这一类**；
  · **约束**：规范要求不得做 X——须带来源标记 `〔来源：规范 约定 35〕`；
  · **决策**：经用户确认的取舍——须同时带 `〔来源：用户确认 2026-12-03〕` 与 `〔来源：ADR-012〕`。

任何「禁止 / 不得 / 严禁 / 不允许 / 必须不」类否定式约束句，没有来源标记一律降级为「当前未实现」，
**不得进入《架构约束》和 ADR**。

另一类（B4）：凡文档声称「应用会自动做某事 / 不会自动做某事」，必须有**代码或测试依据**写进来源标记
`〔来源：代码 path/File.java:120〕` / `〔来源：测试 path/FooTest.java〕`。

## 来源标记写法（可机检、行内）

    〔来源：用户确认 2026-12-03〕        〔来源：ADR-012〕        〔来源：规范 约定 35〕
    〔来源：代码 code/backend/.../StorageService.java:88〕        〔来源：测试 code/backend/.../StorageServiceTest.java〕

## 判据（保守，宁漏勿误）

扫描面：`docs/architecture/*.md`（不含 README）、`memory/systemPatterns.md` 与 `docs/design/**.md` 里 ADR / 架构决策标题下的段落；
B4 另扫 `docs/deployment/**.md`。只报 WARN，退出码恒 0（`--strict` 才让有发现时退出 1）。
不扫：代码围栏、`>` 引用说明、表格分隔行、模板「示例：」到下一个标题之间的示例条目、已带来源标记的句子。

用法：

    python3 AIDP_HOME/scripts/check_constraint_provenance.py [--root .] [--json] [--strict]
    python3 AIDP_HOME/scripts/check_constraint_provenance.py --self-check
"""
import sys as _aidp_sys
from pathlib import Path as _AidpPath
_aidp_scripts = str(_AidpPath(__file__).resolve().parent)
if _aidp_scripts not in _aidp_sys.path:
    _aidp_sys.path.insert(0, _aidp_scripts)
import argparse
import json
import os
import re
import sys
from pathlib import Path

SOURCE_RE = re.compile(
    r"〔来源[:：]\s*(?:用户确认\s*\d{4}-\d{2}-\d{2}|规范\s*[^〕<>]+)[^〕]*〕")
EVIDENCE_RE = re.compile(r"〔来源[:：]\s*(?:代码|测试)\s*\S+[^〕]*〕")
NEG_RE = re.compile(r"禁止|不得|严禁|不允许|必须不|绝不|⛔")
CLAIM_RE = re.compile(r"(?:应用|系统|服务|后端|程序|平台)[^。\n，,；;]{0,10}(?:会|将|能够?)自动(?:创建|建|初始化|注册|补建|刷新|清理|回滚|重试|执行)"
                      r"|(?:应用|系统|服务|后端|程序|平台)[^。\n，,；;]{0,6}不会自动|不自动(?:创建|建)")
ADR_HEAD_RE = re.compile(r"^(#{1,6})\s+.*(?:ADR|架构决策)", re.I)
HEAD_RE = re.compile(r"^(#{1,6})\s+")
EXAMPLE_RE = re.compile(r"示例\s*[:：]")


def _md_files(root, rels):
    out = []
    for rel in rels:
        p = Path(root) / rel
        if p.is_file():
            out.append(p)
        elif p.is_dir():
            out += sorted(p.rglob("*.md"))
    return out


def _statements(path, adr_only):
    """→ [(行号, 行文本)]：可能承载断言的行（跳过围栏 / 引用 / 示例块；adr_only 时只取 ADR 标题下的段落）。"""
    try:
        lines = path.read_text(encoding="utf-8", errors="ignore").splitlines()
    except OSError:
        return []
    out, fence, example, adr_level = [], False, False, None
    for no, line in enumerate(lines, 1):
        s = line.strip()
        if s.startswith("```"):
            fence = not fence
            continue
        if fence:
            continue
        head = HEAD_RE.match(s)
        if head:
            example = False
            level = len(head.group(1))
            if adr_level is not None and level <= adr_level:
                adr_level = None
            if ADR_HEAD_RE.match(s):
                adr_level = level
            continue
        if s == "---":
            example = False
            continue
        if EXAMPLE_RE.search(s):
            example = True
            continue
        if example or not s or s.startswith(">") or re.fullmatch(r"[|\s:\-]+", s):
            continue
        if adr_only and adr_level is None:
            continue
        out.append((no, s))
    return out


def scan(root):
    """→ [{"kind": "constraint"|"claim", "file", "line", "text"}]。"""
    root = Path(root)
    findings = []
    arch = _md_files(root, ["docs/architecture"])
    arch = [p for p in arch if p.name.lower() != "readme.md"]
    adr = _md_files(root, ["memory/systemPatterns.md", "docs/design"])
    dep = _md_files(root, ["docs/deployment"])
    seen = set()
    for paths, adr_only, claims_too in ((arch, False, True), (adr, False, True), (dep, False, True)):
        for p in paths:
            rel = p.relative_to(root).as_posix()
            adr_lines={no for no, _ in _statements(p, True)}
            for no, text in _statements(p, adr_only):
                if (rel, no) in seen:
                    continue
                seen.add((rel, no))
                in_dep = rel.startswith("docs/deployment/")
                normative = p in arch or no in adr_lines
                if NEG_RE.search(text) and normative and not SOURCE_RE.search(text):
                    findings.append({"kind": "constraint", "file": rel, "line": no, "text": text[:120]})
                elif claims_too and CLAIM_RE.search(text) and not EVIDENCE_RE.search(text):
                    findings.append({"kind": "claim", "file": rel, "line": no, "text": text[:120]})
    return findings


def main(argv=None):
    ap = argparse.ArgumentParser(description="约束 / 自动行为声称的来源标记检查（WARN）")
    ap.add_argument("--root", default=".")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--strict", action="store_true", help="有发现时退出 1（缺省恒 0）")
    ap.add_argument("--self-check", action="store_true", help="阳性对照自检（骨架与探针登记表见 selfcheck.py）")
    args = ap.parse_args(argv)
    if args.self_check:
        from selfcheck import run_self_check
        return run_self_check(os.path.basename(__file__), json_out=args.json)
    findings = scan(args.root)
    warns = [dict(f, check="来源标记") for f in findings]
    if args.json:
        print(json.dumps({"warns": warns, "count": len(warns)}, ensure_ascii=False, indent=2))
    else:
        for f in findings:
            why = ("否定式约束句无来源标记，逆向生成只能写「现状」——无来源降级为「当前未实现」，不得进入架构约束 / ADR"
                   if f["kind"] == "constraint" else "声称「自动 / 不自动做某事」但没有代码或测试依据")
            print("[WARN] %s:%d %s —— %s" % (f["file"], f["line"], f["text"], why))
        print("合计 %d 条" % len(findings))
    return 1 if (args.strict and findings) else 0


if __name__ == "__main__":
    sys.exit(main())
