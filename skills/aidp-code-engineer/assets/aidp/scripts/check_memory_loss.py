#!/usr/bin/env python3
"""check_memory_loss.py — 项目级 memory 文件的「整段被吞」确定性检测。

## 这道门堵的是什么

`memory/` 下的项目级长期记忆（`projectBrief` / `productContext` / `systemPatterns` /
`techContext` / `databaseBaseline`）**相当一部分由人手写，且往往是仓库里唯一一份记录**——
覆盖即永久丢失，不像代码那样有第二处副本可对照。

`/memory-sync` Step 3 的「一律追加/定点改写，绝不整段重写」若只靠纪律，
"整段重写吞掉手写内容"与"本次确实没改那一段"在仓库里**完全同形**——失效时不可观测。

## 基线（写前快照优先，缺省回落 git HEAD）

- `--snapshot`：写入前把受保护文件的**工作区现状**复制到 `memory/.aidp/memory-snapshot/`。
  未提交的手写内容也因此受保护（只和 HEAD 比时，未提交的手改被整段重写仍会判通过）。
- 检查时：某文件有快照 → 与快照比；无快照 → 与 `git HEAD` 比；两者都无 → 跳过。
- 检查通过后自动清掉快照（`--keep-snapshot` 保留）；报红时保留快照，供取回被吞段落。

受保护面 = 项目级 memory 五件套 + 项目记忆文件 + 迭代级 `memory/V*/*/{activeContext,progress}.md`。

## 判据

对每份受保护文件：
  **L1 段落消失**（ERROR）—— HEAD 里有的 `##`/`###` 标题，工作区里找不到了。
  **L2 段落塌缩**（ERROR）—— 同名段落的非空行数下降 ≥ `--shrink`（默认 40%）且至少少 3 行。
  **L3 整份塌缩**（ERROR）—— 全文非空行数下降 ≥ `--shrink`。

⛔ **填占位符不算丢失**：`（待填充）`/`{{…}}` 被真实内容取代**正是**约定 8 要求的动作
（`### ADR-001: （待填充）` → `### ADR-001: 选用 X`）。标题里含占位标记的段落**只按标题前缀比对**，
标题改写不判消失；这一条是本门最容易误伤的地方，误伤一次就会有人把门关掉。

豁免：文件在 HEAD 中不存在（新建）→ 跳过；显式 `<!-- memory-loss: ignore 理由 -->` 在文件头 8 行内。

## 非 Git 且无快照 = 不适用，⛔ 既不是警告也不是通过

本门是**差分**门：没有基线就没有"丢了什么"可言。基线有两个来源——写前快照（`--snapshot`）
与 `git HEAD`。非 Git 项目上快照仍然有效，所以**只有"非 Git **且**受保护文件连快照都没有"**
才判不适用（判定见 `run()`）。Git 能力走 `vcs.py::detect_mode` 这一个信源，⛔ 不另写探测。

不适用时输出 `N/A(vcs-disabled)`，JSON 带 `applicable=false` / `status="unsupported"` /
`reason="vcs-disabled"` / `level="INFO"`，`errors` 为空且 **不给 `passed`**：
- 给 `passed=true` ⇒ 非 Git 项目每次"通过"，而 memory 覆盖即永久丢失、根本没人在看（假绿）；
- 记成 WARN ⇒ 非 Git 项目恒挂一条永远消不掉的警告，最终大家一起无视 WARN 区。
  真正的修法是 `/memory-sync` 写前先跑 `--snapshot`，那样非 Git 项目也照样有基线。

退出码：0 通过（或无可比基线）；1 有 ERROR；2 参数错；3 **不适用**（`N/A(vcs-disabled)`）。
"""
import sys as _aidp_sys
from pathlib import Path as _AidpPath
_aidp_scripts = str(_AidpPath(__file__).resolve().parent)
if _aidp_scripts not in _aidp_sys.path:
    _aidp_sys.path.insert(0, _aidp_scripts)
from aidp_runtime import runtime_relpath, runtime_text, contract_root
from vcs import detect_mode, unsupported, EXIT_UNSUPPORTED
import argparse
import json
import os
import re
import subprocess
import sys

PROTECTED = (
    "memory/projectBrief.md",
    "memory/productContext.md",
    "memory/systemPatterns.md",
    "memory/techContext.md",
    "memory/databaseBaseline.md",
    # ★ 项目记忆文件（`AGENTS.md`，仅 Claude Code 时为 `CLAUDE.md`）——`/memory-sync`
    #   **自己点名会写**的文件（「当前状态」段由命令自动更新）：**命令会写、写坏了没有检出器**，
    #   正是本门要防的形态。两个文件名都登记：无基线的跳过，有基线却缺失的报错。
    #   ⚠️ 二者并存时 `CLAUDE.md` 是 `@AGENTS.md` 薄壳、体量极小，
    #   L2「塌缩 ≥40%」对它天然更敏感（删掉一段占比就很高）——这正是想要的：
    #   它本来就不该被整段删。基线比对按各文件自身体量算，见 `_shrunk()`。
    "AGENTS.md",
    "CLAUDE.md",
    runtime_text('__AIDP_HOME__/AIDP-AGENTS.md', __file__),   # 模板仓库的下发记忆源：整段被吞同样会随脚手架扩散到全部下游
)
# 迭代级记忆（`/memory-sync` Step 2 的主写目标）：按 glob 动态展开
ITERATION_GLOBS = ("memory/V*/*/activeContext.md", "memory/V*/*/progress.md")
SNAPSHOT_DIR = os.path.join("memory", ".aidp", "memory-snapshot")
HEAD_RE = re.compile(r"^(#{2,4})\s+(.+?)\s*$")
IGNORE_RE = re.compile(r"<!--\s*memory-loss:\s*ignore\b")
# 占位标记：含它的标题只按"前缀"比对（填掉占位 = 合规动作，不是段落消失）
PLACEHOLDER_RE = re.compile(r"（待[填补][充写]）|\(待[填补][充写]\)|\{\{[^}]*\}\}|（待确认）")


def na_vcs_disabled(capability):
    """「不适用」结论体：能力判定的单一信源是 `vcs.py`，本函数只负责把它渲染成结论。"""
    res = dict(unsupported(capability))          # {"status","reason":"vcs-disabled","capability"}
    res.update({
        "applicable": False,
        "level": "INFO",                          # 调用方按级别分桶时落进 INFO，不进 WARN
        "vcs_mode": "none",
        "na": "N/A(%s)" % res["reason"],
        "errors": [],
        "checked": 0,
    })
    # ⛔ 刻意**不写** `passed`：写 True 是假绿、写 False 是假红。「没查过」必须能与两者区分开。
    return res


def protected_files(root):
    import glob
    from pathlib import PurePosixPath
    out = set(PROTECTED)
    # 外置协议同属受保护记忆；固定候选也能找回整棵目录被删除前的快照。
    for home in (".aidp", ".agents", ".claude"):
        for name in ("core-conventions.md", "task-routing.md"):
            out.add(f"{home}/reference/{name}")
    # 工作区 glob 看不到整份被删的迭代记忆，必须并入快照和 HEAD 的受保护路径。
    for base in (root, os.path.join(root, SNAPSHOT_DIR)):
        for pattern in ITERATION_GLOBS:
            for path in glob.glob(os.path.join(base, pattern)):
                out.add(os.path.relpath(path, base).replace(os.sep, "/"))
    if detect_mode(root) == "git":
        result = subprocess.run(["git", "-C", str(root), "ls-tree", "-rz", "--name-only", "HEAD"],
                                capture_output=True)
        if result.returncode == 0:
            for raw in result.stdout.split(b"\0"):
                relative = os.fsdecode(raw)
                if any(PurePosixPath(relative).match(pattern) for pattern in ITERATION_GLOBS):
                    out.add(relative)
    return sorted(out)


def take_snapshot(root=".", files=None):
    """把受保护文件的工作区现状复制进快照目录（覆盖旧快照）→ 已快照的相对路径列表。"""
    import shutil
    snap = os.path.join(root, SNAPSHOT_DIR)
    if os.path.isdir(snap):
        shutil.rmtree(snap)
    done = []
    for rel in (files or protected_files(root)):
        src = os.path.join(root, rel)
        if os.path.isfile(src):
            dst = os.path.join(snap, rel)
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            shutil.copyfile(src, dst)
            done.append(rel)
    return done


def clear_snapshot(root="."):
    import shutil
    snap = os.path.join(root, SNAPSHOT_DIR)
    if os.path.isdir(snap):
        shutil.rmtree(snap)


def _baseline(root, rel):
    """→ (基线文本, 来源)；快照优先，其次 git HEAD。"""
    sp = os.path.join(root, SNAPSHOT_DIR, rel)
    if os.path.isfile(sp):
        return _AidpPath(sp).read_text(encoding="utf-8"), "snapshot"
    old = _git_show(root, rel)
    return old, ("HEAD" if old is not None else None)


def _git_show(root, rel):
    r = subprocess.run(["git", "-C", root, "show", f"HEAD:{rel}"],
                       capture_output=True, text=True)
    return r.stdout if r.returncode == 0 else None


def _sections(text):
    """→ {(层级, 标题): 非空行数}，按出现顺序。"""
    out, cur, n = {}, None, 0
    for ln in text.split("\n"):
        m = HEAD_RE.match(ln)
        if m:
            if cur is not None:
                out[cur] = n
            cur, n = (m.group(1), m.group(2)), 0
        elif ln.strip():
            n += 1
    if cur is not None:
        out[cur] = n
    return out


def _match(old_key, new_sections):
    """在 new 里找到与 old 段落对应的键；找不到返回 None。

    ⛔ **含占位标记的旧标题必须按前缀匹配**：`### ADR-001: （待填充）` 被填成
    `### ADR-001: 选用 Redis` 是约定 8 **强制要求**的动作，逐字比对会把它判成"段落消失"——
    误伤这一条，等于用一道门去阻止另一条约定要求做的事，而那种门必然会被关掉。
    """
    if old_key in new_sections:
        return old_key
    lvl, title = old_key
    if not PLACEHOLDER_RE.search(title):
        return None
    prefix = PLACEHOLDER_RE.split(title)[0].strip()
    if not prefix:
        return None
    for k in new_sections:
        if k[0] == lvl and k[1].startswith(prefix):
            return k
    return None


def _nonempty(text):
    return sum(1 for l in text.split("\n") if l.strip())


def _with_relocated_protocol(root, relative, text):
    """把记忆明确指向的外置协议纳入比较；项目状态/自定义仍只看原文件。

    这不是 ignore：外置文件不存在、章节丢失或塌缩仍报错。只接纳固定的
    核心约定/路由落点，不追任意链接，且不把其内容用来掩盖项目手写区丢失。
    """
    if _AidpPath(relative).name not in {"AGENTS.md", "CLAUDE.md", "AIDP-AGENTS.md"}:
        return text
    home = contract_root(root)
    sections = []
    for filename in ("core-conventions.md", "task-routing.md"):
        if "reference/" + filename not in text:
            continue
        path = home / "reference" / filename
        if not path.is_file():
            continue
        active = False
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.startswith("## "):
                title = line[3:]
                active = (title.startswith("核心约定") if filename == "core-conventions.md" else
                          title in {"★ 多 Agent 兼容（Claude Code / Codex / DeepSeek Harness）",
                                    "★ 常用命令速查", "★ Sprint 命令清单 + 意图路由", "Agent 激活路由",
                                    "★ 命令 vs Skill 关系说明", "本项目使用的 Skills",
                                    "初始化输入文件清单", "AIDP 范式文档索引"})
            if active:
                sections.append(line)
    return text + "\n\n" + "\n".join(sections) if sections else text


def _migrated_to_agents_shell(root, text):
    """CLAUDE.md 是否已按记忆形态统一转成一行 `@AGENTS.md` 薄壳，且 AGENTS.md 确有正文承接。

    记忆形态统一后旧项目的 CLAUDE.md 正文会迁入 AGENTS.md，CLAUDE.md 变薄壳——对 HEAD 比是「整份塌缩」，
    却不是丢内容。⚠️ 只在 AGENTS.md 同时存在且正文 ≥10 行非空时豁免；薄壳而 AGENTS.md 缺失/空仍照常报。
    """
    body = re.sub(r"<!--.*?-->", "", text, flags=re.S)
    lines = [l.strip() for l in body.splitlines() if l.strip() and not l.strip().startswith("#")]
    if not lines or not all(re.match(r"^@\.?/?AGENTS\.md$", l) for l in lines):
        return False
    agents = _AidpPath(root) / "AGENTS.md"
    try:
        return agents.is_file() and _nonempty(agents.read_text(encoding="utf-8")) >= 10
    except (OSError, UnicodeDecodeError):
        return False


def run(root=".", shrink=0.4, files=None):
    # ★ 同 check_index_staleness：`applicable` 两条路都给，缺了就会让"通过"被读成"不适用"。
    res = {"applicable": True, "checked": 0, "skipped": [], "errors": []}
    targets = list(files or protected_files(root))
    if detect_mode(root) != "git" and not any(
        os.path.isfile(os.path.join(root, SNAPSHOT_DIR, rel)) for rel in targets
    ):
        return na_vcs_disabled("diff")
    for rel in targets:
        path = os.path.join(root, rel)
        old, src = _baseline(root, rel)
        if old is None:
            res["skipped"].append({"file": rel, "why": "无快照且 HEAD 无此文件（新建），无可比基线"})
            continue
        if not os.path.isfile(path):
            res["checked"] += 1
            res["errors"].append({
                "file": rel, "rule": "L3", "level": "ERROR", "section": "(整份)",
                "msg": "基线（%s）中的受保护文件在工作区整份消失" % src,
                "fix": "从 %s 恢复文件后再定点编辑" % (
                    os.path.join(SNAPSHOT_DIR, rel) if src == "snapshot" else "git show HEAD:" + rel),
            })
            continue
        new = _AidpPath(path).read_text(encoding="utf-8")
        if IGNORE_RE.search("\n".join(new.split("\n")[:8])):
            res["skipped"].append({"file": rel, "why": "显式 ignore"})
            continue
        if rel == "CLAUDE.md" and _migrated_to_agents_shell(root, new):
            res["skipped"].append({"file": rel, "why": "已转 `@AGENTS.md` 薄壳（正文迁入 AGENTS.md，由 AGENTS.md 承担保护）"})
            continue
        res["checked"] += 1
        new = _with_relocated_protocol(root, rel, new)
        so, sn = _sections(old), _sections(new)
        for k, cnt in so.items():
            title = k[1]
            hit = _match(k, sn)
            if hit is None:
                res["errors"].append({
                    "file": rel, "rule": "L1", "section": title,
                    "msg": "HEAD 里有的段落「%s」在工作区消失了 —— memory 覆盖即永久丢失，"
                           "无第二处副本可对照" % title,
                    "fix": "从基线（%s）取回该段落再定点编辑；确属有意删除 → "
                           "在文件头加 `<!-- memory-loss: ignore 理由 -->`"
                           % (os.path.join(SNAPSHOT_DIR, rel) if src == "snapshot" else "git show HEAD:" + rel),
                })
            elif cnt >= 3 and sn[hit] <= cnt * (1 - shrink) and cnt - sn[hit] >= 3:
                res["errors"].append({
                    "file": rel, "rule": "L2", "section": title,
                    "msg": "段落「%s」从 %d 行塌缩到 %d 行（降幅 ≥%d%%）—— 疑似整段重写"
                           % (title, cnt, sn[hit], int(shrink * 100)),
                    "fix": "确认是「定点改写」而不是「重写整段」；确属有意精简 → 显式 ignore",
                })
        no, nn = _nonempty(old), _nonempty(new)
        if no >= 10 and nn <= no * (1 - shrink):
            res["errors"].append({
                "file": rel, "rule": "L3", "section": "(整份)",
                "msg": "全文从 %d 行塌缩到 %d 行 —— 疑似整份被 Write 覆盖" % (no, nn),
                "fix": "先 Read 全文再定点编辑，⛔ 不得凭印象直接 Write 整份",
            })
    res["passed"] = not res["errors"]
    return res


def main(argv=None):
    ap = argparse.ArgumentParser(description="memory 文件整段被吞检测（与写前快照比，缺省与 git HEAD 比）")
    ap.add_argument("--snapshot", action="store_true", help="写入前调用：把受保护文件现状存为比对基线")
    ap.add_argument("--keep-snapshot", action="store_true", help="检查通过后不清理快照")
    ap.add_argument("--root", "--repo-root", dest="root", default=".")
    ap.add_argument("--shrink", type=float, default=0.4, help="塌缩判定降幅阈值（默认 0.4）")
    ap.add_argument("--file", action="append", help="只查指定文件（可重复）")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--self-check", action="store_true")
    a = ap.parse_args(argv)
    if a.self_check:
        sc = os.path.join(os.path.dirname(os.path.abspath(__file__)), "selfcheck.py")
        return subprocess.call([sys.executable, sc, "--only", os.path.basename(__file__)])
    if a.snapshot:
        done = take_snapshot(a.root, a.file)
        print("已快照 %d 份受保护文件 → %s" % (len(done), SNAPSHOT_DIR))
        return 0
    r = run(a.root, a.shrink, a.file)
    if r.get("status") == "unsupported":
        if a.json:
            print(json.dumps(r, ensure_ascii=False, indent=2))
        else:
            print("[INFO] %s —— 非 Git 项目且无写前快照，无可比基线，本门 0 份 memory 被比对；"
                  "⛔ 这不等于通过（修法：写前先跑 `--snapshot`）" % r["na"])
        sys.stderr.write("%s: 非 Git 项目且无写前快照，本门不适用\n" % r["na"])
        return EXIT_UNSUPPORTED
    if r["passed"] and not a.keep_snapshot and not a.file:
        clear_snapshot(a.root)
    if a.json:
        print(json.dumps(r, ensure_ascii=False, indent=2))
    else:
        print("巡检 %d 份 memory 文件%s"
              % (r["checked"], "（跳过 %d）" % len(r["skipped"]) if r["skipped"] else ""))
        for e in r["errors"]:
            print("❌ [%s] %s · %s" % (e["rule"], e["file"], e["msg"]))
            print("   → %s" % e["fix"])
        print("结论：%s" % ("✅ 无整段丢失" if r["passed"] else "❌ 检出 %d 处" % len(r["errors"])))
    return 0 if r["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
