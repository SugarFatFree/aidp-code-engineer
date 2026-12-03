#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""sql_split.py — 部署 SQL 的确定性文本工具（约定 37.3-11 / 37.3-12）：安全拆分、块检测、替换点统计。

## 为什么需要

部署 SQL 要能被**任何客户端**（管理工具 / 命令行 / DBeaver / Navicat / JDBC 逐条执行）直接跑：
每条语句以分号结尾，不含 PL/SQL 匿名块（`DECLARE … BEGIN … END;`），不含独占一行的 `/`。
下游实测：带块的脚本在逐条执行的客户端里整体报错。要机器判定这一点，必须先把**注释与字符串**
摘掉——`-- 见 BEGIN 说明`、`'a/b'`、`/* ; */` 里的字符都不能当语法。本模块是这一步的**唯一实现**，
被 `release_baseline_check.py`（块 / `/` / 幂等 / 替换点校核）与 `sql_verify.py`（逐条验证）共用。

## 提供

* `mask_sql(text)`：返回与原文**等长**的副本，注释与字符串内容替换为空格（保留换行，行号不变）。
* `split_statements(text)`：按分号安全拆分 → `[{"index", "text", "start_line", "end_line"}]`（去掉纯注释片段）。
* `find_blocks(text)`：→ `{"anon": [...], "objects": [...], "stray_slashes": [...]}`，识别 PL/SQL 匿名块、
  必须用块的对象（`CREATE TRIGGER / PROCEDURE / FUNCTION / PACKAGE`）与不属于任何块的独占一行 `/`。
* `strip_comments(text)`：只去注释、保留字符串（统计字面量替换点用）。
* `count_replacements(text)`：脚本头 `其他环境须替换共 N 处` 与 `替换项：…` 声明 + 脚本实际统计。

只依赖标准库；不连库、不执行任何 SQL。
"""
import re

__all__ = ["mask_sql", "strip_comments", "split_statements", "find_blocks", "count_replacements",
           "EXEMPT_RE", "exemption_reason", "statement_kind"]

_Q_DELIMS = {"[": "]", "(": ")", "{": "}", "<": ">"}


def _scan(text, keep_strings):
    """逐字符扫描：注释 → 空格；字符串内容 → 空格（keep_strings=True 时原样保留）。返回等长字符串。"""
    out = list(text)
    n = len(text)
    i = 0
    while i < n:
        c = text[i]
        nxt = text[i + 1] if i + 1 < n else ""
        if c == "-" and nxt == "-":
            j = text.find("\n", i)
            j = n if j < 0 else j
            for k in range(i, j):
                out[k] = " "
            i = j
        elif c == "/" and nxt == "*":
            j = text.find("*/", i + 2)
            j = n if j < 0 else j + 2
            for k in range(i, j):
                if text[k] != "\n":
                    out[k] = " "
            i = j
        elif c in "qQ" and nxt == "'" and i + 2 < n and not (i > 0 and (text[i - 1].isalnum() or text[i - 1] == "_")):
            # Oracle / 达梦 q-quote：q'[ ... ]'
            d = text[i + 2]
            close = _Q_DELIMS.get(d, d)
            j = text.find(close + "'", i + 3)
            j = n if j < 0 else j + 2
            if not keep_strings:
                for k in range(i + 3, max(i + 3, j - 2)):
                    if text[k] != "\n":
                        out[k] = " "
            i = j
        elif c in "'\"":
            j = i + 1
            while j < n:
                if text[j] == c:
                    if j + 1 < n and text[j + 1] == c:      # '' / "" 转义
                        j += 2
                        continue
                    break
                j += 1
            if not keep_strings:
                for k in range(i + 1, min(j, n)):
                    if text[k] != "\n":
                        out[k] = " "
            i = j + 1
        elif c == "$" and nxt == "$":
            j = text.find("$$", i + 2)
            j = n if j < 0 else j
            if not keep_strings:
                for k in range(i + 2, j):
                    if text[k] != "\n":
                        out[k] = " "
            i = min(n, j + 2)
        else:
            i += 1
    return "".join(out)


def mask_sql(text):
    """注释与字符串内容 → 空格（等长、保留换行）。"""
    return _scan(text, keep_strings=False)


def strip_comments(text):
    """只去注释（等长、保留换行），字符串原样保留。"""
    return _scan(text, keep_strings=True)


def _line_of(text, pos):
    return text.count("\n", 0, pos) + 1


def split_statements(text):
    """按分号安全拆分。每项 text 为原文片段（含语句体、不含结尾分号、去首尾空白）。"""
    masked = mask_sql(text)
    out = []
    start = 0
    n = len(masked)
    while start <= n:
        end = masked.find(";", start)
        last = end < 0
        end = n if last else end
        seg_masked = masked[start:end]
        if seg_masked.strip():
            lead = len(seg_masked) - len(seg_masked.lstrip())
            body = text[start + lead:end].rstrip()
            out.append({"index": len(out) + 1, "text": body,
                        "start_line": _line_of(text, start + lead),
                        "end_line": _line_of(text, start + lead + len(body))})
        if last:
            break
        start = end + 1
    return out


# ── 块检测 ──────────────────────────────────────────────────────────────

_OBJECT_RE = re.compile(
    r"^CREATE\s+(?:OR\s+REPLACE\s+)?(?:(?:NON)?EDITIONABLE\s+)?"
    r"(TRIGGER|PROCEDURE|FUNCTION|PACKAGE(?:\s+BODY)?|TYPE\s+BODY)\b", re.I)
_DECLARE_RE = re.compile(r"^DECLARE\b", re.I)
_BEGIN_RE = re.compile(r"^BEGIN\b(?!\s*(?:;|TRAN(?:SACTION)?\b|WORK\b|ISOLATION\b|DEFERRED\b|IMMEDIATE\b|EXCLUSIVE\b|READ\b))",
                       re.I)
_BEGIN_WORD = re.compile(r"\bBEGIN\b", re.I)
_END_WORD = re.compile(r"\bEND\b(?!\s+(?:IF|LOOP|CASE|WHILE|FOR|REPEAT)\b)\s*[\w$]*\s*;", re.I)
_DDL_IN_BLOCK = re.compile(r"\bEXECUTE\s+IMMEDIATE\b|\b(?:CREATE|ALTER|DROP)\s+(?:UNIQUE\s+)?"
                           r"(?:TABLE|INDEX|SEQUENCE|VIEW|CONSTRAINT|COLUMN)\b", re.I)


def find_blocks(text):
    """识别 PL/SQL 块与独占一行 `/`（注释、字符串里的字符已摘除，不误报）。

    → {"anon": [{"line", "ddl"}], "objects": [{"line", "kind"}], "stray_slashes": [line]}
    · anon：语句起始处的 DECLARE / BEGIN（`BEGIN;` / `BEGIN TRANSACTION` 是事务语句，不算块）；
      ddl=True 表示块内有 EXECUTE IMMEDIATE 或直接的 CREATE/ALTER/DROP —— 即「块里做 DDL 幂等」用途；
    · objects：CREATE [OR REPLACE] TRIGGER / PROCEDURE / FUNCTION / PACKAGE [BODY] / TYPE BODY（本身必须用块）；
    · stray_slashes：不属于上面任何块的独占一行 `/`。
    """
    lines = mask_sql(text).split("\n")
    res = {"anon": [], "objects": [], "stray_slashes": []}
    stmt_start = True
    region = None            # {"kind", "entry", "depth", "begin_seen", "buf", "dollars"}
    awaiting_slash = False

    def close(reg):
        if reg["kind"] == "anon":
            reg["entry"]["ddl"] = bool(_DDL_IN_BLOCK.search(" ".join(reg["buf"])))

    for no, raw in enumerate(lines, 1):
        s = raw.strip()
        if not s:
            continue
        if region is None:
            if s == "/":
                if awaiting_slash:
                    awaiting_slash = False
                else:
                    res["stray_slashes"].append(no)
                stmt_start = True
                continue
            awaiting_slash = False
            if stmt_start:
                kind = None
                m = _OBJECT_RE.match(s)
                if m:
                    entry = {"line": no, "kind": re.sub(r"\s+", " ", m.group(1).upper())}
                    res["objects"].append(entry)
                    kind = "object"
                elif _DECLARE_RE.match(s) or _BEGIN_RE.match(s):
                    entry = {"line": no, "ddl": False}
                    res["anon"].append(entry)
                    kind = "anon"
                if kind:
                    region = {"kind": kind, "entry": entry, "depth": 0, "begin_seen": False, "buf": [], "dollars": 0}
            if region is None:
                stmt_start = s.endswith(";")
                continue
        # —— 块内 ——
        if s == "/":
            close(region)
            region, awaiting_slash, stmt_start = None, False, True
            continue
        region["buf"].append(s)
        region["dollars"] += s.count("$$")
        region["depth"] += len(_BEGIN_WORD.findall(s))
        if _BEGIN_WORD.search(s):
            region["begin_seen"] = True
        region["depth"] -= len(_END_WORD.findall(s))
        done = region["begin_seen"] and region["depth"] <= 0
        if not region["begin_seen"] and region["dollars"] and region["dollars"] % 2 == 0 and s.endswith(";"):
            done = True        # PG 式 `AS $$ … $$ LANGUAGE …;`
        if done:
            close(region)
            region, awaiting_slash, stmt_start = None, True, True
    if region is not None:
        close(region)
    return res


# ── 豁免标注 ─────────────────────────────────────────────────────────────

EXEMPT_RE = re.compile(r"sql-plain-exempt\s*[:：]\s*(\S[^\r\n]{3,})")


def exemption_reason(text):
    """脚本里 `-- sql-plain-exempt: <理由>`（须在注释里、理由 ≥4 字）→ 理由；无 → None。"""
    for line in text.splitlines():
        s = line.strip()
        if s.startswith(("--", "/*", "*")):
            m = EXEMPT_RE.search(s)
            if m:
                return m.group(1).strip().rstrip("*/").strip()
    return None


# ── 语句分类 ─────────────────────────────────────────────────────────────

_KIND_RES = (
    ("drop_constraint_if_exists", re.compile(r"^ALTER\s+TABLE\s+\S+\s+DROP\s+CONSTRAINT\s+IF\s+EXISTS\b", re.I)),
    ("drop_constraint", re.compile(r"^ALTER\s+TABLE\s+\S+\s+DROP\s+CONSTRAINT\b", re.I)),
    ("add_constraint", re.compile(r"^ALTER\s+TABLE\s+\S+\s+ADD\s+CONSTRAINT\b", re.I)),
    ("guarded_update", re.compile(r"^UPDATE\b.*\bNOT\s+EXISTS\s*\(", re.I | re.S)),
    ("select", re.compile(r"^(?:SELECT|WITH)\b", re.I)),
    ("dml", re.compile(r"^(?:INSERT|UPDATE|DELETE|MERGE|REPLACE)\b", re.I)),
)


def statement_kind(stmt_text):
    """语句分类（对已摘注释 / 字符串的文本调用）：上表 kind，其余 'ddl_or_other'。"""
    s = stmt_text.strip()
    for kind, rx in _KIND_RES:
        if rx.match(s):
            return kind
    return "ddl_or_other"


# ── 替换点统计（A5） ─────────────────────────────────────────────────────

_COUNT_DECL_RE = re.compile(r"其他环境须替换共\s*(\d+)\s*处")
_ITEMS_DECL_RE = re.compile(r"替换项\s*[:：]\s*([^\r\n]+)")
_ITEM_SPLIT_RE = re.compile(r"\s*(?:、|，|,|；|;|\|)\s*")


def count_replacements(text):
    """脚本头声明的「其他环境须替换共 N 处」与脚本实际统计。

    声明在注释里：`-- 其他环境须替换共 N 处` + `-- 替换项：'a'、'b'`（替换项是字面量）。
    实际统计 = 各替换项字面量在**非注释代码**里的出现次数之和（由脚本数，不手填）。
    → {"declared": int|None, "items": [str], "counts": {item: n}, "actual": int|None}
       （没写替换项时 actual=None：无从统计，调用方按「须列替换项」处理）
    """
    comments = []
    for line in text.splitlines():
        s = line.strip()
        if s.startswith("--"):
            comments.append(s)
    for m in re.finditer(r"/\*.*?\*/", text, re.S):
        comments.append(m.group(0))
    blob = "\n".join(comments)
    m = _COUNT_DECL_RE.search(blob)
    declared = int(m.group(1)) if m else None
    items = []
    mi = _ITEMS_DECL_RE.search(blob)
    if mi:
        for part in _ITEM_SPLIT_RE.split(mi.group(1).strip().rstrip("*/").strip()):
            part = part.strip().strip("`").strip()
            if len(part) >= 2 and part[0] == part[-1] == "'":
                part = part[1:-1]
            if part:
                items.append(part)
    code = strip_comments(text)
    counts = {it: code.count(it) for it in items}
    return {"declared": declared, "items": items, "counts": counts,
            "actual": sum(counts.values()) if items else None}
