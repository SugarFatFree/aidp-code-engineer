#!/usr/bin/env python3
# -*- coding: utf-8 -*-
r"""设计文档里的 DDL/DML 脚本「只用普通 SQL」硬核回检 — 检查项 18 子项(Critical 为主)

立论(下游实测):设计/迁移脚本里夹带 PL/SQL 匿名块、独占一行的 `/`、`EXECUTE IMMEDIATE`、
`RAISE_APPLICATION_ERROR`,在通用 SQL 客户端 / 迁移工具里直接报错(`/` 是 SQL*Plus/disql 的
执行约定,**不是标准 SQL**);而「用查数据字典 + EXECUTE IMMEDIATE 实现幂等」本可以用数据库
自带的 `IF NOT EXISTS` 一句话完成。规则全文与各方言能力表见 `references/sql-idempotency-matrix.md`。

判据(只判围栏内的真实 SQL,**先剥注释、屏蔽字符串字面量**再判):
  P1 PL/SQL 匿名块(语句以 DECLARE / `BEGIN …`(非事务开始)开头)       Critical
  P2 独占一行的 `/`                                                   Critical
  P4 EXECUTE IMMEDIATE                                                Critical
  P5 RAISE_APPLICATION_ERROR                                          Critical
  P6 `DROP CONSTRAINT IF EXISTS`(DM8 语法错误;`--db postgresql` 时放行)Critical
  P3 脚本末尾语句缺 `;`                                                Important
  P7 不支持 IF EXISTS 的 `DROP CONSTRAINT` 其后仍有别的语句,或其附近缺
     「重复执行报不存在可忽略」类注释                                    Important
  P8 「核对查询 + 带 NOT EXISTS 的 UPDATE」形态的脚本,UPDATE 之前缺
     「冲突时不会报错,必须先看核对结果」声明                             Important

⚠️ **禁令语境护栏**:设计文档必然要把反模式本身写出来才能禁止它(「⛔ 不用 EXECUTE IMMEDIATE」),
   所以 ① **围栏外的散文一概不判**;② 围栏内注释里出现的词不算(先剥注释);③ 字符串字面量里出现的
   词不算;④ **反例块**——围栏第一行是 `-- ❌ …` 注释的整块豁免(⚠️ 只认**第一行**:块中间的 `-- ❌`
   不算,否则一行注释就能把后面的真违规整段屏蔽),或位于标题含「不适用/未采用/备选方案/方案对比/
   识别清单/反模式」的章节内的围栏。**被豁免的块数进 `--json` 的 `exempt_blocks`,始终可见。**

⚠️ `skipped: true` 只说明**没有可判的 sql 围栏**,不等于通过;`skipped` 与 findings 永不并存
   (findings 只来自被检查的围栏)。

退出码:0 = 无 Critical(含 N/A 跳过;`--strict` 时还须无 Important);1 = 检出 Critical;
        2 = 入参或环境错(路径不存在 / 没有 .md / **全部**文件不可读)。
        **严重度分档走 --json,不占用退出码**;个别文件读不出 → 继续并进 `read_errors`。
用法:
  python3 check_sql_script_portability.py <设计文档目录或文件> [--json] [--strict] [--db 方言]
  python3 check_sql_script_portability.py --self-check   # 独立模式,不可与 path/--json/--strict/--db 组合

仅依赖 Python 3.8+ 标准库。本脚本与同 SKILL 其它脚本**互不 import**(SKILL 独立性原则);
`strip_and_mask` 的引号感知口径与 `check_ddl_column_comment.py::split_sql_statements` 同源
(那里是「剥注释 + 切语句」,这里多一步「屏蔽字符串内容 + 保留注释清单」,故不能直接复用),改一处须想想另一处。
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Dict, List, Optional, Tuple

SQL_LANGS = {"sql", "mysql", "postgresql", "postgres", "pgsql", "oracle", "plsql", "dm", "dameng",
             "ddl", "dml", "tsql", "mssql", "sqlserver"}
DB_CHOICES = ("dameng", "mysql", "postgresql", "oracle", "sqlserver")

# ---- 判据正则(模块级常量:变异测试靠 setattr 把它们改回「不检查」)----
# P1:语句以 DECLARE 开头,或以 BEGIN 开头且**不是事务开始**(BEGIN / BEGIN TRANSACTION|WORK|TRAN /
#     BEGIN ISOLATION… / BEGIN READ… / BEGIN [NOT] DEFERRABLE)。⚠️ 事务 BEGIN 是合法普通 SQL,不能判死。
P1_RE = re.compile(
    r"^\s*(?:DECLARE\b|BEGIN\b(?!\s*$)(?!\s+(?:TRANSACTION|TRAN|WORK|ISOLATION|READ|DEFERRABLE|NOT\s+DEFERRABLE)\b))",
    re.IGNORECASE)
P2_RE = re.compile(r"^[ \t]*/[ \t\r]*$", re.MULTILINE)
P4_RE = re.compile(r"\bEXECUTE\s+IMMEDIATE\b", re.IGNORECASE)
P5_RE = re.compile(r"\bRAISE_APPLICATION_ERROR\b", re.IGNORECASE)
P6_RE = re.compile(r"\bDROP\s+CONSTRAINT\s+IF\s+EXISTS\b", re.IGNORECASE)
# P7:ALTER TABLE … DROP CONSTRAINT <名>(不带 IF EXISTS)
P7_RE = re.compile(r"^\s*ALTER\s+TABLE\b.*?\bDROP\s+CONSTRAINT\s+(?!IF\s+EXISTS\b)", re.IGNORECASE | re.DOTALL)
P7_COMMENT_RE = re.compile(r"(?:可忽略|可以忽略|忽略)")
P7_COMMENT_HINT_RE = re.compile(r"不存在|重复执行|重复运行")
P8_UPDATE_RE = re.compile(r"^\s*UPDATE\b", re.IGNORECASE)
P8_NOT_EXISTS_RE = re.compile(r"\bNOT\s+EXISTS\b", re.IGNORECASE)
P8_SELECT_RE = re.compile(r"^\s*SELECT\b", re.IGNORECASE)
P8_DECL_NOERR_RE = re.compile(r"不会报错|不报错")
P8_DECL_CHECK_RE = re.compile(r"核对结果")
DML_DDL_START_RE = re.compile(
    r"^\s*(?:CREATE|ALTER|DROP|INSERT|UPDATE|DELETE|SELECT|COMMENT|TRUNCATE|MERGE|GRANT|REVOKE|RENAME|WITH)\b",
    re.IGNORECASE)
EXEMPT_HEADING_RE = re.compile(r"不适用|未采用|备选方案|方案对比|识别清单|反模式")
COUNTER_MARK_RE = re.compile(r"^\s*--\s*❌")
FENCE_OPEN_RE = re.compile(r"^(\s*)(`{3,}|~{3,})\s*([A-Za-z0-9_+-]*)")


def find_md_files(path: Path) -> List[Path]:
    if path.is_file():
        return [path] if path.suffix.lower() == ".md" else []
    if path.is_dir():
        return sorted(path.rglob("*.md"))
    return []


def strip_and_mask(sql: str) -> Tuple[str, List[Tuple[int, int, str]]]:
    """把 SQL 里的注释抹成空格、字符串/引号标识符的**内容**抹成 `x`,保持长度与换行不变
    (偏移量/行号因此与原文一致)。返回 (masked, comments),comments = [(起始行, 结束行, 文本)](行号从 1 起)。
    ⚠️ 必须**引号外**才识别注释:`COMMENT '价格--折后'` 里的 `--` 不是注释;`'it''s'` 按「闭合后再开」
       处理,净效果引号状态仍正确。"""
    out: List[str] = []
    comments: List[Tuple[int, int, str]] = []
    i, n, line = 0, len(sql), 1
    while i < n:
        ch = sql[i]
        if ch == "-" and sql.startswith("--", i):
            j = sql.find("\n", i)
            j = n if j < 0 else j
            comments.append((line, line, sql[i + 2:j].strip()))
            out.append(" " * (j - i))
            i = j
            continue
        if ch == "/" and sql.startswith("/*", i):
            j = sql.find("*/", i + 2)
            j = n if j < 0 else j + 2
            body = sql[i:j]
            end_line = line + body.count("\n")
            comments.append((line, end_line, body[2:-2].strip() if body.endswith("*/") else body[2:].strip()))
            out.append("".join("\n" if c == "\n" else " " for c in body))
            line = end_line
            i = j
            continue
        if ch in ("'", '"', "`"):
            out.append(ch)
            i += 1
            while i < n and sql[i] != ch:
                if sql[i] == "\n":
                    out.append("\n")
                    line += 1
                else:
                    out.append("x")
                i += 1
            if i < n:
                out.append(ch)
                i += 1
            continue
        if ch == "\n":
            line += 1
        out.append(ch)
        i += 1
    return "".join(out), comments


def split_statements(masked: str) -> List[Dict]:
    """按 `;` 切语句(masked 里字符串已抹平,不会误切)。返回 [{text, line, terminated}],line 为 1 起相对行号。
    末尾无 `;` 的残段若含非空白内容,作为一条 terminated=False 的语句。"""
    stmts: List[Dict] = []
    start = 0
    # 独占一行的 `/`(P2 另行报告)按等长空白抹掉再切:否则 `END;\n/\nBEGIN …` 的第二条语句开头是 `/`,P1 认不出
    masked = P2_RE.sub(lambda m: " " * len(m.group(0)), masked)
    for m in re.finditer(r";", masked):
        seg = masked[start:m.start()]
        if seg.strip():
            stmts.append(_stmt(masked, start, seg, True))
        start = m.end()
    tail = masked[start:]
    if tail.strip():
        stmts.append(_stmt(masked, start, tail, False))
    return stmts


def _stmt(masked: str, start: int, seg: str, terminated: bool) -> Dict:
    lead = len(seg) - len(seg.lstrip())
    return {"text": seg.strip(), "line": masked.count("\n", 0, start + lead) + 1, "terminated": terminated,
            "end_line": masked.count("\n", 0, start + len(seg)) + 1}


def p3_check(stmts: List[Dict], base: int) -> List[Dict]:
    """P3:脚本末尾语句缺 `;`。只在围栏里确有 DDL/DML 语句时判(避免对「只摘了一个表达式」的片段误报),
    且忽略只剩省略号/标点的残段。"""
    if not stmts or stmts[-1]["terminated"]:
        return []
    last = stmts[-1]
    if not re.search(r"\w", last["text"]) or not any(DML_DDL_START_RE.match(s["text"]) for s in stmts):
        return []
    return [{"code": "P3", "level": "Important", "line": base + last["line"],
             "msg": "脚本最后一条语句缺分号结尾——通用客户端/迁移工具会把它与后续内容连成一条;每条语句以 `;` 结尾"}]


def p8_check(stmts: List[Dict], comments: List[Tuple[int, int, str]], base: int) -> List[Dict]:
    """P8:「核对查询 + 带 NOT EXISTS 的 UPDATE」形态,须在**该 UPDATE 之前**有「冲突时不会报错,
    必须先看核对结果」声明。⚠️ 仅在该形态出现时才要求(避免对普通 UPDATE 假红)。"""
    has_select = any(P8_SELECT_RE.match(s["text"]) for s in stmts)
    guarded = [s for s in stmts if P8_UPDATE_RE.match(s["text"]) and P8_NOT_EXISTS_RE.search(s["text"])]
    if not has_select or not guarded:
        return []
    first = guarded[0]
    for (_, end_line, text) in comments:
        if end_line < first["line"] and P8_DECL_NOERR_RE.search(text) and P8_DECL_CHECK_RE.search(text):
            return []
    return [{"code": "P8", "level": "Important", "line": base + first["line"],
             "msg": "出现「核对查询 + 带 NOT EXISTS 的 UPDATE」,但 UPDATE 之前没有「冲突时不会报错,必须先看核对结果」声明——"
                    "NOT EXISTS 保护的 UPDATE 冲突时是**静默跳过**,不先看核对查询就会把「没改成」当成「改成了」"}]


def scan_fence(sql: str, base: int, db: str = "") -> List[Dict]:
    """扫一个围栏的 SQL 文本;base = 围栏首个 SQL 行在 md 文件里的行号 - 1。"""
    masked, comments = strip_and_mask(sql)
    findings: List[Dict] = []
    stmts = split_statements(masked)

    def add(code: str, level: str, line: int, msg: str) -> None:
        findings.append({"code": code, "level": level, "line": base + line, "msg": msg})

    for s in stmts:
        if P1_RE.match(s["text"]):
            add("P1", "Critical", s["line"],
                "PL/SQL 匿名块(DECLARE / BEGIN … END)——通用 SQL 客户端不认;改用数据库自带的 IF [NOT] EXISTS 语法"
                "或「应返回 0 行的核对查询」(见 references/sql-idempotency-matrix.md)")
    for m in P2_RE.finditer(masked):
        add("P2", "Critical", masked.count("\n", 0, m.start()) + 1,
            "独占一行的 `/` 是 SQL*Plus/disql 的执行约定,不是标准 SQL,通用客户端会报错;删掉它,每条语句以 `;` 结尾")
    for m in P4_RE.finditer(masked):
        add("P4", "Critical", masked.count("\n", 0, m.start()) + 1,
            "EXECUTE IMMEDIATE(「查数据字典 + 动态执行」式幂等)——改用 IF NOT EXISTS / IF EXISTS 等内置幂等语法")
    for m in P5_RE.finditer(masked):
        add("P5", "Critical", masked.count("\n", 0, m.start()) + 1,
            "RAISE_APPLICATION_ERROR 只存在于 PL/SQL;改为「应返回 0 行的核对查询 + 带 NOT EXISTS(冲突条件) 保护的 UPDATE」")
    p6_lines = set()
    if db != "postgresql":
        for m in P6_RE.finditer(masked):
            ln = masked.count("\n", 0, m.start()) + 1
            p6_lines.add(ln)
            add("P6", "Critical", ln,
                "`DROP CONSTRAINT IF EXISTS` 在 DM8 是语法错误(下游实测);去掉 IF EXISTS,把该语句放在脚本末尾并注明"
                "「重复执行报不存在可忽略」")

    # P7:不支持 IF EXISTS 的 DROP CONSTRAINT
    drops = [s for s in stmts if P7_RE.match(s["text"])]
    for idx, s in enumerate(stmts):
        if s not in drops:
            continue
        later_other = [t for t in stmts[idx + 1:] if t not in drops]
        if later_other:
            add("P7", "Important", s["line"],
                "不支持 IF EXISTS 的 DROP CONSTRAINT 必须放在脚本**末尾**(其后仍有别的语句:重复执行报不存在时"
                "会让后续语句看起来「没执行」或被误当成失败)")
            continue
        # 「旁边」= 语句前 4 行 ~ 语句后 2 行(注释写在 DROP 之后一行同样自然);窗口刻意收窄,隔了别的语句不算
        next_start = min((t["line"] for t in stmts[idx + 1:]), default=10 ** 9)
        near = [c for c in comments if s["line"] - 4 <= c[1] <= min(s["end_line"] + 2, next_start - 1) and
                P7_COMMENT_RE.search(c[2]) and P7_COMMENT_HINT_RE.search(c[2])]
        if not near:
            add("P7", "Important", s["line"],
                "不支持 IF EXISTS 的 DROP CONSTRAINT 附近须有注释写明「重复执行报不存在可忽略」,否则执行者会把预期内的报错当成故障")
    findings.extend(p3_check(stmts, base))
    findings.extend(p8_check(stmts, comments, base))
    return findings


def exempt_flags(lines: List[str]) -> List[bool]:
    """章节级豁免(标题含 不适用/未采用/备选方案/方案对比/识别清单/反模式 起,到同级或更高级标题止),
    围栏内行不参与标题识别。⚠️ 章节级而非逐行:这类章节整节在**列举**被禁形态。"""
    flags, level, fence = [False] * len(lines), None, None
    for i, ln in enumerate(lines):
        m = FENCE_OPEN_RE.match(ln)
        if fence is None and m:
            fence = (m.group(2)[0], len(m.group(2)))
        elif fence is not None:
            mm = re.match(r"^\s*(`{3,}|~{3,})\s*$", ln)
            if mm and mm.group(1)[0] == fence[0] and len(mm.group(1)) >= fence[1]:
                fence = None
        elif (h := re.match(r"^(#{1,6})\s+(.*)$", ln)):
            lv = len(h.group(1))
            if level is not None and lv <= level:
                level = None
            if level is None and EXEMPT_HEADING_RE.search(h.group(2)):
                level = lv
        flags[i] = level is not None
    return flags


def iter_sql_fences(lines: List[str]):
    """产出 (open_idx, close_idx, lang):open_idx 是围栏开行下标。按 CommonMark 口径配对(同字符、长度 ≥ 开行)。"""
    i, n = 0, len(lines)
    while i < n:
        m = FENCE_OPEN_RE.match(lines[i])
        if not m:
            i += 1
            continue
        ch, size, lang = m.group(2)[0], len(m.group(2)), m.group(3).lower()
        j = i + 1
        while j < n:
            mm = re.match(r"^\s*(`{3,}|~{3,})\s*$", lines[j])
            if mm and mm.group(1)[0] == ch and len(mm.group(1)) >= size:
                break
            j += 1
        yield i, j, lang
        i = j + 1


def scan_markdown(text: str, db: str = "") -> Dict:
    lines = text.splitlines()
    exempt_sec = exempt_flags(lines)
    findings: List[Dict] = []
    checked = exempt_blocks = 0
    for open_idx, close_idx, lang in iter_sql_fences(lines):
        if lang not in SQL_LANGS:
            continue
        body = lines[open_idx + 1:close_idx]
        first = next((b for b in body if b.strip()), "")
        if exempt_sec[open_idx] or COUNTER_MARK_RE.match(first):
            exempt_blocks += 1
            continue
        checked += 1
        findings.extend(scan_fence("\n".join(body), open_idx + 1, db))
    return {"findings": findings, "checked_fences": checked, "exempt_blocks": exempt_blocks}


def scan_file(path: Path, root: Path, db: str = "") -> Dict:
    rel = str(path.relative_to(root)) if root in path.parents else path.name
    try:
        text = path.read_text(encoding="utf-8", errors="strict")
    except Exception as e:  # noqa: BLE001
        return {"file": rel, "read_error": f"{type(e).__name__}: {e}", "findings": [],
                "checked_fences": 0, "exempt_blocks": 0}
    res = scan_markdown(text, db)
    for f in res["findings"]:
        f["file"] = rel
    return {"file": rel, **res}


def run_self_check() -> int:
    """内建回归:每条判据一正一反 + N/A;不依赖第三方测试框架。"""
    def codes(sql: str, db: str = "") -> set:
        return {f["code"] for f in scan_markdown(f"```sql\n{sql}\n```\n", db)["findings"]}

    cases = [
        ("P1", "BEGIN\n NULL;\nEND;", {"P1"}, ""),
        ("P1 事务 BEGIN 不判", "BEGIN;\nSELECT 1;\nCOMMIT;", set(), ""),
        ("P2", "SELECT 1;\n/\nSELECT 2;", {"P2"}, ""),
        ("P2 除号不判", "SELECT a / b FROM t;", set(), ""),
        ("P3", "SELECT 1;\nSELECT 2", {"P3"}, ""),
        ("P4", "SELECT 1;\nEXECUTE IMMEDIATE 'x';", {"P4"}, ""),
        ("P4 字符串内不判", "COMMENT ON TABLE t IS 'EXECUTE IMMEDIATE';", set(), ""),
        ("P5", "SELECT 1;\nRAISE_APPLICATION_ERROR(-1,'x');", {"P5"}, ""),
        ("P6", "ALTER TABLE t DROP CONSTRAINT IF EXISTS c;", {"P6"}, ""),
        ("P6 postgresql 放行", "ALTER TABLE t DROP CONSTRAINT IF EXISTS c;", set(), "postgresql"),
        ("P7 其后有语句", "ALTER TABLE t DROP CONSTRAINT c;\nSELECT 1;", {"P7"}, ""),
        ("P7 末尾带注释合规", "SELECT 1;\n-- 重复执行报不存在可忽略\nALTER TABLE t DROP CONSTRAINT c;", set(), ""),
        ("P8", "SELECT 1;\nUPDATE t SET a=1 WHERE NOT EXISTS (SELECT 1 FROM u);", {"P8"}, ""),
        ("P8 声明合规", "-- 冲突时不会报错,必须先看核对结果\nSELECT 1;\nUPDATE t SET a=1 WHERE NOT EXISTS (SELECT 1 FROM u);",
         set(), ""),
    ]
    failures = []
    for name, sql, expected, db in cases:
        got = codes(sql, db)
        ok = got == expected
        print(f"SELF-CHECK {name}: {'PASS' if ok else 'FAIL'}")
        if not ok:
            failures.append(f"{name}: 期望 {sorted(expected)},实得 {sorted(got)}")
    na = scan_markdown("# 无 SQL\n\n正文\n")
    ok = na["checked_fences"] == 0 and not na["findings"]
    print(f"SELF-CHECK N/A: {'PASS' if ok else 'FAIL'}")
    if not ok:
        failures.append("N/A 分支异常")
    if failures:
        for f in failures:
            print(f"  {f}", file=sys.stderr)
        return 1
    print(f"SELF-CHECK 通过: {len(cases) + 1}/{len(cases) + 1}")
    print("N/A skipped=true,明确不等于通过")
    return 0


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="设计文档 DDL/DML 脚本只用普通 SQL 核验(检查项 18 子项)")
    ap.add_argument("path", nargs="?", type=Path, help="详细设计文档文件或目录")
    ap.add_argument("--json", action="store_true", help="JSON 输出")
    ap.add_argument("--strict", action="store_true", help="Important 也计入失败")
    ap.add_argument("--db", choices=DB_CHOICES, default="",
                    help="目标库方言;postgresql 时 P6(DROP CONSTRAINT IF EXISTS)放行,其余方言判据相同")
    ap.add_argument("--self-check", action="store_true", help="运行内建回归")
    args = ap.parse_args(argv)

    if args.self_check:
        if args.path is not None or args.json or args.strict or args.db:
            print("错误: --self-check 不能与 path / --json / --strict / --db 同时使用", file=sys.stderr)
            return 2
        return run_self_check()
    if args.path is None:
        print("错误: 缺少详细设计文档文件或目录(或使用 --self-check)", file=sys.stderr)
        return 2
    target: Path = args.path
    # ⚠️ exists() 与 is_dir() 分开判:路径打错不能和「单文件合法 N/A」混为一谈
    if not target.exists():
        print(f"错误: 路径不存在: {target}", file=sys.stderr)
        return 2
    files = find_md_files(target)
    if not files:
        print(f"错误: 未找到任何 .md 文件: {target}", file=sys.stderr)
        return 2
    root = target if target.is_dir() else target.parent
    results = [scan_file(f, root, args.db) for f in files]
    read_errors = [r for r in results if r.get("read_error")]
    if read_errors and len(read_errors) == len(results):
        for r in read_errors:
            print(f"错误: 无法读取 {r['file']}: {r['read_error']}", file=sys.stderr)
        return 2

    findings = [f for r in results for f in r["findings"]]
    checked = sum(r["checked_fences"] for r in results)
    exempt = sum(r["exempt_blocks"] for r in results)
    # ⚠️ skipped 只在「没有任何被检查的围栏」时为真,且此时 findings 必为空(findings 只来自被检查围栏)
    skipped = checked == 0 and not read_errors
    criticals = [f for f in findings if f["level"] == "Critical"]
    importants = [f for f in findings if f["level"] == "Important"]

    if args.json:
        print(json.dumps({
            "target": str(target), "files_scanned": len(files), "sql_fences": checked,
            "exempt_blocks": exempt, "db": args.db or None, "skipped": skipped,
            "skip_reason": "未找到可检查的 sql 围栏——⛔ 不得读成通过(有 SQL 却没写 sql 语言标记的围栏本脚本看不到)"
                           if skipped else None,
            "critical": len(criticals), "important": len(importants),
            "read_errors": [{"file": r["file"], "error": r["read_error"]} for r in read_errors],
            "findings": findings,
        }, ensure_ascii=False, indent=2))
    else:
        print("=" * 78)
        print(f"检查项 18 子项 · DDL/DML 脚本只用普通 SQL | 目标: {target}")
        print("=" * 78)
        print(f"扫描 .md: {len(files)} | sql 围栏: {checked}(豁免反例块 {exempt}) | "
              f"Critical {len(criticals)} · Important {len(importants)}")
        for r in read_errors:
            print(f"  ⚠️ 读不出 {r['file']}: {r['read_error']}(结论是残缺样本)")
        if skipped:
            print("⏭️  没有可检查的 sql 围栏——⛔ 不等于通过")
        for f in findings:
            tag = "🔴" if f["level"] == "Critical" else "🟡"
            print(f"  {tag} [{f['code']}] {f['file']}:{f['line']}\n       {f['msg']}")
        if not findings and not skipped:
            print("✅ 脚本只用普通 SQL")
    if criticals or (args.strict and importants):
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
