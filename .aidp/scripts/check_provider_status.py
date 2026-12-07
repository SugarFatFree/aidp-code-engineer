#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""check_provider_status.py — 「参考实现」被写成「已具备能力」门（WARN 级）。

## 这道门堵的是什么

文档里写「X 侧实现使用 path.join(userData, 'logs')」「默认走 config.yaml」「客户端按 … 读取」，
读者（包括后续 AI）会把它当成**既成事实**——而那个注入方可能从未实现过。
真实事故：需求要求诊断日志与主程序日志同目录，实现方改成「读环境变量指定的目录」，
文档同段写着「主程序实现使用 userData/logs」，**主程序从未注入该变量**；
每层产物单看都正确（代码对、单测过、文档措辞也不算假），唯独「另一端会不会真的送这个值」
从未被验证 → 诊断日志一条没有，旧版无条件落盘的能力也退化消失。

这与约定 35「0 错误 ≠ 通过」同族：**看起来实现了**。

## 判据（确定性，WARN，不阻断）

扫下游项目的部署配置说明（`docs/deployment/**/配置说明.md`、`配置项清单.md`、版本 `README.md`），
若同一行里**同时**出现①外部注入方主语（客户端 / 主程序 / 宿主 / 调用方 / 集成方 / 前端 / 后端…）
与②能力断言动词（实现使用 / 默认走 / 默认取 / 读取 / 注入 / 提供 / 设置了），
却**没有**注入方状态标记（`provider_status:` 或「未实现 / 未注入 / 待对接 / 需对方提供 / 计划中」），
→ 报 WARN「疑似把参考实现写成已具备能力，请标注注入方状态」。

⛔ **只对真实部署项目生效**：模板仓库的契约正文里大量使用「客户端实现使用」这类示例措辞
（它们是规则正文，不是部署说明），故 `applicable` 判据 = `docs/deployment/` 下存在真实版本
部署目录（`V*` 子目录）。模板仓库只有部署骨架（`README.md` / `tools/`）→ N/A。
⛔ **不判定语义真假**：「这个注入方到底实现了没有」是 review / 契约测试的职责，本门只把
「看起来像既成事实却没标注状态」的句子挑出来供人看一眼。

退出码：0 = 无命中 / N/A；1 = 有 WARN 命中（让 verify 变红由登记表决定；本门自身恒 0 除非 --strict）。
`--strict` 时命中退回 1。用法：`python3 check_provider_status.py [--root .] [--json] [--strict] [--self-check]`
"""
import sys as _aidp_sys
from pathlib import Path as _AidpPath
_aidp_scripts = str(_AidpPath(__file__).resolve().parent)
if _aidp_scripts not in _aidp_sys.path:
    _aidp_sys.path.insert(0, _aidp_scripts)
from aidp_runtime import runtime_text
import argparse
import json
import os
import re
import sys
from pathlib import Path

# 部署配置说明的扫描面（下游项目）
DEPLOY_SUBDIRS = ("配置文件",)
EXTRA_NAMES = ("配置说明.md", "配置项清单.md", "README.md")

# ① 外部注入方主语：出现这些词 = 该行在说"别的进程/别的人"会提供什么
PROVIDER_SUBJECTS = ("客户端", "主程序", "宿主", "调用方", "集成方", "前端", "后端",
                     "外部系统", "第三方", "上游", "服务端", "平台方", "electron", "main process")
# ② 能力断言动词：出现这些词 = 该行在断言"已经会这么做"
CAPABILITY_VERBS = ("实现使用", "实现为", "默认走", "默认取", "默认使用", "读取", "注入",
                    "提供", "设置了", "会传", "会注入", "已支持", "使用 path.join", "使用环境变量")
# ③ 状态标记：出现任一 = 已标注注入方状态，放行
STATUS_MARKERS = ("provider_status", "未实现", "未注入", "待对接", "需对方提供", "计划中",
                  "尚未提供", "not implemented", "missing", "待确认注入方")


def _looks_like_downstream(root: Path) -> bool:
    """下游项目特征：`docs/deployment/` 下有**真实版本部署目录**（含 `V*` 子目录及其产物）。

    ⛔ 不能只判「有 docs/deployment 且根有版本记录」——模板仓库自己也有这两个（部署骨架 +
    版本变更历史），会被误判为下游。真实部署产物是 `docs/deployment/V*/` 或其 `配置文件/` 目录。
    """
    base = root / "docs" / "deployment"
    if not base.is_dir():
        return False
    for child in base.iterdir():
        if child.is_dir() and re.match(r"^[Vv]\d+(?:\.\d+)*$", child.name):
            return True
    return False


def _iter_docs(root: Path):
    base = root / "docs" / "deployment"
    if not base.is_dir():
        return
    for dirpath, _dn, fns in os.walk(base):
        for fn in sorted(fns):
            if not fn.endswith(".md"):
                continue
            if fn in EXTRA_NAMES or fn.endswith("配置说明.md"):
                yield Path(dirpath) / fn


def run(root):
    root = Path(root)
    res = {"root": str(root), "applicable": _looks_like_downstream(root),
           "scanned": 0, "findings": [], "passed": True}
    if not res["applicable"]:
        return res
    for path in _iter_docs(root):
        res["scanned"] += 1
        try:
            lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue
        for no, ln in enumerate(lines, 1):
            low = ln.lower()
            if not any(s.lower() in low for s in PROVIDER_SUBJECTS):
                continue
            if not any(v.lower() in low for v in CAPABILITY_VERBS):
                continue
            if any(m.lower() in low for m in STATUS_MARKERS):
                continue
            # 行内豁免：<!-- provider-status-check: ignore 理由 -->
            if "provider-status-check: ignore" in ln:
                continue
            res["findings"].append({
                "file": path.relative_to(root).as_posix(), "line": no,
                "detail": "疑似把参考实现写成已具备能力（注入方主语 + 能力断言，无 provider_status/未实现标注）；"
                          "请标注注入方状态，或确认对方确已实现",
                "excerpt": ln.strip()[:160],
            })
    res["passed"] = not res["findings"]
    return res


def self_check():
    """阳性对照：注入必然命中的句子必须被抓到；带状态标注 / 无注入方主语的句子必须放行。"""
    import shutil
    import tempfile
    d = Path(tempfile.mkdtemp(prefix="aidp-provider-status-"))
    ok = []

    def scan_one(body):
        (d / "版本变更历史.md").write_text("# 版本变更历史\n", encoding="utf-8")
        cfg = d / "docs/deployment/V1.0.0/配置文件/全量"
        cfg.mkdir(parents=True, exist_ok=True)
        (cfg / "配置说明.md").write_text(body, encoding="utf-8")
        return run(d)

    try:
        r = scan_one("# 配置说明\n\n- `LOG_DIR`：客户端实现使用 `userData/logs`，日志写这里。\n")
        ok.append(("★ 阳性：注入方主语 + 能力断言、无状态标注 → 命中",
                   not r["passed"] and len(r["findings"]) == 1))
        r = scan_one("# 配置说明\n\n- `LOG_DIR`：主程序默认走 `userData/logs`（provider_status: missing）。\n")
        ok.append(("带 provider_status → 不命中", r["passed"]))
        r = scan_one("# 配置说明\n\n- `LOG_DIR`：主程序默认走 `userData/logs`（未实现，待对接）。\n")
        ok.append(("带「未实现 / 待对接」→ 不命中", r["passed"]))
        r = scan_one("# 配置说明\n\n- `LOG_DIR`：读取环境变量 `AIDP_LOG_DIR`。\n")
        ok.append(("无注入方主语（纯消费方描述）→ 不命中", r["passed"]))
        r = scan_one("# 配置说明\n\n- `LOG_DIR`：客户端实现使用 `x`。<!-- provider-status-check: ignore 示例 -->\n")
        ok.append(("行内豁免标记 → 不命中", r["passed"]))
        # 非下游项目 → N/A
        empty = Path(tempfile.mkdtemp(prefix="aidp-provider-na-"))
        ok.append(("无 docs/deployment 或版本记录 → N/A 放行", run(empty)["applicable"] is False))
        shutil.rmtree(empty, ignore_errors=True)
    finally:
        shutil.rmtree(d, ignore_errors=True)
    for name, cond in ok:
        print(("  ✅ " if cond else "  ❌ FAIL: ") + name)
    return 0 if all(c for _, c in ok) else 1


def main(argv=None):
    ap = argparse.ArgumentParser(description="参考实现被写成已具备能力门（WARN）")
    ap.add_argument("--root", default=".")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--strict", action="store_true", help="命中时退出 1")
    ap.add_argument("--self-check", action="store_true")
    a = ap.parse_args(argv)
    if a.self_check:
        return self_check()
    r = run(a.root)
    if a.json:
        print(json.dumps(r, ensure_ascii=False, indent=2))
    else:
        if not r["applicable"]:
            print("[N/A] 非下游部署项目（无 docs/deployment 或版本记录），本门不适用")
        for f in r["findings"]:
            print(f"  [WARN] {f['file']}:{f['line']} — {f['detail']}\n        > {f['excerpt']}")
        if r["applicable"]:
            print(f"注入方状态：巡检 {r['scanned']} 份部署说明（{len(r['findings'])} 处待核）"
                  "（豁免：行尾 `<!-- provider-status-check: ignore 理由 -->`）")
    return 0 if (r["passed"] or not a.strict or not r["applicable"]) else 1


if __name__ == "__main__":
    sys.exit(main())
