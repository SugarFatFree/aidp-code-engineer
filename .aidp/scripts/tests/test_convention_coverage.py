#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""约定可达性与覆盖清单的回归：

· `reference/约定覆盖清单.md`：约定 1–41 逐条恰好一行；状态取值受限；引用的脚本 / hook / 函数真实存在；
  标「A/B/C」的行必须写出至少一个机器检查名，标「D」的行不得冒充有脚本（可写「未核实」）；
· `reference/light-entry.md` 的「动作 → 必读约定」对照表：只引用 1–41 的合法编号、并集覆盖 1–41、
  含约定 38 与覆盖清单指针，且不把约定全文放回 light 入口；
· 指针与登记：`core-conventions.md` 指向覆盖清单、`reference/README.md` 已登记。

编号集合以 `core-conventions.md` 的主行为准，不硬编码 41。
"""
import re
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
AIDP = REPO / ".aidp"
REF = AIDP / "reference"
COVERAGE = REF / "约定覆盖清单.md"
LIGHT = REF / "light-entry.md"
CORE = REF / "core-conventions.md"

STATUS = {"A", "B", "C", "D"}
# 清单里的脚本名在这些目录里查（hook、下发脚本、下发 SKILL 脚本、脚手架引擎脚本）
SEARCH_DIRS = [AIDP / "scripts", AIDP / "hooks", REPO / "skills" / "aidp-code-engineer" / "scripts"]
SEARCH_DIRS += sorted((AIDP / "skills").glob("*/scripts"))
TOKEN_RE = re.compile(r"`([A-Za-z0-9_\-]+\.(?:py|sh))(?:::([A-Za-z_][A-Za-z0-9_]*))?`")

_passed = _failed = 0


def check(name, cond):
    global _passed, _failed
    if cond:
        _passed += 1
        print(f"  ✅ {name}")
    else:
        _failed += 1
        print(f"  ❌ FAIL: {name}")


def _read(p):
    try:
        return p.read_text(encoding="utf-8")
    except OSError:
        return ""


def core_number_set():
    nums = set()
    for m in re.finditer(r"^(\d+)\.\s", _read(CORE), re.M):
        nums.add(int(m.group(1)))
    return nums


def find_script(name):
    for d in SEARCH_DIRS:
        p = d / name
        if p.is_file():
            return p
    return None


def coverage_rows():
    """解析清单表：{编号: (状态, 机器检查列原文)}；格式 `| N | 约定 | 状态 | 机器检查 | ... |`。"""
    rows, dup = {}, []
    for ln in _read(COVERAGE).splitlines():
        cells = [c.strip() for c in ln.strip().strip("|").split("|")]
        if len(cells) >= 4 and cells[0].isdigit():
            n = int(cells[0])
            if n in rows:
                dup.append(n)
            rows[n] = (cells[2], cells[3])
    return rows, dup


def light_table_numbers():
    text = _read(LIGHT)
    m = re.search(r"^## 3b\..*?$(.*?)(?=^## )", text, re.M | re.S)
    if not m:
        return None, text
    nums = set()
    for ln in m.group(1).splitlines():
        cells = [c.strip() for c in ln.strip().strip("|").split("|")]
        if ln.lstrip().startswith("|") and len(cells) >= 2 and re.search(r"\d", cells[1]) and not set(cells[0]) <= set("-: "):
            nums.update(int(x) for x in re.findall(r"\d+", cells[1]))
    return nums, m.group(0)


def test_coverage_doc():
    print("\n[A] 约定覆盖清单.md")
    check("清单文件存在", COVERAGE.is_file())
    rows, dup = coverage_rows()
    want = core_number_set()
    check("core-conventions 能解析出约定编号（至少 41 条，从 1 连续）", bool(want) and want == set(range(1, max(want) + 1)))
    check("编号逐条恰好一行（无遗漏、无重复）", set(rows) == want and not dup)
    bad_status = {n: s for n, (s, _) in rows.items()
                  if not s or not set(re.findall(r"[A-Za-z]+", s)) <= STATUS}
    check("状态列只取 A/B/C/D（可组合如 B/D）", not bad_status)
    missing, unreal = [], []
    for n, (s, tools) in rows.items():
        toks = TOKEN_RE.findall(tools)
        letters = set(re.findall(r"[A-Za-z]+", s))
        if letters & {"A", "B", "C"} and not toks:
            missing.append(n)
        for fname, func in toks:
            p = find_script(fname)
            if p is None:
                unreal.append(f"{n}:{fname}")
            elif func and not re.search(r"^\s*(?:async\s+)?def\s+%s\b" % re.escape(func), _read(p), re.M):
                unreal.append(f"{n}:{fname}::{func}")
    check("标 A/B/C 的行都写出了至少一个机器检查名: " + str(missing), not missing)
    check("引用的脚本 / hook / 函数真实存在: " + str(unreal), not unreal)
    d_only = [n for n, (s, tools) in rows.items() if set(re.findall(r"[A-Za-z]+", s)) == {"D"} and TOKEN_RE.search(tools)
              and "未" not in tools and "仅" not in tools]
    check("纯 D 行不得把脚本写成覆盖（需注明「仅/未」边界）: " + str(d_only), not d_only)
    check("至少一行 A（自动拦截）与一行 D（仅自觉）：状态不是全绿叙事",
          any("A" in s for s, _ in rows.values()) and any(set(re.findall(r"[A-Za-z]+", s)) == {"D"} for s, _ in rows.values()))


def test_light_entry_table():
    print("\n[B] light-entry.md 动作 → 必读约定对照表")
    nums, section = light_table_numbers()
    check("存在「## 3b.」对照表小节", nums is not None)
    if nums is None:
        return
    want = core_number_set()
    check("表内编号全部是合法约定编号", nums <= want)
    check("表的编号并集覆盖 core-conventions 全部约定: 缺 " + str(sorted(want - nums)), nums >= want)
    check("含约定 38 行（原常驻指针并入）", 38 in nums and "01_测试环境与账号.md" in section)
    check("小节指向覆盖清单与 core-conventions", "约定覆盖清单.md" in section and "core-conventions.md" in section)
    check("light-entry 不常驻约定全文（体积 ≤ 16KB）", len(_read(LIGHT).encode("utf-8")) <= 16 * 1024)


def test_pointers():
    print("\n[C] 指针与登记")
    check("core-conventions.md 指向覆盖清单", "约定覆盖清单.md" in _read(CORE))
    check("reference/README.md 登记覆盖清单", "约定覆盖清单.md" in _read(REF / "README.md"))


if __name__ == "__main__":
    test_coverage_doc()
    test_light_entry_table()
    test_pointers()
    print(f"\n══ 结果：{_passed} passed / {_failed} failed ══")
    sys.exit(1 if _failed else 0)
