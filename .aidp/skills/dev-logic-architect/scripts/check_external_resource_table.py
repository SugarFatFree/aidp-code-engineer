#!/usr/bin/env python3
# -*- coding: utf-8 -*-
r"""「外部资源依赖表」结构性硬核回检 — dev-logic-architect 检查项 38 子项(对应核心原则 30)

立论:设计/逆向文档里「应用会自动建桶」「不会自动建主题」这类**关于外部资源的一句话**,
最容易被写成既定事实、却从没对着代码核实过(核心原则 30:我说没有 ≠ 真的没有)。把它们收进一张
**5 列「外部资源依赖表」**,逼作者逐条写明「谁创建 / 不存在会怎样 / 要什么权限 / **依据在哪行代码**」:

    | 资源 | 由谁创建 | 不存在时的后果 | 所需账号权限 | 来源 |

资源 = 代码里对外部资源的使用点:对象存储桶、消息队列与主题、目录、数据库表与初始行、定时任务注册。

判据:
【Critical(退出码 1)】
  E2 缺列                  —— 表头识别到了但 5 列不齐
  E3 逐格空或占位          —— `待定` / `TBD` / `—` / `{...}` / `同上` / 空
  E4 「由谁创建」不在枚举   —— 只能是 `部署前置` / `应用自动创建` / `待确认`
  E5 「来源」不可指认       —— 须含 `文件:行号`、`类名.方法名`(`#` / `::` 亦可)或测试名;
                              `待核实` / `暂无` / `见代码` / 只有裸文件路径 一律不算
  E6 数据行格数不符         —— 最常见原因是格内 `|` 未按 GFM 转义为 `\|`
【Important(不占退出码)】
  E1 有「外部资源依赖」标题却一张表都没有(⚠️ 一张表都没有时**只报 E1**)
  E7 「由谁创建」= `部署前置` / `待确认` 的行,没有在文档「待澄清 / 风险」段登记
     —— 「资源必须预先存在、应用不会创建」是**待确认风险**,⛔ 不得直接写成架构约束

⚠️⚠️ **本脚本刻意不做「正文散文判缺表」**:「应用会自动…」「对象存储」「消息队列」在设计正文里必然大量出现,
   扫散文必满屏假红(与 `check_render_merge_table.py` / `check_sibling_family_spec.py` 同一条纪律)。
   E1 只认**标题行**里的字面「外部资源依赖」(作者已经开了这一节却没写表);其余「该不该有这张表」由
   QR 检查项 38 核验步骤的人工逐条枚举判,`skipped: true` ⛔ 不等于通过。
⚠️ **表头识别口径**:(命中专名列〔由谁创建 / 不存在时的后果 / 所需账号权限〕任一 + 共 ≥3 个契约列) 或 (契约列 ≥4),
   另加「标题含『外部资源依赖』紧邻的表」兜底。⛔ **不得写成「必须命中某个专名列」** —— 删掉专名列的表整张隐形、
   该最重的反而最轻(本仓库第 5 次踩到这个坑)。
⚠️ 规则 5(逆向文档只写「现状」、禁令须带来源)与规则 7(「应用会/不会自动做某事」须有代码或测试依据)是**语义判据**,
   ⛔ 刻意不配关键词扫描(会假红),由 QR 子 Agent 按检查项 38 逐条核实;本脚本只守这张表自身合不合格。

退出码:0 = 通过或 N/A 跳过;1 = 检出 Critical(`--strict` 时含 Important);2 = 入参/环境错
        (路径不存在 / 没有 .md / **全部**文件不可读)。严重度分档走 --json,不占用退出码;
        个别文件读不出 → 继续并进 `read_errors`。
⚠️ E7 是**跨文件聚合判定**(待澄清段常单独成篇),**须传目录**;传单文件时 `--json` 的 `scope` 为 `single-file`,
   读到它即视为 E7 未全范围核验。
用法:  python3 check_external_resource_table.py <设计文档目录或文件> [--json] [--strict]

仅依赖 Python 3.8+ 标准库;与同 SKILL 其它脚本互不 import(`split_row` / `is_separator_row` / `_norm` /
`strip_code_fences` 与 `check_sibling_family_spec.py` 同款,属刻意重复,改一处须想想另一处)。
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Dict, List, Optional, Set

REQUIRED_COLUMNS = ["资源", "由谁创建", "不存在时的后果", "所需账号权限", "来源"]
NAMED_COLUMNS = ("由谁创建", "不存在时的后果", "所需账号权限")
CREATOR_ENUM: Optional[Set[str]] = {"部署前置", "应用自动创建", "待确认"}
REGISTER_NEEDED = {"部署前置", "待确认"}

# ---- 变异测试靠 setattr 关掉这些开关 / 替换这些判据 ----
CHECK_MISSING_COLUMNS = True
CHECK_CELL_COUNT = True
CHECK_REGISTRATION = True

EMPTY_MARKERS = {"", "-", "—", "--", "n/a", "na", "无", "待定", "tbd", "同上", "略", "见上"}
# ⚠️ 占位正则必须**全串锚定**:否则「`{env}-report` 桶(按环境前缀)」这种已填实、只留槽位的写法会被整格判空
PLACEHOLDER_RE = re.compile(r"^\{[^{}]*\}$|^<[^<>]+>$|^\[[^\[\]]*\]$")
E1_HEADING_RE = re.compile(r"外部资源依赖")
TABLE_HEADING_RE = re.compile(r"外部资源依赖")
CLARIFY_HEADING_RE = re.compile(r"待澄清|风险|module\s*e\b", re.IGNORECASE)
EXEMPT_HEADING_RE = re.compile(r"不适用|未采用|备选方案|方案对比|识别清单|反模式")

_EXT = r"(?:java|kt|py|go|ts|tsx|js|vue|cs|xml|ya?ml|md|sql|json|properties|sh|txt|conf|toml|rs|rb|php)"
FILE_LINE_RE = re.compile(r"[\w./\\-]+\.[A-Za-z0-9]{1,6}(?::|#L)\d+(?:-\d+)?")
# ⚠️ 词边界一律用 ASCII 断言 `(?<![A-Za-z0-9_])` / `(?![A-Za-z0-9_])`,⛔ 不用 `\b`:Python 的 `\w` 含 CJK,
#    「依据MinioConfig.initBucket」里「据」与「M」之间**不是**词边界,`\b` 会把中文紧贴标识符的常见写法
#    全判成「来源不可指认」(Critical 假红,作者除了补空格无别的改法)。
_L = r"(?<![A-Za-z0-9_])"
_R = r"(?![A-Za-z0-9_])"
SYMBOL_RE = re.compile(
    _L + r"[A-Z][A-Za-z0-9_]*\s*(?:#|::|\.)\s*(?!" + _EXT + _R + r")[A-Za-z_][A-Za-z0-9_]*")
TEST_NAME_RE = re.compile(_L + r"test_[A-Za-z0-9_]+|" + _L + r"[A-Z]\w*(?:Tests?|Spec|IT)" + _R + "|" + _L + r"should[A-Z]\w*")
SOURCE_REJECT_RE = re.compile(r"待核实|暂无|未核实|待补|待查|见代码$")


def find_md_files(path: Path) -> List[Path]:
    if path.is_file():
        return [path] if path.suffix.lower() == ".md" else []
    if path.is_dir():
        return sorted(path.rglob("*.md"))
    return []


def split_row(line: str) -> List[str]:
    """按**未转义**的 `|` 切列(格内 `|` 须按 GFM 写成 `\\|`,裸 split 会把合规行多切一格)。"""
    s = line.strip()
    if s.startswith("|"):
        s = s[1:]
    if s.endswith("|"):
        s = s[:-1]
    return [c.strip() for c in re.split(r"(?<!\\)\|", s)]


def is_separator_row(cells: List[str]) -> bool:
    if not cells or all(c.strip() == "" for c in cells):
        return False
    return all(re.fullmatch(r":?-{1,}:?", c.replace(" ", "")) for c in cells if c != "")


def _norm(s: str) -> str:
    s = re.sub(r"[*`>\s]", "", s)
    return s.replace("（", "(").replace("）", ")").replace("：", ":")


def cell_matches_column(cell: str, concept: str) -> bool:
    """⚠️ 列名字面有互相包含:「不存在时的后果」含「不存在」,「由谁创建」含「创建」,「资源」常被写进
       「资源创建方」。各支必须排掉对方的专名词,⛔ 别只改一边。"""
    c = _norm(cell)
    if concept == "由谁创建":
        return "创建" in c and "后果" not in c and "不存在" not in c
    if concept == "不存在时的后果":
        return "后果" in c or "不存在" in c
    if concept == "所需账号权限":
        return "权限" in c
    if concept == "来源":
        return "来源" in c and "资源" not in c
    if concept == "资源":
        return "资源" in c and not any(k in c for k in ("创建", "后果", "不存在", "权限", "来源"))
    return False


def col_index(cells: List[str], concept: str) -> Optional[int]:
    for i, c in enumerate(cells):
        if cell_matches_column(c, concept):
            return i
    return None


def is_resource_table_header(cells: List[str], titled: bool) -> bool:
    """⚠️ 判据是「专名列任一 + ≥3 契约列」或「契约列 ≥4」(+ 标题兜底),⛔ 别改回「某一列必须在」。"""
    if len(cells) < 2 or any(len(c) > 80 for c in cells):
        return False
    hit = [c for c in REQUIRED_COLUMNS if col_index(cells, c) is not None]
    named = any(c in hit for c in NAMED_COLUMNS)
    return (named and len(hit) >= 3) or len(hit) >= 4 or (titled and len(hit) >= 1)


def strip_code_fences(lines: List[str]) -> List[bool]:
    flags, fence = [False] * len(lines), None
    for i, ln in enumerate(lines):
        m = re.match(r"^(`{3,}|~{3,})", ln.lstrip())
        if m:
            tok = m.group(1)[0]
            if fence is None:
                fence, flags[i] = tok, True
                continue
            if tok == fence:
                flags[i], fence = True, None
                continue
        flags[i] = fence is not None
    return flags


def exempt_line_flags(lines: List[str], in_code: List[bool]) -> List[bool]:
    flags, level = [False] * len(lines), None
    for i, ln in enumerate(lines):
        if in_code[i]:
            flags[i] = level is not None
            continue
        m = re.match(r"^(#{1,6})\s+(.*)$", ln)
        if m:
            lv = len(m.group(1))
            if level is not None and lv <= level:
                level = None
            if level is None and EXEMPT_HEADING_RE.search(m.group(2)):
                level = lv
        flags[i] = level is not None
    return flags


def _near_table_heading(lines: List[str], idx: int, in_code: List[bool]) -> bool:
    for j in range(idx - 1, max(-1, idx - 8), -1):
        if in_code[j] or not lines[j].strip():
            continue
        m = re.match(r"^#{1,6}\s+(.*)$", lines[j].strip())
        if m:
            return bool(TABLE_HEADING_RE.search(m.group(1)))
        return False
    return False


def scan_tables(lines: List[str], in_code: List[bool], exempt: List[bool]) -> List[Dict]:
    """⚠️ GFM 表头必须紧跟分隔行,否则散文里「旧版『资源 | 由谁创建』三列表已作废」会被当成缺列的表。"""
    tables, i, n = [], 0, len(lines)
    while i < n:
        if in_code[i] or exempt[i] or "|" not in lines[i]:
            i += 1
            continue
        cells = split_row(lines[i])
        if is_separator_row(cells) or not is_resource_table_header(cells, _near_table_heading(lines, i, in_code)):
            i += 1
            continue
        if i + 1 >= n or not is_separator_row(split_row(lines[i + 1])):
            i += 1
            continue
        rows, j = [], i + 2
        while j < n and "|" in lines[j] and not in_code[j]:
            r = split_row(lines[j])
            if not (is_separator_row(r) or all(c.strip() == "" for c in r)):
                rows.append({"line": j + 1, "cells": r})
            j += 1
        tables.append({"header_line": i + 1, "header": cells, "rows": rows, "end_line": j})
        i = j
    return tables


def _is_empty(val: str) -> bool:
    v = _norm(val)
    return v.lower() in EMPTY_MARKERS or bool(PLACEHOLDER_RE.match(v))


def source_identifiable(val: str) -> bool:
    """「来源」是否可指认到代码或测试。⚠️ 只做**形态**判定(能否被人/机器顺着找到),不判那行代码是否真能证明该事实
    —— 后者是 QR 语义核对(核心原则 30 的核实动作)。"""
    v = val.replace("`", "")
    if SOURCE_REJECT_RE.search(v):
        return False
    return bool(FILE_LINE_RE.search(v) or SYMBOL_RE.search(v) or TEST_NAME_RE.search(v))


def clarify_text(path: Path, lines: List[str], in_code: List[bool], tables: List[Dict]) -> str:
    """收集「待澄清 / 风险」章节正文(排除本文件所有资源表的行——表不能靠自己登记自己)。"""
    skip = set()
    for tb in tables:
        skip.update(range(tb["header_line"] - 1, tb["end_line"]))
    whole = "待澄清" in path.name
    out, level = [], None
    for i, ln in enumerate(lines):
        if i in skip:
            continue
        if not in_code[i]:
            m = re.match(r"^(#{1,6})\s+(.*)$", ln)
            if m:
                lv = len(m.group(1))
                if level is not None and lv <= level:
                    level = None
                if level is None and CLARIFY_HEADING_RE.search(m.group(2)):
                    level = lv
        if whole or level is not None:
            out.append(ln)
    return _norm("\n".join(out))


def registration_keys(resource: str) -> List[str]:
    ticks = [_norm(t) for t in re.findall(r"`([^`]+)`", resource) if _norm(t)]
    return ticks or ([_norm(resource)] if _norm(resource) else [])


def scan_file(path: Path, root: Path) -> Dict:
    rel = str(path.relative_to(root)) if root in path.parents else path.name
    try:
        text = path.read_text(encoding="utf-8", errors="strict")
    except Exception as e:  # noqa: BLE001
        return {"file": rel, "read_error": f"{type(e).__name__}: {e}", "tables": [], "rows": [],
                "findings": [], "clarify": "", "e1_line": None}
    lines = text.splitlines()
    in_code = strip_code_fences(lines)
    exempt = exempt_line_flags(lines, in_code)
    tables = scan_tables(lines, in_code, exempt)
    findings: List[Dict] = []
    rows_out: List[Dict] = []
    e1_line = None
    for i, ln in enumerate(lines):
        if not in_code[i] and not exempt[i]:
            m = re.match(r"^#{1,6}\s+(.*)$", ln)
            if m and E1_HEADING_RE.search(m.group(1)):
                e1_line = i + 1
                break

    for tb in tables:
        idx = {c: col_index(tb["header"], c) for c in REQUIRED_COLUMNS}
        missing = [c for c in REQUIRED_COLUMNS if idx[c] is None]
        if missing and CHECK_MISSING_COLUMNS:
            findings.append({"code": "E2", "level": "Critical", "line": tb["header_line"],
                             "msg": f"外部资源依赖表缺列: {'、'.join(missing)}(固定 5 列:资源 | 由谁创建 | 不存在时的后果 | 所需账号权限 | 来源)"})
        width = len(tb["header"])
        for row in tb["rows"]:
            ln, cells = row["line"], row["cells"]
            if len(cells) != width:
                if CHECK_CELL_COUNT:
                    findings.append({"code": "E6", "level": "Critical", "line": ln,
                                     "msg": f"数据行 {len(cells)} 格,表头 {width} 格——最常见原因是格内 `|` 未按 GFM 转义为 `\\|`"})
                continue

            def cell(concept: str) -> str:
                k = idx[concept]
                return cells[k] if k is not None and k < len(cells) else ""

            empties = set()
            for c in REQUIRED_COLUMNS:
                if idx[c] is not None and _is_empty(cell(c)):
                    empties.add(c)
                    findings.append({"code": "E3", "level": "Critical", "line": ln,
                                     "msg": f"「{c}」为空或占位: {cell(c)!r}"})
            creator = _norm(cell("由谁创建"))
            if idx["由谁创建"] is not None and "由谁创建" not in empties and CREATOR_ENUM is not None \
                    and creator not in CREATOR_ENUM:
                findings.append({"code": "E4", "level": "Critical", "line": ln,
                                 "msg": f"「由谁创建」只能取 {'/'.join(sorted(CREATOR_ENUM))},实得 {cell('由谁创建')!r}——"
                                        f"不确定就写「待确认」并登记进待澄清段,⛔ 不得凭印象写「应用自动创建」"})
            if idx["来源"] is not None and "来源" not in empties and not source_identifiable(cell("来源")):
                findings.append({"code": "E5", "level": "Critical", "line": ln,
                                 "msg": f"「来源」不可指认: {cell('来源')!r}——须含 `文件:行号`、`类名.方法名` 或测试名;"
                                        f"「待核实/暂无/见代码」和裸文件路径都不算(核心原则 30:没有依据的断言是未验证假设)"})
            rows_out.append({"line": ln, "file": rel, "resource": cell("资源"), "creator": creator})
    return {"file": rel, "tables": tables, "rows": rows_out, "findings": findings,
            "clarify": clarify_text(path, lines, in_code, tables), "e1_line": e1_line}


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="检查项 38 子项:外部资源依赖表结构核验")
    ap.add_argument("path", type=Path, help="详细设计文档文件或目录(E7 为跨文件判定,须传目录)")
    ap.add_argument("--json", action="store_true", help="JSON 输出")
    ap.add_argument("--strict", action="store_true", help="Important 也计入失败")
    args = ap.parse_args(argv)

    target: Path = args.path
    # ⚠️ exists() 与 is_dir() 分开判:路径打错不能与「单文件合法 N/A」混为一谈
    if not target.exists():
        print(f"错误: 路径不存在: {target}", file=sys.stderr)
        return 2
    files = find_md_files(target)
    if not files:
        print(f"错误: 未找到任何 .md 文件: {target}", file=sys.stderr)
        return 2
    root = target if target.is_dir() else target.parent
    results = [scan_file(f, root) for f in files]
    read_errors = [r for r in results if r.get("read_error")]
    if read_errors and len(read_errors) == len(results):
        for r in read_errors:
            print(f"错误: 无法读取 {r['file']}: {r['read_error']}", file=sys.stderr)
        return 2

    n_tables = sum(len(r["tables"]) for r in results)
    findings = [{**f, "file": r["file"]} for r in results for f in r["findings"]]

    if n_tables == 0:
        e1 = next((r for r in results if r["e1_line"]), None)
        if e1:
            findings.append({"code": "E1", "level": "Important", "file": e1["file"], "line": e1["e1_line"],
                             "msg": "已有「外部资源依赖」章节却没有 5 列表——逐条列出对象存储桶/消息队列与主题/目录/"
                                    "数据库表与初始行/定时任务注册的使用点(资源 | 由谁创建 | 不存在时的后果 | 所需账号权限 | 来源)"})
    elif CHECK_REGISTRATION:
        pool = "\n".join(r["clarify"] for r in results)
        for r in results:
            for row in r["rows"]:
                if row["creator"] not in REGISTER_NEEDED:
                    continue
                keys = registration_keys(row["resource"])
                if not keys or not any(k in pool for k in keys):
                    findings.append({"code": "E7", "level": "Important", "file": row["file"], "line": row["line"],
                                     "msg": f"「{row['creator']}」的资源 {row['resource']!r} 未在「待澄清/风险」段登记——"
                                            f"「资源必须预先存在、应用不会创建」是待确认风险,⛔ 不得直接写成架构约束"})

    skipped = n_tables == 0 and not findings and not read_errors
    criticals = [f for f in findings if f["level"] == "Critical"]
    importants = [f for f in findings if f["level"] == "Important"]

    if args.json:
        print(json.dumps({
            "target": str(target), "scope": "directory" if target.is_dir() else "single-file",
            "files_scanned": len(files), "tables": n_tables, "skipped": skipped,
            "skip_reason": "未找到「外部资源依赖表」——本脚本不扫正文散文判缺表,⛔ 不得读成通过;"
                           "表该不该有由检查项 38 人工逐条枚举判" if skipped else None,
            "critical": len(criticals), "important": len(importants),
            "read_errors": [{"file": r["file"], "error": r["read_error"]} for r in read_errors],
            "findings": findings}, ensure_ascii=False, indent=2))
    else:
        print("=" * 78)
        print(f"检查项 38 子项 · 外部资源依赖表 | 目标: {target}")
        print("=" * 78)
        print(f"扫描 .md: {len(files)} | 资源表: {n_tables} 张 | Critical {len(criticals)} · Important {len(importants)}")
        if not target.is_dir():
            print("⚠️ 传的是单文件:E7(待澄清段登记)是跨文件判定,未全范围核验")
        for r in read_errors:
            print(f"  ⚠️ 读不出 {r['file']}: {r['read_error']}(结论是残缺样本)")
        if skipped:
            print("⏭️  未找到外部资源依赖表——⛔ 不得读成通过")
        for f in findings:
            tag = "🔴" if f["level"] == "Critical" else "🟡"
            print(f"  {tag} [{f['code']}] {f['file']}:{f['line']}\n       {f['msg']}")
        if not findings and not skipped:
            print("✅ 外部资源依赖表结构性检查通过")
    if criticals or (args.strict and importants):
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
