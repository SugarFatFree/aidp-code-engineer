#!/usr/bin/env python3
# -*- coding: utf-8 -*-
r"""「状态机模型准确性」硬核回检 — dev-logic-architect 检查项 6(Critical)。

设计目标(2026-12 下游需求):让「状态覆盖」与已有机判的「字段覆盖 / 权限覆盖」同档,
满足 AIDP 设计目标 G-DESIGN-2 的三维对等。

本脚本只做**确定性对账**,判据都是「逐字/逐条能对上」的那一半:

  设计侧(B.5)  —— Mermaid `stateDiagram-v2` 的状态节点与迁移边(含触发条件)/ 状态迁移表
  上游侧(PRD) —— 状态枚举表(编码 + 显示文本)+ 状态迁移图

【Critical(退出码 1)】
  S1 状态机章节存在但解析不出任何状态机(无图、无迁移表,只剩一句「稍后补充」)
  S2 缺状态节点  —— PRD 状态清单里的状态在设计状态机中找不到
  S3 缺迁移边    —— PRD 状态迁移图中的 (from → to) 在设计状态机中不存在
  S4 触发条件缺子条件 —— 设计触发了这条边,但触发文案是 PRD 文案的**真子串**
                     (即只是把 PRD 的「A 且 B」写成了「A」,丢掉了 B)
  S5 触发者冲突  —— PRD 的触发主体(用户 / 系统)与设计的触发主体无交集
                     (如 PRD 是「系统定时扫描」、设计写成「用户点击」)
  S6 触发条件语义相反 —— 反义词对冲突(PRD「支付成功」/ 设计「支付失败」)

【Important(仅 --json 可见,不占退出码)】
  W1 PRD 有状态清单,设计里一个状态机都没有
  W2 传了 --requirements,但上游一个状态清单都没抓到(可能指错了文档)
  W3 PRD 只有状态清单、没有迁移图 → 迁移边这一半未核验(edges_comparable=false)
  W4 迁移表里的边在状态机图中不存在(图表不一致)
  W5 设计状态机有、PRD 迁移图里没有的边(可能是设计自造,须人工确认)
  W6 A.4 枚举(关联状态机)的 label 未出现在该状态机的状态节点里
  W7 「关联状态机」点名的状态机名与所属枚举对不上(引用错对象)
  W8 状态机图的迁移边没有标注触发条件
  W9 状态迁移表缺「触发条件」列
  W10 状态机图有、状态迁移表没登记的边(图表不一致,另一个方向)
  W11 原型 manifest 声明的**交互态**(requiredStates:空态/加载/错误/成功/禁用…)既不在
      B.5 状态机节点、也不在 B.3 异常处理/错误反馈契约里(交互态可合法落在 B.3,故不判 Critical)
  W12 manifest 里除 requiredStates 外还有别的状态清单形态(如 businessStates),按普通状态比对
  W13 状态机章节**只有迁移表、没有 Mermaid 状态图**(B.5 要求「图 + 表」两者齐全)
  W14 状态机章节**只有状态图、没有状态迁移表**
  W15 同一迁移边两侧触发条件文案看不出承接关系(互不包含且无共同二字片段)→ 人工确认
      ⚠️ 刻意 Important:同一语义两侧写法差异极大(「支付网关回调成功」/「用户支付成功」),
         判死会满屏假红;「触发条件与 PRD 不一致判 fail」的确定性半边是 S4(丢子条件)。
  W17 PRD 状态只出现在「与该 PRD 状态清单吻合度更低」的机器里 → 可能挂错对象(不静默)
  W18 PRD 两个状态仅括号注记不同、归一后同键 → 单一设计节点会同时满足两者(可能掩盖缺状态)

⚠️ 本脚本**不做**语义判定(某条迁移该不该存在、终态定义是否合理、不可迁移约束写得全不全),
   那由 QR 子 Agent 按 `references/quality-review-checklist.md` 检查项 6 对照 PRD 逐条判。
   **脚本全绿 ≠ 检查项 6 通过。**

⚠️ 状态名按**字面**比对(归一化空白与全角括号后),不认同义词。PRD 写「未支付」、设计写
   「待支付」会被判 S2 —— 这是刻意的:状态机节点名必须与枚举 label 完全一致(检查项 10/11
   的跨文档引用口径)。确属同一状态但措辞不同时,改法是让上游/设计统一命名,⛔ 不是把本门
   放宽成模糊匹配(模糊匹配会让「缺状态」这一类重新变假绿)。

★ 与既有脚本的边界:
  · `check_enum_contract.py`(维度 11)管**枚举值定义与代码契约**;本脚本只用枚举 label 做
    状态覆盖对账,不检查代码契约。
  · `check_permission_constraint.py`(维度 40)/ `check_field_impl_inventory.py`(维度 29)分别
    管权限与字段的覆盖;本脚本管状态与迁移的覆盖。三者同一形态、对象不同,⛔ 勿合并。

用法:
    python3 check_state_machine.py <设计文档路径或目录> [--requirements <PRD 路径>] [--json] [--strict]

退出码:
    0 = 无 Critical(含 N/A 跳过);1 = 检出 Critical(--strict 下含 Important);2 = 入参或环境错。
严重度分档走 --json,不占用退出码。
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple

# ── 触发主体词表(用于 S5)。只认**明确的操作主体**,不认泛化动词。 ──
USER_ACTORS = ("用户", "管理员", "商家", "客服", "操作员", "员工", "前台", "运营")
# ⚠️ `网关` 刻意**不**在此列(第二轮审计):「支付网关回调成功」与「用户支付成功」在
#    业务上语义等价(网关只是用户支付的技术落地),把它判成「系统主体」会让 S5 假红 ——
#    docstring 里 W15 的等价举例正是这两个。`回调` 保留(「用户支付成功」本身不含回调)。
SYS_ACTORS = ("系统", "定时", "计划任务", "超时", "回调", "批处理", "自动",
              "后台", "任务队列", "队列", "调度", "守护进程", "扫描")

# ⚠️ 状态机章节标题判定必须两头都对(2026-12 独立审计 C3 实测):
#    · 写得太窄(如只认「以状态机结尾」):「B.5 状态流转」「状态机设计与流程」「状态变更规则」
#      这些**真实**章节标题整块不被识别 → 其中的迁移表被当普通表丢弃,S2 永远不跑(假绿);
#    · 写得太宽(如「含『状态机』」):「(A.3 / B.2 / 表结构 / 枚举 / 状态机)」「每个表行……状态机
#      必须标注精确位置」「检查项 6:状态机模型准确性」这些**列举性**标题也被当成章节 → 假 Critical。
#    故:含状态机类词 **且** 不是列举性标题。「状态迁移表」这类子标题不算独立机器章节
#    (它归到外层章节,与图合并成同一台,避免图/表各成一台而误报 W13/W14)。
MACHINE_KW_RE = re.compile(r"状态(?:机|流转|图|变更|管理)")
# 「状态迁移表/迁移规则/迁移说明」是**子段落**而不是机器章节
TABLE_SUBHEADING_RE = re.compile(r"迁移(?:表|规则|说明|明细)|^状态迁移$")
MACHINE_LISTY_RE = re.compile(r"[/／]|检查项|维度|核心原则|每个|每行|表行|条目级")
# S1(Critical「章节在但解析不出状态机」)用**更窄**的一档:只认「状态机/状态流转/状态迁移/状态图」,
# 不认「状态管理」这类可能只是字段说明的章节 —— 避免把「用户状态管理」判成 Critical 假红。
S1_HEADING_RE = re.compile(r"状态(?:机|流转|迁移|图)")


GENERIC_PART_RE = re.compile(
    r"^(?:状态机|状态图|状态流转图|状态迁移图|状态迁移表|状态机模型|状态图与迁移表|"
    r"状态说明|状态设计|状态流转设计|状态变更规则|状态管理)$")


def _is_generic_part(title: str) -> bool:
    """标题去掉 B.x 编号与括注后是**通用部件名**(无业务对象前缀)即 True。"""
    t = re.sub(r"^[A-Z]?\.?\d+(?:\.\d+)*\s*", "", title).strip()
    t = re.sub(r"[(（].*?[)）]", "", t).strip()
    return bool(GENERIC_PART_RE.match(t))


def _is_machine_heading(title: str) -> bool:
    t = re.sub(r"[(（].*?[)）]", "", title).strip()
    if not MACHINE_KW_RE.search(t) or MACHINE_LISTY_RE.search(t):
        return False
    return not TABLE_SUBHEADING_RE.search(_machine_name(t))


HEADING_RE = re.compile(r"^(#{1,6})[ \t]+(.*)$")
FENCE_RE = re.compile(r"^\s*(```|~~~)")
EDGE_RE = re.compile(r"^\s*([^\s:{}]+)\s*-->\s*([^\s:{}]+)\s*(?::\s*(.*))?$")
# `state "显示名" as ALIAS`(合法 Mermaid 别名写法,审计 I7:不认会把整台机器判成缺状态)
STATE_ALIAS_RE = re.compile(r'^\s*state\s+"([^"]+)"\s+as\s+(\S+)\s*$')
STATE_DECL_RE = re.compile(r"^\s*state\s+(?:\"([^\"]+)\"|([^\s{]+))\s*(?:\{)?\s*$")
SKIP_DIAGRAM_RE = re.compile(r"^\s*(note|direction|classDef|class|end)\b", re.IGNORECASE)
LINK_RE = re.compile(r"关联状态机")
QUOTED_RE = re.compile(r"[\"“]([^\"”]+)[\"”]")


def find_md_files(path: Path) -> List[Path]:
    if path.is_file():
        # ⚠️ 单文件也必须是 .md(全仓统一口径):非 .md → 空列表 → 调用方 exit 2,
        #    ⛔ 不得静默放行(路径手滑成 .txt 时 rc=0 是假绿)。
        return [path] if path.suffix.lower() == ".md" else []
    if path.is_dir():
        return sorted(p for p in path.rglob("*.md") if p.is_file())
    return []


def _norm(s: str) -> str:
    s = s.replace("（", "(").replace("）", ")")
    return re.sub(r"[\s`*]", "", s).strip()


def _norm_keep_space(s: str) -> str:
    """只去反引号/粗体,保留空白(用于 `and` 这类需要词边界的判断)。"""
    s = s.replace("（", "(").replace("）", ")")
    return re.sub(r"[`*]", "", s).strip()


def _state_key(s: str) -> str:
    """状态名归一:去空白/反引号/粗体、全角括号转半角、**去掉括号注记**、去尾部标点。

    ⚠️ 只剥**括号注记**(`待支付(初始态)` → `待支付`),⛔ 不做 `已退款中` ⊃ `已退款` 这类
       子串吸收 —— 那会让「PRD 有『已退款』、设计只有『已退款中』」判成已覆盖(假绿),
       与 docstring「按字面比对」的口径直接冲突(2026-12 自查实测踩到)。
    """
    s = _norm(s)
    s = re.sub(r"\([^()]*\)", "", s)
    return s.strip("。.;；,，")


def split_row(line: str) -> List[str]:
    s = line.strip()
    if s.startswith("|"):
        s = s[1:]
    if s.endswith("|"):
        s = s[:-1]
    # ⚠️ 按**未转义**的 `|` 切列:格内按 GFM 写了 `\|` 时裸 split 会多切一格、
    #    导致列错位(第二轮审计;同 check_permission_constraint.py 的口径)。
    return [c.strip() for c in ESCAPED_PIPE_RE.split(s)]


ESCAPED_PIPE_RE = re.compile(r"(?<!\\)\|")


def is_separator_row(cells: List[str]) -> bool:
    if not cells or all(c.strip() == "" for c in cells):
        return False
    return all(re.fullmatch(r":?-{1,}:?", c.replace(" ", "")) for c in cells if c != "")


def iter_tables(lines: List[str], in_code: List[bool]) -> List[Dict]:
    """扫出全部 GFM 表。表头下一行必须是分隔行,否则散文里的「|」行会被误认。"""
    tables, i, n = [], 0, len(lines)
    while i < n:
        if in_code[i] or "|" not in lines[i]:
            i += 1
            continue
        cells = split_row(lines[i])
        if len(cells) < 2 or is_separator_row(cells):
            i += 1
            continue
        if i + 1 >= n or not is_separator_row(split_row(lines[i + 1])):
            i += 1
            continue
        rows, j = [], i + 2
        while j < n and "|" in lines[j] and not in_code[j]:
            r = split_row(lines[j])
            if is_separator_row(r) or all(c.strip() == "" for c in r):
                j += 1
                continue
            rows.append({"line": j + 1, "cells": r})
            j += 1
        tables.append({"header_line": i + 1, "header": cells, "rows": rows})
        i = j
    return tables


def fence_flags(lines: List[str]) -> Tuple[List[bool], List[Tuple[int, int, str]]]:
    """行是否在代码围栏内 + 每个围栏块的 (起行下标, 结束行下标, 语言)。"""
    in_code = [False] * len(lines)
    blocks: List[Tuple[int, int, str]] = []
    start, lang = None, ""
    for i, ln in enumerate(lines):
        if FENCE_RE.match(ln):
            if start is None:
                start, lang = i, ln.strip()[3:].strip().lower()
                in_code[i] = True
                continue
            blocks.append((start, i, lang))
            in_code[i], start = True, None
            continue
        in_code[i] = start is not None
    if start is not None:          # 未闭合的围栏按到文末处理
        blocks.append((start, len(lines) - 1, lang))
    return in_code, blocks


def heading_above(lines: List[str], idx: int) -> Tuple[str, int]:
    """idx 行之前最近的非围栏标题文本及行号。"""
    in_code, _ = fence_flags(lines)
    for i in range(idx - 1, -1, -1):
        if in_code[i]:
            continue
        m = HEADING_RE.match(lines[i])
        if m:
            return m.group(2).strip(), i + 1
    return "", 0


def col_index(cells: List[str], want) -> Optional[int]:
    for idx, c in enumerate(cells):
        if want(_norm(c)):
            return idx
    return None


def _cell(row: Dict, idx: Optional[int]) -> str:
    if idx is None:
        return ""
    cells = row["cells"]
    return cells[idx].strip() if idx < len(cells) else ""


def _machine_name(text: str) -> str:
    name = re.sub(r"^B\.\d+\s*", "", text).strip()
    name = re.sub(r"^[A-Z]\d*\s*[:：]\s*", "", name)
    return name or "状态机"


def parse_diagram(body: List[str], first_line: int) -> Dict:
    """解析一个 Mermaid stateDiagram-v2 块,返回状态集合 + 边表。

    边的条目分两侧记录:diagram_trigger(图上的标注)/ table_trigger(迁移表里的)。
    ⚠️ 必须分开:W8 判的是「**图上**没标触发条件」。若先用表里的值补上,图上漏标注
       就永远测不出来(变异测试实测踩到)。

    `state "待支付" as PENDING` 的别名写法:建 别名→显示名 映射,边按**显示名**记
    (审计 I7:不认别名会把合法 Mermaid 判成缺状态)。
    """
    states: Set[str] = set()
    aliases: Dict[str, str] = {}
    edges: Dict[Tuple[str, str], Dict] = {}
    for k, raw in enumerate(body):
        line = raw.strip()
        if not line or SKIP_DIAGRAM_RE.match(line):
            continue
        am = STATE_ALIAS_RE.match(line)
        if am:
            display, alias = _state_key(am.group(1)), am.group(2).strip()
            aliases[alias] = display
            if display and display != "[*]":
                states.add(display)
            continue
        m = STATE_DECL_RE.match(line)
        if m:
            name = _state_key(m.group(1) or m.group(2) or "")
            if name and name != "[*]":
                states.add(name)
            continue
        if "-->" not in line:
            continue
        m = EDGE_RE.match(line)
        if not m:
            continue
        # ⚠️ 终态/初始伪状态必须在**归一化之前**判:`_norm` 会去掉 `*`,把 `[*]` 变成 `[]`,
        #    于是 `s != "[*]"` 永远成立、每条 `--> [*]` 都被当成一条无触发条件的真实边。
        raw_a, raw_b = m.group(1).strip(), m.group(2).strip()
        trigger = (m.group(3) or "").strip()
        if raw_a == "[*]" or raw_b == "[*]":
            continue                       # 初始/终态伪迁移不参与状态与边对账
        a = _state_key(aliases.get(raw_a, raw_a))
        b = _state_key(aliases.get(raw_b, raw_b))
        for s in (a, b):
            if s:
                states.add(s)
        entry = edges.setdefault(
            (a, b), {"diagram_trigger": "", "table_trigger": "", "line": first_line + k})
        entry["in_diagram"] = True
        if trigger and not entry["diagram_trigger"]:
            entry["diagram_trigger"] = trigger
    return {"states": states, "edges": edges,
            "diagram_edge_keys": {k for k, v in edges.items() if v.get("in_diagram")}}


FROM_STATE_RE = re.compile(r"^(?:从|起始|源|前置|当前|初始|原)")
TO_STATE_RE = re.compile(r"^(?:到|至|目标|目的|后置|下一|新)")


def parse_transition_table(table: Dict) -> Optional[Dict]:
    """识别「状态迁移表」:表头含 从/到 两列(变体:起始/目标、源/目的…)。

    审计 I3:只认「从*状态/到*状态」会把「起始状态|目标状态」的合规表判成不存在,
    进而报 S1 Critical(假红);这里放宽到常见同义词。
    """
    fi = col_index(table["header"], lambda c: ("状态" in c) and FROM_STATE_RE.match(c))
    ti = col_index(table["header"], lambda c: ("状态" in c) and TO_STATE_RE.match(c))
    if fi is None or ti is None:
        return None
    tri = col_index(table["header"], lambda c: "触发条件" in c or c == "触发" or "条件" in c)
    aci = col_index(table["header"], lambda c: "操作者" in c or "操作人" in c or "触发方" in c)
    rows = []
    for row in table["rows"]:
        a, b = _state_key(_cell(row, fi)), _state_key(_cell(row, ti))
        if not a or not b:
            continue
        rows.append({"from": a, "to": b, "line": row["line"],
                     "trigger": _cell(row, tri), "actor": _cell(row, aci)})
    return {"rows": rows, "has_trigger_col": tri is not None,
            "has_actor_col": aci is not None, "line": table["header_line"]}


def parse_enum_table(table: Dict) -> Optional[Dict]:
    """状态枚举表:显示名列(label/显示文本/显示名/状态名称/名称…)。审计 I3 放宽列名。"""
    li = col_index(table["header"], lambda c: "显示文本" in c or c == "label" or "显示名" in c
                   or c == "名称" or "状态名称" in c or c == "状态名")
    if li is None:
        return None
    ci = col_index(table["header"], lambda c: "状态编码" in c or c.startswith("编码")
                   or c in ("code", "编码(code)"))
    labels = [(_cell(r, li), r["line"]) for r in table["rows"] if _cell(r, li)]
    return {"labels": labels, "line": table["header_line"]}


def is_state_enum_table(header: List[str], heading: str) -> bool:
    if not any("显示文本" in _norm(c) or _norm(c) == "label" or "显示名" in _norm(c)
               or _norm(c) in ("名称", "状态名称", "状态名") for c in header):
        return False
    return "状态" in heading or any("状态编码" in _norm(c) for c in header)


def trigger_actors(text: str) -> Set[str]:
    actors: Set[str] = set()
    if any(t in text for t in USER_ACTORS):
        actors.add("用户")
    if any(t in text for t in SYS_ACTORS):
        actors.add("系统")
    return actors


def trigger_clauses(text: str) -> List[str]:
    # 分隔符:或/且/、/+/并且/或者/中文逗号/英文 and(第二轮审计:只认前五种会漏报丢子条件)
    # ⚠️ 先保留空白切分(否则 `\band\b` 永远无法匹配),再对每个子句归一。
    parts = re.split(r"\s*(?:或者|或|且|并且|、|\+|，|,|\band\b)\s*", _norm_keep_space(text))
    return [p for p in (_norm(x) for x in parts) if len(p) >= 2]


def _bigrams(text: str) -> Set[str]:
    return {text[i:i + 2] for i in range(len(text) - 1)}


def _strip_actors(text: str) -> str:
    s = _norm(text)
    for w in USER_ACTORS + SYS_ACTORS:
        s = s.replace(w, "")
    return s


def _same_action(a: str, b: str) -> bool:
    """去主体后共同二字片段 ≥2 → 视为同一触发动作(用于 S5 的等价写法豁免)。"""
    ba, bb = _bigrams(_strip_actors(a)), _bigrams(_strip_actors(b))
    return len(ba & bb) >= 2


# 互为反义的触发结果词(用于 S6)。**刻意只收这几对**语义互斥、且几乎不会同时出现的组合;
# 加宽会把它变成语义判断(「支付成功」与「退款成功」都含「成功」但讲的是不同事)。
ANTONYM_PAIRS = (("成功", "失败"), ("成功", "超时"), ("支付", "取消"), ("确认", "拒绝"))


def antonym_conflict(prd_text: str, design_text: str) -> Optional[str]:
    p, d = _norm(prd_text), _norm(design_text)
    for a, b in ANTONYM_PAIRS:
        if a in p and b in d and a not in d:
            return f"{a} → {b}"
        if b in p and a in d and b not in d:
            return f"{b} → {a}"
    return None


def _matches(want: str, have: Set[str]) -> bool:
    """状态名**字面**比对(两侧都已 `_state_key` 归一)。⛔ 不做子串包含,
    否则「已退款」会被「已退款中」掩盖 —— 见 `_state_key` 的注释。"""
    return want in have


class Doc:
    """一份文档的解析视图。"""

    def __init__(self, path: Path, root: Path, text: str):
        self.path, self.root = path, root
        try:
            self.rel = str(path.relative_to(root))
        except ValueError:
            self.rel = path.name
        self.lines = text.splitlines()
        self.in_code, self.blocks = fence_flags(self.lines)
        self.tables = iter_tables(self.lines, self.in_code)


def section_keys(doc: Doc) -> List[Optional[int]]:
    """逐行给出「所属状态机章节」的标题行号(没有则为 None)。

    ⚠️ 归属判据必须是**章节**而非「前一台还没配表的机器」(审计 C4 实测:表会被吸到
       上一章节的机器,或把下一章节的业务表吞进来、把「表在图前」的合规章节拆成两台)。
    ⚠️ **子标题必须继承外层章节**(第二轮审计实测):首版遇任何标题就复位为 None,于是
       `### 状态迁移表` / `### 设计说明` 这类子标题会把图与表拆到两个 section、各自成一台
       机器 → 合规章节报 W13+W14,且图表一致性(W4/W10)因两台机器而整段不跑。
       正确判据是**按标题层级**:遇到 `级别 <= 当前状态机章节级别` 的标题才复位。
    """
    keys: List[Optional[int]] = []
    current: Optional[int] = None
    current_level = 0
    for i, ln in enumerate(doc.lines):
        if not doc.in_code[i]:
            m = HEADING_RE.match(ln)
            if m:
                level = len(m.group(1))
                if _is_machine_heading(m.group(2)):
                    # 无业务前缀的通用部件标题(「### 状态图」「### 状态机模型」)是**子标题**,
                    # 更深时继承外层;带业务前缀(「### 订单状态机」)或同级/更高级 → 另起一章。
                    if current is None or level <= current_level or not _is_generic_part(m.group(2)):
                        current, current_level = i + 1, level
                elif current is not None and level <= current_level:
                    current, current_level = None, 0
        keys.append(current)
    return keys


def parse_design(doc: Doc, findings: List[Dict]) -> List[Dict]:
    keys = section_keys(doc)
    by_section: Dict[Optional[int], Dict] = {}

    def machine_at(sec: Optional[int], line: int, heading: str, hline: int) -> Dict:
        m = by_section.get(sec)
        if m is None:
            m = {"name": _machine_name(heading) if sec else "状态机",
                 "line": line, "heading_line": hline, "states": set(), "edges": {},
                 "diagram_edge_keys": set(), "diagram_block": False, "table": None}
            by_section[sec] = m
        return m

    for s, e, lang in doc.blocks:
        if lang != "mermaid":
            continue
        body = doc.lines[s + 1:e]
        if not any(x.strip() == "stateDiagram-v2" for x in body):
            continue
        sec = keys[s] if s < len(keys) else None
        heading, hline = "", 0
        if sec:
            heading = HEADING_RE.match(doc.lines[sec - 1]).group(2).strip()
            hline = sec
        parsed = parse_diagram(body, s + 1)
        m = machine_at(sec, s + 1, heading, hline)
        m["states"] |= parsed["states"]
        m["diagram_block"] = True
        for k, v in parsed["edges"].items():
            entry = m["edges"].setdefault(
                k, {"diagram_trigger": "", "table_trigger": "", "line": v["line"], "actor": ""})
            if v["diagram_trigger"] and not entry["diagram_trigger"]:
                entry["diagram_trigger"] = v["diagram_trigger"]
            entry["in_diagram"] = True
            m["diagram_edge_keys"].add(k)

    for tb in doc.tables:
        parsed = parse_transition_table(tb)
        if parsed is None:
            continue
        sec = keys[tb["header_line"] - 1] if tb["header_line"] - 1 < len(keys) else None
        heading = HEADING_RE.match(doc.lines[sec - 1]).group(2).strip() if sec else ""
        if sec is None:
            # ⚠️ 不在任何状态机章节里的「从/到」表：首版允许「表头含 触发条件/操作者/副作用」
            #    就认成一台 machine(name="状态机")、状态并入全局并集 —— 于是**普通业务表**
            #    （如审计日志的「从状态/到状态」）能把 S2 缺状态悄悄补齐（第二轮审计 Critical 假绿）。
            #    现在一律跳过：它们不是迁移表，⛔ 不并入任何状态集合。
            continue
        m = machine_at(sec, tb["header_line"], heading, sec or 0)
        if not parsed["has_trigger_col"]:
            findings.append({"code": "W9", "level": "Important", "file": doc.rel,
                             "line": parsed["line"],
                             "msg": "状态迁移表缺「触发条件」列 —— 迁移触发条件无法登记,"
                                    "检查项 6 的「触发条件一致性」无从核对"})
        if m["table"] is not None:
            # 同一章节出现多张迁移表:合并(后出现的并进第一张),⛔ 不新建第二台机器
            m["table"]["rows"].extend(parsed["rows"])
        else:
            m["table"] = parsed
        for r in parsed["rows"]:
            m["states"].update((r["from"], r["to"]))
            entry = m["edges"].setdefault(
                (r["from"], r["to"]),
                {"diagram_trigger": "", "table_trigger": "", "line": r["line"], "actor": ""})
            if r["trigger"] and not entry["table_trigger"]:
                entry["table_trigger"] = r["trigger"]
            if r["actor"] and not entry.get("actor"):
                entry["actor"] = r["actor"]

    machines = list(by_section.values())

    for m in machines:
        tb = m["table"]
        if not tb:
            continue
        diagram_keys = m["diagram_edge_keys"]
        for r in tb["rows"]:
            if diagram_keys and (r["from"], r["to"]) not in diagram_keys:
                findings.append({"code": "W4", "level": "Important", "file": doc.rel,
                                 "line": r["line"],
                                 "msg": f"迁移表登记了「{r['from']} → {r['to']}」,但状态机图中没有这条边 —— "
                                        f"图与表必须一致"})
        row_pairs = {(r["from"], r["to"]) for r in tb["rows"]}
        for (a, b) in diagram_keys:
            entry = m["edges"].get((a, b), {})
            if not entry.get("diagram_trigger"):
                findings.append({"code": "W8", "level": "Important", "file": doc.rel,
                                 "line": entry.get("line", m["line"]),
                                 "msg": f"状态机图迁移「{a} → {b}」未标注触发条件"})
            # ⚠️ 必须**有序**比较(审计 I1:用集合相等时「A→B」与「B→A」被当成同一条,
            #    W10 方向被抹平 —— 表里只登记了反向边却没登记正向边,不报)。
            if (a, b) not in row_pairs:
                findings.append({"code": "W10", "level": "Important", "file": doc.rel,
                                 "line": entry.get("line", m["line"]),
                                 "msg": f"状态机图有「{a} → {b}」,但状态迁移表未登记 —— "
                                        f"图与表必须一致(表是下游取迁移清单的唯一落点)"})

    # B.5 要求「状态机图 + 迁移表」两者齐全。判定「有没有图」用**块存在**而非真实边数
    # (审计 M3:只有 `[*]` 伪迁移的图会被误报成「无图」)。
    for m in machines:
        has_diagram = m["diagram_block"]
        has_table = m["table"] is not None
        if has_table and not has_diagram:
            findings.append({"code": "W13", "level": "Important", "file": doc.rel,
                             "line": m["line"],
                             "msg": f"状态机「{m['name']}」只有状态迁移表、没有 Mermaid 状态图 —— "
                                    f"B.5 要求图与表同时产出(图给全景,漏图时无法快速核对整体形态)"})
        elif has_diagram and not has_table:
            findings.append({"code": "W14", "level": "Important", "file": doc.rel,
                             "line": m["line"],
                             "msg": f"状态机「{m['name']}」只有状态图、没有状态迁移表 —— "
                                    f"下游(自测用例/验收)从表取迁移清单,缺表则机器无从消费"})
    return machines


def s1_headings(docs: List[Doc]) -> List[Dict]:
    """存在 **S1 级**状态机章节标题(状态机/状态流转/状态迁移/状态图)的文档位置。

    ⚠️ 只作为「全局一台状态机都没有」时的**候选**;S1 的判定在主流程里**全局**做
       (审计 I8:多册拆分时 B.5 标题与图分属两个文件,按文件判会假红)。
    """
    hits: List[Dict] = []
    for doc in docs:
        for i, ln in enumerate(doc.lines):
            if doc.in_code[i]:
                continue
            m = HEADING_RE.match(ln)
            if m and S1_HEADING_RE.search(re.sub(r"[(（].*?[)）]", "", m.group(2))):
                hits.append({"file": doc.rel, "line": i + 1, "title": m.group(2).strip()})
    return hits


def parse_prd(docs: List[Doc]) -> Dict:
    states: Dict[str, Tuple[str, int]] = {}
    edges: Dict[Tuple[str, str], List[Dict]] = {}
    collisions: List[Tuple[str, str, str]] = []
    prev_label: Dict[str, str] = {}
    has_list = False
    for doc in docs:
        for tb in doc.tables:
            heading, _ = heading_above(doc.lines, tb["header_line"] - 1)
            if is_state_enum_table(tb["header"], heading):
                parsed = parse_enum_table(tb)
                if parsed and parsed["labels"]:
                    has_list = True
                    for label, line in parsed["labels"]:
                        key = _state_key(label)
                        prev = states.get(key)
                        # 第二轮审计:剥括号会让「已退款(全额)」「已退款(部分)」塌缩成同一键,
                        # 单一设计节点同时满足两者 → S2 被掩盖。记下来交主流程报 Important。
                        if prev is not None and _norm(label) != _norm(key):
                            collisions.append((prev_label[key], label, key))
                        if key not in states:
                            states[key] = (doc.rel, line)
                            prev_label[key] = label
            # 审计 I2 + 第二轮审计:PRD 常用「从状态|到状态」表表达迁移。只要表头认得出
            # 从/到状态,且**有触发条件列 或 章节/表头含 迁移/流转/状态机**,就纳入边集合
            # (只有「从/到 + 说明」的迁移表同样要参与 S3,否则整半静默不跑)。
            tparsed = parse_transition_table(tb)
            if tparsed is not None:
                # PRD 里出现「从状态|到状态」表本身即强信号(第二轮审计:要求必须有触发条件列
                # 会让「从/到 + 说明」的迁移表整半不跑,S3 静默失效)。
                for r in tparsed["rows"]:
                    edges.setdefault((r["from"], r["to"]), []).append(
                        {"trigger": r["trigger"], "file": doc.rel, "line": r["line"]})
        for s, e, lang in doc.blocks:
            if lang != "mermaid" or not any(
                    x.strip() == "stateDiagram-v2" for x in doc.lines[s + 1:e]):
                continue
            parsed = parse_diagram(doc.lines[s + 1:e], s + 1)
            for k, v in parsed["edges"].items():
                trig = v["diagram_trigger"] or v["table_trigger"]
                edges.setdefault(k, []).append({"trigger": trig, "file": doc.rel,
                                                "line": v["line"]})
            # ⚠️ mermaid 状态**始终**并入(第二轮审计 Critical 假红):首版用全局 `has_list`
            #    开关,只要 PRD 任意一张状态枚举表命中(如无关的「登录状态 在线/离线」),
            #    真实生命周期状态就被整段丢弃 → 设计被误判缺状态。
            #    `setdefault` 幂等,表里已有的键不会被图覆盖。
            for st in parsed["states"]:
                states.setdefault(st, (doc.rel, s + 1))
    return {"states": states, "edges": edges, "has_list": has_list,
            "collisions": collisions}


def reconcile(machines: List[Dict], prd: Dict,
              findings: List[Dict], design_rel: str) -> None:
    all_states: Set[str] = set()
    all_edges: Dict[Tuple[str, str], List[Dict]] = {}
    for m in machines:
        all_states |= m["states"]
        for k, v in m["edges"].items():
            all_edges.setdefault(k, []).append({**v, "machine": m["name"]})

    # ⚠️ 设计里一台状态机都没有时,**只报 W1、不逐状态报 S2**(同 U1/E1/Z1 的取舍:
    #    「整块没做」判一条 Important,存量设计不会被逐状态判死;维度结论仍按不通过判)。
    if not machines:
        return

    # 第二轮审计:单「全局并集」会让 A 机器的缺状态被 B 机器碰巧同名节点掩盖。
    # 取并集会漏报,取单台会误报(PRD 常合并多个对象的状态清单) —— 两者都不可接受,
    # 故:**并集里都找不到**才判 S2;并集里有、但没有任何一台同时含另外两个以上 PRD 状态
    # 的机器含它 → 报 W17(Important)交人工确认是否挂错对象。这样缺状态永不静默。
    def machine_has(st: str) -> List[Dict]:
        return [m for m in machines if _matches(st, m["states"])]

    # 每台机器覆盖了多少个 PRD 状态(用于判断「哪个对象」)
    prereq = {id(m): sum(1 for st in prd["states"] if _matches(st, m["states"])) for m in machines}
    primary = max(machines, key=lambda m: prereq[id(m)]) if machines else None

    for st, (f, ln) in prd["states"].items():
        if not _matches(st, all_states):
            findings.append({"code": "S2", "level": "Critical", "file": f, "line": ln,
                             "msg": f"PRD 状态「{st}」在设计状态机中找不到状态节点"
                                    f"(设计节点: {'/'.join(sorted(all_states)) or '无'})"})
            continue
        holders = machine_has(st)
        if primary is not None and primary not in holders and prereq[id(primary)] >= 3:
            findings.append({"code": "W17", "level": "Important", "file": f, "line": ln,
                             "msg": f"PRD 状态「{st}」只在状态机「{holders[0]['name']}」里出现,"
                                    f"而与该 PRD 状态清单吻合度最高的是「{primary['name']}」"
                                    f"(覆盖 {prereq[id(primary)]} 个状态)—— 请确认是否挂错了对象"})

    def _trigger_of(entries: List[Dict]) -> List[str]:
        return [e["diagram_trigger"] or e["table_trigger"]
                for e in entries if (e["diagram_trigger"] or e["table_trigger"])]

    design_real = [k for k in all_edges if "[*]" not in k]
    for (a, b), items in prd["edges"].items():
        if "[*]" in (a, b):
            continue
        hit = next((k for k in design_real
                    if _matches(a, {k[0]}) and _matches(b, {k[1]})), None)
        if hit is None:
            src = items[0]
            findings.append({"code": "S3", "level": "Critical", "file": src["file"],
                             "line": src["line"],
                             "msg": f"PRD 迁移边「{a} → {b}」在设计状态机中不存在"})
            continue
        d_triggers = _trigger_of(all_edges[hit])
        matched_any = False
        for item in items:
            pt = _norm(item["trigger"])
            if not pt:
                continue
            # W15:文案完全不同(互不包含、无共同 2 字片段)→ 可能写错边,交 QR 人工确认。
            # ⚠️ 刻意判 Important 不判 Critical:同一条语义在两侧的写法差异极大
            #    (「支付网关回调成功」/「用户支付成功」语义等价),判死会满屏假红。
            same = any(_norm(dt) and (_norm(dt) in pt or pt in _norm(dt)) for dt in d_triggers)
            if d_triggers and not same and not (set(_bigrams(pt)) &
                                                {b for dt in d_triggers for b in _bigrams(_norm(dt))}):
                findings.append({"code": "W15", "level": "Important", "file": item["file"],
                                 "line": item["line"],
                                 "msg": f"PRD 迁移「{a} → {b}」触发条件「{item['trigger']}」"
                                        f"与设计的「{'/'.join(d_triggers)}」看不出承接关系 —— "
                                        f"请人工确认是否把边写成了另一条"})
            # S6:反义冲突(PRD「支付成功」、设计「支付失败」)。这是**确定可判**的不一致,
            #    故判 Critical;词表刻意窄(见 ANTONYM_PAIRS),避免把语义差异当违规。
            for dt in d_triggers:
                conflict = antonym_conflict(item["trigger"], dt)
                if conflict:
                    findings.append({"code": "S6", "level": "Critical", "file": item["file"],
                                     "line": item["line"],
                                     "msg": f"PRD 迁移「{a} → {b}」触发条件「{item['trigger']}」"
                                            f"与设计的「{dt}」语义相反({conflict})"})
                    break
            for dt in d_triggers:
                ndt = _norm(dt)
                if not ndt or ndt == pt or ndt not in pt or len(ndt) >= len(pt):
                    continue
                # ⚠️ 只有 PRD 触发条件**本身是多子句**(或/且/、/+ 切出 ≥2 段)时,「设计是它的
                #    真子串」才等于「丢了子条件」。审计 I4:PRD「用户支付成功」→ 设计「支付成功」
                #    只是省了主语,按整句判 lost 会误报「丢失子条件: 用户支付成功」。
                clauses = trigger_clauses(item["trigger"])
                if len(clauses) < 2:
                    continue
                lost = [c for c in clauses if c not in ndt]
                if lost:
                    findings.append({"code": "S4", "level": "Critical", "file": item["file"],
                                     "line": item["line"],
                                     "msg": f"PRD 迁移「{a} → {b}」触发条件为「{item['trigger']}」,"
                                            f"设计只写「{dt}」,丢失子条件: {'、'.join(lost)}"})
                    break
            # S5 只看**触发文案**一侧(审计 C2:并入「操作者」列会把真实主体冲突掩盖掉)。
            # ⚠️ 也刻意**不**反过来判「操作者列与触发文案矛盾」——「用户支付成功」由系统回调落地
            #    是常见合规写法,按矛盾判会假红一片。
            pa = trigger_actors(item["trigger"])
            da: Set[str] = set()
            for dt in d_triggers:
                da |= trigger_actors(dt)
            # ⚠️ 「支付网关回调成功」与「用户支付成功」主体词不同但语义等价(网关是用户支付的
            #    技术落地)。去主体后共同二字片段 ≥2 即视为同一触发,不判 S5(第二轮审计假红)。
            if pa and da and not (pa & da) and not any(
                    _same_action(item["trigger"], dt) for dt in d_triggers):
                findings.append({"code": "S5", "level": "Critical", "file": item["file"],
                                 "line": item["line"],
                                 "msg": f"PRD 迁移「{a} → {b}」的触发主体是「{'/'.join(sorted(pa))}」,"
                                        f"设计写成「{'/'.join(sorted(da))}」—— 触发者冲突"})

    if prd["edges"]:
        prd_real = [k for k in prd["edges"] if "[*]" not in k]
        for (a, b), items in all_edges.items():
            if "[*]" in (a, b):
                continue
            if not any(_matches(a, {p[0]}) and _matches(b, {p[1]}) for p in prd_real):
                findings.append({"code": "W5", "level": "Important", "file": design_rel,
                                 "line": items[0].get("line", 0),
                                 "msg": f"设计状态机有「{a} → {b}」,但 PRD 迁移图中没有 —— "
                                        f"请确认是设计补充(需登记来源)还是自造"})


def check_enum_links(doc: Doc, machines: List[Dict], findings: List[Dict]) -> None:
    """A.4 枚举若声明了「关联状态机」,其 label 必须都出现在该状态机节点里。"""
    for tb in doc.tables:
        heading, _ = heading_above(doc.lines, tb["header_line"] - 1)
        if "状态" not in heading:
            continue
        parsed = parse_enum_table(tb)
        if not parsed or not parsed["labels"]:
            continue
        enum_name = re.sub(r"[(（].*?[)）]", "", re.sub(r"^[#\s]*", "", heading)).strip()
        # 找该枚举表之后、下一个标题之前的「关联状态机」行
        nxt = next((i for i in range(tb["header_line"], len(doc.lines))
                    if HEADING_RE.match(doc.lines[i]) and not doc.in_code[i]), len(doc.lines))
        link = next((i for i in range(tb["header_line"], nxt)
                     if not doc.in_code[i] and LINK_RE.search(doc.lines[i])), None)
        if link is None:
            continue
        quoted = QUOTED_RE.search(doc.lines[link])
        if not quoted:
            continue
        target = _norm(quoted.group(1))
        base = target
        for suf in ("状态流转图", "状态机模型", "状态机", "状态图"):
            if base.endswith(suf):
                base = base[: -len(suf)]
                break
        enum_base = _norm(enum_name)
        by_machine = [m for m in machines if target in _norm(m["name"])
                      or _norm(m["name"]) in target]
        resolved = base == enum_base or (base and enum_base and
                                        (base in enum_base or enum_base in base))
        if not resolved and not by_machine:
            findings.append({"code": "W7", "level": "Important", "file": doc.rel,
                             "line": link + 1,
                             "msg": f"「关联状态机」指向「{quoted.group(1)}」,但所属枚举是"
                                    f"「{enum_name}」、也找不到同名状态机 —— 引用错对象?"})
            continue
        machine = (by_machine or machines)[0] if machines else None
        if machine is None:
            continue
        # 审计 M4:多台状态机时,枚举只与**关联到的**那台比对;关联不到就不比对(不拿第一台凑数)
        if not by_machine and len(machines) > 1:
            continue
        for label, line in parsed["labels"]:
            if not _matches(_state_key(label), machine["states"]):
                findings.append({"code": "W6", "level": "Important", "file": doc.rel,
                                 "line": line,
                                 "msg": f"枚举「{enum_name}」的取值「{label}」未出现在"
                                        f"状态机「{machine['name']}」的状态节点中"})


def load_manifest(path: Path) -> Dict:
    """读原型 DESIGN-MANIFEST.json,取 requiredStates 等状态清单(任何形态都尽力兼容)。

    返回 {"required_states": [...], "other_states": {来源名: [...]} , "error": str|None}
    """
    out = {"required_states": [], "other_states": {}, "error": None}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError) as exc:
        out["error"] = str(exc)
        return out
    if not isinstance(data, dict):
        return out

    def collect(node, key, in_meta=False):
        vals = []
        if isinstance(node, dict):
            for k, v in node.items():
                if k == key:
                    # 审计 I6:裸 `states: "active"` 这类标量(常见于 meta/config)不是状态清单
                    if isinstance(v, (list, dict)):
                        vals.extend(_as_labels(v))
                elif isinstance(v, (dict, list)):
                    vals.extend(collect(v, key))
        elif isinstance(node, list):
            for x in node:
                vals.extend(collect(x, key))
        return vals

    out["required_states"] = sorted(set(collect(data, "requiredStates")))
    # ⚠️ 刻意**不收裸 `states` 键**(第二轮审计):原型 manifest 里 `components[].states`
    #    常是 UI 组件态(expanded/collapsed),当成业务状态会刷一批 W12 假红。
    #    只认语义明确的键;`states` 若确为业务状态,由调用方改写成 businessStates。
    for alt in ("businessStates", "statusEnum", "lifecycleStates"):
        got = sorted(set(collect(data, alt)))
        if got:
            out["other_states"][alt] = got
    return out


def _as_labels(v) -> List[str]:
    if isinstance(v, str):
        return [v.strip()] if v.strip() else []
    if isinstance(v, list):
        out = []
        for x in v:
            out.extend(_as_labels(x))
        return out
    if isinstance(v, dict):
        out = []
        for k in ("name", "label", "state", "value", "display"):
            if isinstance(v.get(k), str) and v[k].strip():
                out.append(v[k].strip())
        return out
    return []


def check_manifest(manifest: Dict, machines: List[Dict], findings: List[Dict],
                   design_rel: str, b3_text: str) -> None:
    all_states = reduce_states(machines)
    for s in manifest["required_states"]:
        key = _state_key(s)
        if _matches(key, all_states) or (key and key in _norm(b3_text)):
            continue
        findings.append({"code": "W11", "level": "Important", "file": design_rel, "line": 0,
                         "msg": f"原型 manifest 声明的交互态「{s}」既不在 B.5 状态机节点、"
                                f"也未出现在 B.3 异常处理/错误反馈契约中"})
    for src, items in manifest["other_states"].items():
        for s in items:
            if not _matches(_state_key(s), all_states):
                findings.append({"code": "W12", "level": "Important", "file": design_rel, "line": 0,
                                 "msg": f"manifest 的 {src} 声明了状态「{s}」,设计状态机中没有该节点"})


def b3_sections_text(docs: List[Doc]) -> str:
    """取各文档里 B.3 / 异常处理 章节的**正文**(到同级或更高级标题止)。

    ⚠️ 不能只按行含「异常」二字收:交互态清单真正落在章节**正文**里,标题下一行不含
       「异常」,按行收会一条都拿不到、W11 必然假红(实测踩到)。
    """
    chunks: List[str] = []
    for doc in docs:
        level = None
        for i, ln in enumerate(doc.lines):
            if doc.in_code[i]:
                continue
            m = HEADING_RE.match(ln)
            if m:
                lv, title = len(m.group(1)), m.group(2)
                if level is not None and lv <= level:   # 同级或更高级标题 → 本节结束
                    level = None
                if level is None and (re.search(r"B\.3(?!\d)", title) or "异常处理" in title):
                    level = lv
                continue
            if level is not None:
                chunks.append(ln)
    return "\n".join(chunks)


def scan_design(files: List[Path], root: Path
                ) -> Tuple[List[Dict], List[Doc], List[Dict], List[Dict]]:
    """返回 (状态机, 文档, 读错误, findings)。findings 只含设计侧(S1/W4/W6~W10)。"""
    findings: List[Dict] = []
    machines: List[Dict] = []
    docs: List[Doc] = []
    read_errors: List[Dict] = []
    for f in files:
        try:
            text = f.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            read_errors.append({"file": str(f), "error": str(exc)})
            continue
        doc = Doc(f, root, text)
        docs.append(doc)
        machines.extend(parse_design(doc, findings))
    for doc in docs:
        check_enum_links(doc, machines, findings)
    # ⚠️ S1 必须**全局**判(审计 I8):多册拆分时「B.5 状态机模型」标题在一册、Mermaid 图在另一册,
    #    按单文件判会把合规设计报成 S1 Critical。这里只在整次扫描**一台机器都没有**时报 S1,
    #    且只在标题是 S1 级(状态机/状态流转/状态迁移/状态图)时才报。
    if not machines:
        for hit in s1_headings(docs):
            findings.append({"code": "S1", "level": "Critical", "file": hit["file"],
                             "line": hit["line"],
                             "msg": f"「{hit['title']}」章节下(且全扫描范围)解析不出任何状态机 —— "
                                    f"需 Mermaid stateDiagram-v2 状态图或「从状态|到状态|触发条件」迁移表"})
    return machines, docs, read_errors, findings


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(
        description="检查项 6:状态机模型准确性(B.5 状态机 ↔ PRD 状态清单对账)")
    ap.add_argument("target", type=Path, help="详细设计文档文件或目录")
    ap.add_argument("--requirements", type=Path, default=None,
                    help="可选:上游研发需求(PRD)文件或目录。不传时只做设计侧自洽,"
                         "并在 --json 出 requirements_scanned:false(⛔ 不得读成通过)。")
    ap.add_argument("--manifest", type=Path, default=None,
                    help="可选:原型 DESIGN-MANIFEST.json。传入后额外核对 requiredStates"
                         "(交互态)是否落在 B.5 状态机或 B.3 异常处理里(W11/W12,Important)。")
    ap.add_argument("--json", action="store_true", help="JSON 格式输出")
    ap.add_argument("--strict", action="store_true", help="Important 也计入退出码")
    args = ap.parse_args(argv)

    if not args.target.exists():
        print(f"[错误] 设计文档路径不存在: {args.target}", file=sys.stderr)
        return 2
    files = find_md_files(args.target)
    if not files:
        print(f"[错误] 未发现可检查的 .md 文件: {args.target}", file=sys.stderr)
        return 2
    if args.requirements is not None and not args.requirements.exists():
        print(f"[错误] 上游需求路径不存在: {args.requirements}", file=sys.stderr)
        return 2
    if args.manifest is not None and not args.manifest.is_file():
        print(f"[错误] manifest 文件不存在: {args.manifest}", file=sys.stderr)
        return 2

    root = args.target if args.target.is_dir() else args.target.parent
    machines, design_docs, read_errors, findings = scan_design(files, root)
    if read_errors and not design_docs:
        for e in read_errors:
            print(f"[错误] 无法读取 {e['file']}: {e['error']}", file=sys.stderr)
        return 2

    prd_docs: List[Doc] = []
    prd = {"states": {}, "edges": {}, "has_list": False}
    if args.requirements is not None:
        rroot = args.requirements if args.requirements.is_dir() else args.requirements.parent
        for f in find_md_files(args.requirements):
            try:
                prd_docs.append(Doc(f, rroot, f.read_text(encoding="utf-8")))
            except (OSError, UnicodeDecodeError) as exc:
                read_errors.append({"file": str(f), "error": str(exc)})
        prd = parse_prd(prd_docs)

    design_rel = design_docs[0].rel if design_docs else str(args.target)
    reconcile(machines, prd, findings, design_rel)

    manifest_scanned = args.manifest is not None
    if manifest_scanned:
        manifest = load_manifest(args.manifest)
        if manifest["error"]:
            print(f"[错误] manifest 解析失败: {manifest['error']}", file=sys.stderr)
            return 2
        b3_text = b3_sections_text(design_docs)
        check_manifest(manifest, machines, findings, design_rel, b3_text)

    prd_state_count = len(prd["states"])
    sequences = [k for k in prd["edges"] if "[*]" not in k]
    edges_comparable = bool(sequences)

    if args.requirements is not None:
        if not prd["has_list"] and not prd["edges"]:
            findings.append({"code": "W2", "level": "Important", "file": str(args.requirements),
                             "line": 0,
                             "msg": "传了 --requirements,但上游一个状态枚举表/状态迁移图都没抓到 —— "
                                    "请确认路径指向了正确的 PRD(这一半未核验,不等于上游无状态机)"})
        elif prd["has_list"] and not edges_comparable:
            findings.append({"code": "W3", "level": "Important", "file": design_rel, "line": 0,
                             "msg": "上游未提供可解析的真实迁移边(无状态迁移图、或只有 [*] 伪迁移) —— "
                                    "迁移边这一半未核验(需 QR 子 Agent 对照 PRD 业务流程人工核对)"})
        for a, b, key in prd.get("collisions", []):
            findings.append({"code": "W18", "level": "Important", "file": str(args.requirements),
                             "line": 0,
                             "msg": f"PRD 状态「{a}」与「{b}」归一后同为「{key}」(仅括号注记不同)—— "
                                    f"单一设计节点会同时满足两者,可能掩盖缺状态;请确认二者是否应分开"})
        if prd_state_count and not machines:
            findings.append({"code": "W1", "level": "Important", "file": design_rel, "line": 0,
                             "msg": f"上游定义了 {prd_state_count} 个状态,但设计里没有任何状态机 —— "
                                    f"状态流转未设计"})

    criticals = [f for f in findings if f["level"] == "Critical"]
    importants = [f for f in findings if f["level"] == "Important"]
    # ⚠️ `skipped` 绝不可与 findings 并存(CLAUDE.md 不变式:QR 见 skipped 会判 N/A 把 Critical 丢掉)。
    #    审计 C1 实测:只把 criticals 算进去时,只有 Important 的扫描会 skipped=True、
    #    而 render() 遇 skipped 直接 return → W11/W2/W3 被人读输出全部吞掉。
    skipped = (not machines and not prd_state_count
               and not criticals and not importants and not read_errors)

    out = {
        "target": str(args.target),
        "passed": not criticals,
        "skipped": skipped,
        "files_scanned": len(design_docs),
        "state_machines": len(machines),
        "design_states": len(reduce_states(machines)),
        "design_edges": sum(len(m["edges"]) for m in machines),
        "requirements_scanned": args.requirements is not None,
        "manifest_scanned": manifest_scanned,
        "prd_states": prd_state_count,
        "prd_edges": sum(len(v) for v in prd["edges"].values()),
        "edges_comparable": edges_comparable,
        "critical": len(criticals),
        "important": len(importants),
        "findings": findings,
        "read_errors": read_errors,
    }
    if args.json:
        print(json.dumps(out, ensure_ascii=False, indent=2))
    else:
        render(out)
    return 1 if criticals or (args.strict and importants) else 0


def reduce_states(machines: List[Dict]) -> Set[str]:
    s: Set[str] = set()
    for m in machines:
        s |= m["states"]
    return s


def render(out: Dict) -> None:
    print(f"状态机模型准确性核验(检查项 6) — {out['target']}")
    if out["skipped"]:
        print("  ⏭️  跳过:既无状态机信号、也无上游状态清单(exit 0,不等于通过)")
        return
    print(f"  扫描文件: {out['files_scanned']}   状态机: {out['state_machines']}   "
          f"设计状态: {out['design_states']}   设计迁移: {out['design_edges']}")
    if not out["requirements_scanned"]:
        print("  ⚠️  未传 --requirements:PRD 状态/迁移覆盖这一半**没有检查**,⛔ 不得读成通过")
    else:
        print(f"  PRD 状态: {out['prd_states']}   PRD 迁移: {out['prd_edges']}   "
              f"迁移边可比对: {out['edges_comparable']}")
    if not out["findings"]:
        print("  ✅ 未发现确定性问题(语义判定仍须 QR 子 Agent 对照 PRD 人工核)")
    else:
        print(f"  ❌ Critical: {out['critical']}   🟡 Important: {out['important']}")
        for f in out["findings"]:
            loc = f"{f.get('file', '')}:{f.get('line', 0)}"
            print(f"    [{f['code']}][{f['level']}] {loc}  {f['msg']}")
    for e in out["read_errors"]:
        print(f"  ⚠️ 未能读取(未参与检查,不等于干净): {e['file']} — {e['error']}")


if __name__ == "__main__":
    sys.exit(main())
