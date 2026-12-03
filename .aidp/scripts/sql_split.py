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


def lex_spans(text):
    """返回注释/字面量/引号标识符跨度；未闭合输入拒绝，绝不猜分号边界。"""
    out, i, n = [], 0, len(text)
    while i < n:
        start = i
        if text.startswith("--", i):
            j = text.find("\n", i)
            i = n if j < 0 else j
            out.append((start, i, "comment")); continue
        if text.startswith("/*", i):
            i += 2; depth = 1
            while i < n and depth:
                if text.startswith("/*", i): depth += 1; i += 2
                elif text.startswith("*/", i): depth -= 1; i += 2
                else: i += 1
            if depth: raise ValueError("SQL 块注释未闭合")
            out.append((start, i, "comment")); continue
        dollar = re.match(r"\$(?:[A-Za-z_][\w]*|)\$", text[i:]) if text[i] == "$" else None
        qquote = (text[i:i+2].lower() == "q'" and i+2 < n
                  and (not i or not (text[i-1].isalnum() or text[i-1] == "_")))
        if dollar or qquote:
            mark = dollar.group() if dollar else _Q_DELIMS.get(text[i+2], text[i+2]) + "'"
            begin = i+len(mark) if dollar else i+3
            j = text.find(mark, begin)
            if j < 0: raise ValueError("SQL 引号字面量未闭合")
            i=j+len(mark); out.append((start,i,"literal")); continue
        if text[i] in "'\"`[":
            c=text[i]; close = "]" if c == "[" else c
            i+=1
            while i<n:
                if text[i] == close:
                    if i+1<n and text[i+1] == close: i+=2; continue
                    i+=1;break
                if text[i] == "\\" and c in "'`": i+=2
                else:i+=1
            else: raise ValueError("SQL 字符串或标识符未闭合")
            out.append((start,i,"literal" if c == "'" else "identifier"));continue
        i+=1
    return out


def _scan(text, keep_strings=False, keep_identifiers=False):
    out=list(text)
    for a,b,kind in lex_spans(text):
        if kind != "comment" and (keep_strings or (keep_identifiers and kind == "identifier")):continue
        for k in range(a,b):
            if text[k] != "\n":out[k]=" "
        if kind != "comment":out[a]="?"  # 保留词法位置，字符串不能伪装成语句边界
    return "".join(out)


def mask_sql(text):
    """注释与引号内容等长遮罩；保留换行及字面量位置。"""
    return _scan(text)


def strip_comments(text):
    return _scan(text, keep_strings=True)


def comment_text(text):
    """只提取真实注释，字符串中的注释标记不算。"""
    return "\n".join(text[a:b] for a,b,k in lex_spans(text) if k == "comment")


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
                        "end_line": _line_of(text, start + lead + len(body)), "terminated": not last})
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
    """按词法边界识别块；跨行 CREATE / 同行分号后 BEGIN 都不能绕过。"""
    code=mask_sql(text)
    res={"anon":[],"objects":[],"stray_slashes":[]}
    tokens=list(re.finditer(r"[A-Za-z_][\w$]*|;|/|[^\s]",code))
    region=None; start=True; awaiting=False
    for idx,t in enumerate(tokens):
        word=t.group().upper(); pos=t.start()
        if word == "/" and re.fullmatch(r"\s*/\s*",code[code.rfind("\n",0,pos)+1:code.find("\n",pos) if "\n" in code[pos:] else len(code)]):
            if region is None and not awaiting:res["stray_slashes"].append(_line_of(text,pos))
            region=None;awaiting=False;start=True;continue
        if region is None and start:
            remaining=code[pos:]
            m=_OBJECT_RE.match(remaining)
            if m:
                entry={"line":_line_of(text,pos),"kind":m.group(1).upper()};res["objects"].append(entry)
                region={"entry":entry,"depth":0,"seen":False,"anon":False}
            elif _DECLARE_RE.match(remaining) or _BEGIN_RE.match(remaining) or word == "DO":
                entry={"line":_line_of(text,pos),"ddl":False};res["anon"].append(entry)
                region={"entry":entry,"depth":0,"seen":False,"anon":True}
            awaiting=False
        if region:
            if region["anon"] and (word == "EXECUTE" or word in ("CREATE","ALTER","DROP")):region["entry"]["ddl"]=True
            if word == "BEGIN":region["depth"]+=1;region["seen"]=True
            if word == "END":
                next_word=tokens[idx+1].group().upper() if idx+1<len(tokens) else ""
                if next_word not in ("IF","LOOP","CASE","WHILE","FOR","REPEAT"):
                    region["depth"]-=1
            if word == ";" and region["seen"] and region["depth"]<=0:
                region=None;awaiting=True;start=True
        else:start=word == ";"
    return res


# ── 豁免标注 ─────────────────────────────────────────────────────────────

EXEMPT_RE = re.compile(r"sql-plain-exempt\s*[:：]\s*(\S[^\r\n]{3,})")


def exemption_reason(text):
    """脚本里 `-- sql-plain-exempt: <理由>`（须在注释里、理由 ≥4 字）→ 理由；无 → None。"""
    for line in comment_text(text).splitlines():
        m=EXEMPT_RE.search(line)
        if m:return m.group(1).strip().rstrip("*/").strip()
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
    s = mask_sql(stmt_text).strip()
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
    blob=comment_text(text)
    m=_COUNT_DECL_RE.search(blob)
    declared=int(m.group(1)) if m else None
    items=[]; mi=_ITEMS_DECL_RE.search(blob)
    if mi:
        raw=mi.group(1).strip().rstrip("*/").strip()
        for token in re.findall(r"'(?:''|[^'])*'|[^、，,；;|]+",raw):
            part=token.strip().strip("`").strip()
            if part.startswith("'") and part.endswith("'"):part=part[1:-1]
            if part and part not in items:items.append(part)
    code=strip_comments(text)
    counts={it:0 for it in items}
    if items:
        for hit in re.finditer("|".join(re.escape(it) for it in sorted(items,key=len,reverse=True)),code):counts[hit.group()]+=1
    return {"declared":declared,"items":items,"counts":counts,"actual":sum(counts.values()) if items else None}
