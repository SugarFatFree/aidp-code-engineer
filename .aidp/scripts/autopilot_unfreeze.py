#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""autopilot / aiauto-test 冻结的解冻入口（单一实现）。

子功能：
  · `<reason>`                 前置熔断（`preflight_fail_*` 三件套）的成功路径解冻
  · `--aiauto-probe <V>` / `--aiauto-probe-all`  版本级冻结的解冻证据探针（只判不写）
  · `--env-reprobe <V> [--apply]`  环境类冻结的自动复探（指数退避 + 上限）
  · `--clear <V> --reason <R>`     成功路径显式解冻（仅当 freeze_reason == R）
  · `--manual <V>`                 人工解冻（人工专属类冻结的唯一出口）
  · `--notify-reprobe`             里程碑通知通道复探

## 前置熔断解冻的由来

`preflight_fail_streak` / `preflight_frozen_at` / `preflight_fail_reason` 被**多个作用域**
共用：0.1 自己的 git 类失败（detached-head / git-pull-conflict / …），以及 0.1 **之后**
三个失败点（0.3.1 `prd-root-missing` / 0.4 `stale-active-sprint` / 0.7 `preflight-gate`）。

0.1 每 tick 必跑，故它**只清自己那几个 reason** —— 无条件清会让后三类永远达不到阈值。
后三类由各自的成功路径调用本脚本清除，做成脚本而非内联三段的理由有二：
① 各产生点分片已顶着 20KB 上限，内联放不下；
② 恢复条件的判定要用产生点自己的上下文（PRD_ROOT 路径、REQ 清单），**跨分片取不到** ——
   所以由产生点在自己的成功分支里调用一行，判定权留在有上下文的地方。

## 语义

`autopilot_unfreeze.py <reason>`：**仅当**当前 `preflight_fail_reason` 恰等于 `<reason>` 时
清三件套；不等 / 无冻结 / baseline 不存在一律 no-op 且 exit 0（幂等、绝不误清他人作用域）。
"""
import sys as _aidp_sys
from pathlib import Path as _AidpPath
_aidp_scripts = str(_AidpPath(__file__).resolve().parent)
if _aidp_scripts not in _aidp_sys.path:
    _aidp_sys.path.insert(0, _aidp_scripts)
from aidp_runtime import project_root, runtime_relpath, runtime_text
import argparse
import json
import os
import re
import subprocess
import sys

VALID = {"prd-root-missing", "stale-active-sprint", "preflight-gate"}
KEYS = ["preflight_fail_streak", "preflight_frozen_at", "preflight_fail_reason"]
# ⛔ 顶层 `aiauto_blocked_reason` 也是本门写的（前缀 `frozen:preflight-incomplete@`），不清就永久残留：
#    autopilot Phase 2 的 TEST_LOOP_ALIVE 判据读它，残留会让"测试链路存活"永远判 0。
#    只在它确属本作用域（该前缀）时清，绝不误清别人写的阻塞原因。
BLOCKED_KEY = "aiauto_blocked_reason"
BLOCKED_PREFIX = "frozen:preflight-incomplete@"


def unfreeze(reason, root="."):
    if reason not in VALID:
        return {"ok": False, "error": "unknown-reason", "valid": sorted(VALID)}
    be = os.path.join(root, runtime_relpath("", __file__), "scripts", "baseline_edit.py")
    if not os.path.isfile(be):
        return {"ok": True, "cleared": False, "note": "baseline_edit.py 不存在，no-op"}
    try:
        cur = subprocess.run([sys.executable, be, "get", "preflight_fail_reason", "--default", ""],
                             capture_output=True, text=True, timeout=60, cwd=root)
    except (OSError, subprocess.SubprocessError) as exc:
        return {"ok": True, "cleared": False, "note": f"读取失败，no-op：{exc}"}
    if (cur.stdout or "").strip() != reason:
        return {"ok": True, "cleared": False, "reason_now": (cur.stdout or "").strip(),
                "note": "当前冻结原因不属本作用域，不动"}
    # ★ 逐条接住 del 的返回码。⛔ 丢弃返回码 = 恒报「已解冻」：
    #   del 失败（baseline 被占 / 不可解析）时上游打印「🔓 已解冻」，而冻结字段还在盘上 →
    #   下个 tick 该版本仍被选版剔除 ⇒ **永久冻结 + 假解冻日志**，两者叠加后
    #   看日志完全看不出问题在哪。注意 subprocess 的非零退出不属于
    #   (OSError, SubprocessError)，原来的 except 根本捕不到它。
    _failed = []
    try:
        r0 = subprocess.run([sys.executable, be, "del", *KEYS],
                            capture_output=True, text=True, timeout=60, cwd=root)
        if r0.returncode != 0:
            _failed.append(f"del {' '.join(KEYS)}: rc={r0.returncode} "
                           f"{(r0.stderr or '').strip()[:120]}")
        blk = subprocess.run([sys.executable, be, "get", BLOCKED_KEY, "--default", ""],
                             capture_output=True, text=True, timeout=60, cwd=root)
        _blk = (blk.stdout or "").strip()
        if _blk.startswith(BLOCKED_PREFIX):
            r1 = subprocess.run([sys.executable, be, "del", BLOCKED_KEY],
                                capture_output=True, text=True, timeout=60, cwd=root)
            if r1.returncode != 0:
                _failed.append(f"del {BLOCKED_KEY}: rc={r1.returncode}")
            # ★ 版本级四件套也必须清：只清顶层 preflight_* 会让 `versions.<V>.needs_human=true`
            #    永久残留——运维用 `jq '.versions[]|select(.needs_human==true)'` 巡检会一直看到它，
            #    而该版本其实早已恢复。版本号取自 blocked_reason 的 `@<version>` 后缀。
            _v = _blk.split("@", 1)[1] if "@" in _blk else ""
            if _v and _v != "preflight":
                r2 = subprocess.run(
                    [sys.executable, be, "--version", _v, "del", "needs_human",
                     "aiauto_frozen_at", "freeze_reason", "needs_human_reason"],
                    capture_output=True, text=True, timeout=60, cwd=root)
                if r2.returncode != 0:
                    _failed.append(f"del versions.{_v}.四件套: rc={r2.returncode}")
    except (OSError, subprocess.SubprocessError) as exc:
        return {"ok": True, "cleared": False, "note": f"清除失败，no-op：{exc}"}
    if _failed:
        return {"ok": True, "cleared": False, "reason": reason,
                "note": "⛔ 部分冻结字段未能清除 —— **本版并未真正解冻**，"
                        "⛔ 别按已解冻处置：" + "；".join(_failed)}
    return {"ok": True, "cleared": True, "reason": reason}


# ── 版本级 aiauto 冻结的解冻探针 ──────────────────────────────────────────────
# 单一信源 = flows/sprint-aiauto-test/rationale.md「冻结分类」表。各类的恢复证据不同：
#   环境类/收敛类 → 冻结后有新部署；配置类 → 配置文件 mtime 晚于冻结；
#   CICD 配置类 → memory/aidp-config.yaml mtime 晚于冻结；交接类 → 仅人工，本探针一律不解冻。
# `chrome-unavailable` 刻意不在部署类：新部署与「机器装好浏览器 / 驱动」无关，
#   它由测试链路驱动检测通过时 `--clear` 显式解冻，或走环境类自动复探。
_UNFREEZE_BY_DEPLOY = {"probe-timeout", "deploy-unreachable",
                       "unconverged", "pipeline-unknown", "cicd-run-vanished",
                       "cicd-unreachable", "cicd-cli-unavailable"}
_UNFREEZE_BY_CONFIG = {"account-missing", "account-invalid", "testplan-incomplete"}
# `cicd-auto-trigger-off`：存在用户明确选择的禁用来源（`cicd.auto_trigger_source`，kind=project-policy）且
#   `cicd.auto_trigger=false` 时，无人值守不许自动触发 / 重试 CICD 流水线；单独的 auto_trigger 布尔既不是授权也不形成禁令。
#   真实修复动作就是改 `memory/aidp-config.yaml`（移除或更新禁用来源 / 调整 provider·pipelines），
#   故只认该文件 mtime —— ⛔ 不并入 `_UNFREEZE_BY_CONFIG`：测试方案 / 账号文件的改动与它不同域，
#   混用会让「补了个测试账号」把 CICD 配置类冻结一并解掉。
_UNFREEZE_BY_AIDP_CONFIG = {"cicd-auto-trigger-off"}
# ⛔ config-missing 单列「心跳专判」：它是 autopilot 写的「测试链路未挂载」，恢复证据只能是
#   测试链路心跳恢复——补挂第二条 loop **不产生任何文件 mtime 变化**，用 mtime 判会永远解不开。
#   而 prd-missing 恰好相反：它由测试链路自己写，若也认心跳就会被自己每 tick 无条件刷的心跳
#   立刻解冻（冻结永远立不住、两条链路无限震荡），故只认 PRD 目录 mtime。
_UNFREEZE_BY_HEARTBEAT = {"config-missing"}
# ⛔ `preflight-incomplete`（Phase 0.7 前置收口门连续未过）**不进任何自动探针类别**：
#    它的恢复信号只有一个——0.7 收口门本身再次通过，由该成功路径调 `unfreeze("preflight-gate")`
#    显式清除。认「测试链路心跳」会让第二条链路每个周期刷心跳就把它误解冻，而前置配置一个字节没变。
_UNFREEZE_BY_GATE = {"preflight-incomplete"}
_UNFREEZE_BY_PRD = {"prd-missing"}
# `manifest-missing`：待测版本无可信测试委派/清单缺失。恢复证据只有一个——委派重新可核验
#   （开发链路产出并交接了清单）；认心跳会被测试链路自己刷的心跳立刻解冻，认 mtime 与清单无关。
_UNFREEZE_BY_DELEGATION = {"manifest-missing"}
# `budget-exhausted`：根任务执行预算耗尽。恢复证据只有一个——用户经 `--renew-budget` 真实续额后
#   根限额已覆盖原耗尽项；`--manual` / 心跳 / 新部署都不能代替（预算不会因此变多）。
_UNFREEZE_BY_BUDGET = {"budget-exhausted"}
# ⛔ `unconverged` 虽在 _UNFREEZE_BY_DEPLOY 里，但**自动解冻自我封闭**：冻结后该版本即被
#   剔出部署候选（`/loop` 跳过该版本），于是"新部署"这条证据永远不会出现。而它的真实恢复
#   信号本就不是部署、是**有人推了修复代码**。故补一条 HEAD 变更判据：当前 HEAD ≠ 冻结时
#   autopilot 推到的 HEAD ⇒ 有新提交 ⇒ 具备复测价值。
# `plan-transient` 与 `unconverged` 同构：冻结后该版本被剔出部署候选，"新部署"这条证据
# 永远不会出现；人在场时的恢复信号是**有人推了新提交**。但无人提交的夜间不能只靠它：
# 它同时在 rationale「冻结分类」表中归**环境类**，由 `--env-reprobe` 的退避复探兜底自愈。
_UNFREEZE_BY_HEAD = {"unconverged", "plan-transient"}
# `audit-critical`：累进路径增量审计检出 Critical（C-4/C-5/F/G/H）。归人工解冻类——
# 它要的是「人裁决 + 回对应 SKILL 补齐文档」，没有任何自动信号（部署/心跳/配置 mtime）
# 能证明它已被解决；给它配自动解冻等于让审计结论被下一个 tick 抹掉。
_HUMAN_ONLY = {"handoff-exhausted", "stuck-phase", "release-blocked", "audit-critical"}


def _ts(v):
    from datetime import datetime
    if not v:
        return 0
    try:
        return datetime.fromisoformat(str(v)).timestamp()
    except (ValueError, TypeError):
        return 0


def test_loop_alive(bl, version, ttl_min=90):
    """写冻结与解冻共用：心跳在 TTL 内，且没有本版或全局测试阻塞。"""
    from datetime import datetime
    hb = bl.get("aiauto_test_heartbeat_at")
    if not hb:
        return False
    try:
        dt = datetime.fromisoformat(str(hb))
        now = datetime.now(dt.tzinfo) if dt.tzinfo else datetime.now()
        if not 0 <= (now - dt).total_seconds() <= float(ttl_min) * 60:
            return False
    except (ValueError, TypeError, OverflowError):
        return False
    ab = str(bl.get("aiauto_blocked_reason") or "")
    if ab:
        reason, _, target = ab.removeprefix("frozen:").partition("@")
        if not target or target == version or reason == "chrome-unavailable":
            return False
    return True


def aiauto_probe(root, version, baseline="memory/.sprint-autopilot-baseline.json"):
    """判定版本级 aiauto 冻结是否已具备解冻证据；返回 {unfreeze, reason, evidence}。"""
    path = os.path.join(root, baseline)
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return {"unfreeze": False, "note": "baseline 不可读，no-op"}
    vn = ((data.get("versions") or {}).get(version) or {})
    fr = vn.get("freeze_reason") or ""
    if not fr:
        return {"unfreeze": False, "note": "未冻结"}
    if fr in _HUMAN_ONLY:
        return {"unfreeze": False, "reason": fr, "note": "交接类：仅人工，探针一律不解冻"}
    retest_cap = vn.get("needs_human_kind") == "retest-cap"
    fzt = (_ts(vn.get("retest_cap_frozen_at")) if retest_cap else 0) or _ts(vn.get("aiauto_frozen_at"))
    if fr in _UNFREEZE_BY_AIDP_CONFIG:
        cfg = os.path.join(root, "memory", "aidp-config.yaml")
        try:
            if os.path.getmtime(cfg) > fzt:
                return {"unfreeze": True, "reason": fr,
                        "evidence": "memory/aidp-config.yaml 已更新（冻结之后）"}
        except OSError:
            pass
    elif fr in _UNFREEZE_BY_GATE:
        return {"unfreeze": False, "reason": fr,
                "note": "preflight-incomplete 只由 Phase 0.7 收口门通过时显式解冻，探针不判"}
    elif fr in _UNFREEZE_BY_HEARTBEAT:
        hb = data.get("aiauto_test_heartbeat_at")
        live = dict(data)
        # 只排除本门自己写的标记；真实测试阻塞仍参与判定，避免新心跳误解冻。
        if live.get(BLOCKED_KEY) == "frozen:config-missing@" + version:
            live.pop(BLOCKED_KEY)
        ttl = os.environ.get("AIAUTO_TEST_HEARTBEAT_TTL_MIN", "30")
        if fzt > 0 and _ts(hb) > fzt and test_loop_alive(live, version, ttl):
            return {"unfreeze": True, "reason": fr, "evidence": f"测试链路活性已恢复（{hb}，无有效阻塞）"}
    elif fr in _UNFREEZE_BY_DELEGATION:
        try:
            from aidp_scheduler import test_handoff_context
            test_handoff_context(root)
            return {"unfreeze": True, "reason": fr, "evidence": "测试委派已可核验（清单已交接，当前 build 未定稿）"}
        except Exception as exc:  # noqa: BLE001 —— 任一核验失败都是“尚无证据”，不能放行
            return {"unfreeze": False, "reason": fr, "note": "尚无恢复证据：%s" % str(exc)[:120]}
    elif fr in _UNFREEZE_BY_BUDGET:
        path = vn.get("autopilot_root_context") or (data.get("autopilot") or {}).get("execution_context")
        status = "none"
        if path:
            try:
                from execution_policy import budget_exhaustion
                status, _items = budget_exhaustion(root, path)
            except Exception:  # noqa: BLE001
                pass
        if status == "renewed":
            return {"unfreeze": True, "reason": fr, "evidence": "根任务预算已经用户续额，覆盖原耗尽项"}
        return {"unfreeze": False, "reason": fr, "note": "预算仍耗尽：需用户 `--renew-budget` 明确续额，--manual 不会重置预算"}
    elif fr in _UNFREEZE_BY_PRD:
        # 供给源与写冻结侧（2bis 技术边界门 / 3.1ter 设计占位门 / 测试链路 PRD 缺失）三类对称：
        # PRD 目录（按 baseline prd_root、递归）、技术选型.md、aidp-config.yaml、本版设计目录。
        prd_root = str(data.get("prd_root") or "docs/requirements")
        cands = []
        for base in (os.path.join(root, prd_root, version), os.path.join(root, "docs", "design", "detail", version)):
            for cur, _dirs, files in os.walk(base):
                cands += [os.path.join(cur, fn) for fn in files]
        cands += [os.path.join(root, "docs", "architecture", "技术选型.md"),
                  os.path.join(root, "memory", "aidp-config.yaml")]
        for f in cands:
            try:
                if os.path.getmtime(f) > fzt:
                    return {"unfreeze": True, "reason": fr,
                            "evidence": f"PRD / 技术选型 / 配置 / 设计已更新（{os.path.relpath(f, root)}）"}
            except OSError:
                continue
    elif fr in _UNFREEZE_BY_DEPLOY:
        dep = vn.get("last_deployed_at")
        if _ts(dep) > fzt and (not retest_cap or fzt > 0):
            return {"unfreeze": True, "reason": fr, "evidence": f"冻结后已有新部署（{dep}）"}
    if fr in _UNFREEZE_BY_HEAD:
        import subprocess
        try:
            cur = subprocess.run(["git", "-C", root, "rev-parse", "HEAD"],
                                 capture_output=True, text=True, timeout=20).stdout.strip()
        except (OSError, subprocess.SubprocessError):
            cur = ""
        # ★ 优先用【冻结时刻的快照】，`last_autopilot_head` 只作兜底。
        #   两个独立缺陷都出在直接拿活指针当快照：
        #   ① `last_autopilot_head` 只在「云端 CICD + 就绪探针通过」那一条路径上被写过，
        #      `local` / `manual-script` / 未配 CICD 的 `git-push` 三条路径下它恒为空 →
        #      `frozen_head` 空即整条判据恒假；而该版一旦 `needs_human` 又会被选版剔除、
        #      再不为它部署，`_UNFREEZE_BY_DEPLOY` 那条也走不通 —— **两条证据同时不可达 = 永久冻结**。
        #   ② 它是**活指针**（每次 push 刷新）不是快照：若冻结前最后一次人工提交早于
        #      autopilot 最后一次 push，`cur != frozen_head` 在冻结瞬间就成立，冻结当场被解掉。
        #   故写冻结契约时一并快照 `unconverged_frozen_head`（与 `retest_frozen_head` 同款）。
        #   ★ `retest_frozen_head` 必须在链里：`retest-cap` 冻结（phase-0-6b 分支①）写的是**它**，
        #     而那条冻结的 freeze_reason 同样是 `unconverged`。漏掉它 → 快照恒取不到 →
        #     只能落到下面的 `code/` mtime 兜底（活指针、跨版本误判），而该版一旦 needs_human
        #     又会被选版剔除、不再为它部署 ⇒ `_UNFREEZE_BY_DEPLOY` 也走不通 = **自锁**。
        frozen_head = (vn.get("unconverged_frozen_head")
                       or vn.get("retest_frozen_head")
                       or vn.get("frozen_head")
                       or data.get("last_autopilot_head")
                       or vn.get("last_autopilot_head") or "")
        if retest_cap:
            # 配额冻结不能被另一版本的自动 push 清零，也不能使用不相干快照或 mtime 兜底。
            frozen_head = vn.get("retest_frozen_head") or ""
        last_auto = data.get("last_autopilot_head") or vn.get("last_autopilot_head") or ""
        if cur and frozen_head and cur != frozen_head and (not retest_cap or cur != last_auto):
            return {"unfreeze": True, "reason": fr,
                    "evidence": f"冻结后有新提交（HEAD {cur[:8]} ≠ 冻结时 {frozen_head[:8]}）"}
        if cur and not frozen_head and not retest_cap:
            # 快照缺失时**不静默判"不解冻"**——那正是永久冻结的形态。降级为按 mtime 兜底：
            # 冻结之后仓库里有任何 `code/` 改动即视为有人来修过。
            try:
                changed = subprocess.run(
                    ["git", "-C", root, "log", "-1", "--format=%cI", "--", "code/"],
                    capture_output=True, text=True, timeout=20).stdout.strip()
            except (OSError, subprocess.SubprocessError):
                changed = ""
            if _ts(changed) > fzt:
                return {"unfreeze": True, "reason": fr,
                        "evidence": f"冻结快照缺失、按 code/ 最后提交时间兜底判定有人已修（{changed}）"}
    if fr in _UNFREEZE_BY_CONFIG:
        import glob
        # ⛔ 扫描面必须与**写入侧**同源：`/sprint-aiauto-test` Phase 0.0.5 定位测试方案时
        #    `正式用例/` 优先、`研发自测/` 只是兜底。只扫后者的后果是——项目按文档把
        #    「测试环境与账号」放在 `正式用例/` → 冻 testplan-incomplete → 人照 #4 去那里补字段
        #    → `研发自测/*.md` 一字节未变 → 探针恒 {"unfreeze": false} → **永久冻结**。
        #    P2 凭据落点 `memory/.sprint-autopilot-credentials.json` 同理，一并纳入。
        pats = [os.path.join(root, "docs/testing", version, d, "**", "*.md")
                for d in ("正式用例", "测试验收", "测试执行", "研发自测")]
        pats += [os.path.join(root, "docs/testing", version, d, "*.md")
                 for d in ("正式用例", "测试验收", "测试执行", "研发自测")]
        pats += [os.path.join(root, runtime_text('__AIDP_HOME__/skills/*/config.json', __file__)),
                 os.path.join(root, "memory/.sprint-autopilot-credentials.json")]
        for pat in pats:
            for f in glob.glob(pat, recursive=True):
                try:
                    if os.path.getmtime(f) > fzt:
                        return {"unfreeze": True, "reason": fr,
                                "evidence": f"配置已更新（{os.path.relpath(f, root)}）"}
                except OSError:
                    continue
    return {"unfreeze": False, "reason": fr, "note": "尚无恢复证据"}



def aiauto_probe_all(root, baseline="memory/.sprint-autopilot-baseline.json"):
    """对 baseline 里**全部** `needs_human=true` 的版本逐个跑解冻探针（只判不写）。

    ⛔ 补的是一处结构性死角：探针此前只对「本轮选中的那个版本」运行，而 0.3.4 选版时
    **恰恰会把 `needs_human=true` 的版本从候选里剔除** —— 被冻的版本因此永远不是探针的入参。
    Phase 2 写下的三处冻结（作用于 `PRE_RELEASE_VERSION`）于是只在冻结发生的**同一 tick** 内
    有一次机会翻转，之后再不复评：根因（部署恢复、测试收敛、补挂第二条 loop）早就解决了，
    版本仍永久冻着。探针本就只读、幂等、成本极低，遍历一遍没有代价。
    """
    out = {"probed": [], "unfreezable": []}
    try:
        with open(os.path.join(root, baseline), encoding="utf-8") as f:
            bl = json.load(f)
    except Exception as exc:
        out["error"] = str(exc)[:160]
        return out
    for v, vo in sorted((bl.get("versions") or {}).items()):
        if not (isinstance(vo, dict) and vo.get("needs_human")):
            continue
        r = aiauto_probe(root, v, baseline)
        r["version"] = v
        out["probed"].append(r)
        if r.get("unfreeze"):
            out["unfreezable"].append(v)
    return out


def notify_reprobe(root="."):
    """里程碑通知通道的自动复探 —— 冷启动关掉之后唯一能把它重新打开的机制。

    形态：`/loop` 冷启动第一个 tick 发现通知渠道不可用 → 写
    `notify_enabled=false` + `notify_disabled_reason` + `notify_disabled_at` → 静默跳过通知。
    那两个留痕字段就是为"自动复探"而写的；若无读者，通道一旦关掉就永不复开，
    此后**所有 #4 只落 baseline 与本地终端**，而 #4 恰是冻结时刻唯一对外可见的信号：
    外面一片安静，看起来和还在正常跑一模一样。

    判据与其它配置类解冻同构：**配置源 mtime 晚于关闭时刻**即重开。配置源 =
    `memory/aidp-config.yaml`（有人补了 notify.channels / 打开了 notify.enabled）。
    重开只清 `notify_enabled` 三件套，不代替正常的通道检测——下一 tick 照常走正常流程。
    """
    be = os.path.join(os.path.dirname(os.path.abspath(__file__)), "baseline_edit.py")
    bp = os.path.join(root, "memory", ".sprint-autopilot-baseline.json")
    try:
        with open(bp, encoding="utf-8") as f:
            d = json.load(f)
    except (OSError, ValueError):
        return {"reprobed": False, "note": "baseline 不可读"}
    if d.get("notify_enabled") is not False:
        return {"reprobed": False, "note": "通道未被关闭，无需复探"}
    off_at = _ts(d.get("notify_disabled_at"))
    if not off_at:
        # ⛔ 缺关闭时刻就无法比 mtime —— 这正是强调"两个留痕字段必带"的原因。
        return {"reprobed": False, "note": "缺 notify_disabled_at，无法判定（请补写留痕字段）"}
    cfg = os.path.join(root, "memory", "aidp-config.yaml")
    ev = ""
    try:
        if os.path.getmtime(cfg) > off_at:
            ev = "memory/aidp-config.yaml 已更新"
    except OSError:
        pass
    if not ev:
        return {"reprobed": False, "note": "尚无恢复证据（通知配置未变）"}
    errors = []
    for k in ("notify_enabled", "notify_disabled_reason", "notify_disabled_at"):
        # ⛔ 不得丢弃返回码：删失败却照打「🔓 通知通道已重开」= 恒报成功，
        #    而 notify_enabled=false 还在盘上，播报节点继续静默跳过。
        cp = subprocess.run([sys.executable, be, "--baseline", bp, "del", k],
                            capture_output=True, text=True, timeout=60)
        if cp.returncode != 0:
            errors.append("%s: %s" % (k, (cp.stderr or "").strip()[:80]))
    if errors:
        return {"reprobed": False, "note": "通知字段清除失败", "errors": errors}
    return {"reprobed": True, "evidence": ev}


# ── 环境类自动复探 / 显式解冻 / 人工解冻 ──────────────────────────────────────
ENV_ENUM_FILE = os.path.join(runtime_relpath("", __file__), "flows", "sprint-aiauto-test", "rationale.md")
REPROBE_BASE_SECONDS = 20 * 60        # 第 0 次复探：冻结后 20 分钟
REPROBE_MAX_INTERVAL = 4 * 3600       # 单次间隔封顶 4 小时
REPROBE_MAX_ATTEMPTS = 10             # 用尽后转人工（发一次告警）
FREEZE_FIELDS = ["needs_human", "aiauto_frozen_at", "probe_frozen_at", "freeze_reason",
                 "needs_human_reason"]
STREAK_FIELDS = ["dev_fail_streak", "dev_fail_phase", "dev_fail_reason", "cicd_run.cicd_retry_count",
                 "probe_fail_streak", "push_probe_fail_streak",
                 "prerelease_deploy_block_streak", "prerelease_test_hold_streak", "auto_retest_streak",
                 "test_loop_missing_streak", "cicd_unreachable_streak", "cicd_cli_fail_streak",
                 "aiauto_gate_fail_streak", "env_reprobe_attempts", "env_reprobe_last_at",
                 "env_reprobe_exhausted_at", "auto_fix_in_progress_since"]


class FreezeEnumError(RuntimeError):
    """冻结枚举权威表（rationale.md「冻结分类」）不可解析 / 无环境类行。"""


def env_class_reasons(root=None):
    """从冻结枚举权威表解析「解冻类别 = 环境类」的 reason 集合（⛔ 不在调用方手抄 case 列表）。

    ★ **fail-loud**：文件缺失 / 表格式漂移 / 一行环境类都解析不出时 → 抛 `FreezeEnumError`，
      ⛔ 绝不静默返回空集。空集会令 `fr not in <空集>` 恒真，把**所有**环境类冻结误判成
      「非环境类」→ 自动复探整类失效 → 环境类冻结永久停住且零告警（最难发现的一种静默故障）。
      需要「取不到就降级、不阻塞主流程」的纯展示场景，用 `env_class_reasons_safe()`。
    """
    base = root or str(project_root(__file__))
    p = os.path.join(base, ENV_ENUM_FILE)
    try:
        with open(p, encoding="utf-8") as stream:
            lines = stream.read().splitlines()
    except OSError as exc:
        raise FreezeEnumError(f"冻结枚举权威表不可读（{p}）：{exc}") from exc
    out = set()
    for ln in lines:
        m = re.match(r"^\|\s*`([a-z][a-z0-9-]{3,})`\s*\|\s*环境类\s*\|", ln)
        if m:
            out.add(m.group(1))
    if not out:
        raise FreezeEnumError(
            f"冻结枚举表「{ENV_ENUM_FILE}」解析出 0 条环境类 reason —— 表格式漂移或缺失。"
            "环境类自动复探会因此整类失效；修正该表的「解冻类别」列（至少一行『环境类』）后重试。")
    return out


def env_class_reasons_safe(root=None):
    """`env_class_reasons()` 的降级版：解析失败返回空集而非抛错。

    ⛔ 只用于**纯展示/提示**（如 fail_handle 的恢复指引），不得用于实际解冻判定 ——
      解冻判定必须走 `env_class_reasons()` 的 fail-loud，否则格式漂移会静默放走整类冻结。
    """
    try:
        return env_class_reasons(root)
    except FreezeEnumError:
        return set()


def _be_cmd(root, args):
    be = os.path.join(os.path.dirname(os.path.abspath(__file__)), "baseline_edit.py")
    bp = os.path.join(root, "memory", ".sprint-autopilot-baseline.json")
    return subprocess.run([sys.executable, be, "--baseline", bp] + args,
                          capture_output=True, text=True, timeout=60)


def _load_baseline(root):
    try:
        with open(os.path.join(root, "memory", ".sprint-autopilot-baseline.json"), encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else None
    except (OSError, ValueError):
        return None


def _clear_version(root, version, extra_fields=()):
    """清版本级冻结字段 + 同 reason/版本的顶层 aiauto_blocked_reason。返回失败说明列表。

    `stuck-phase` 另需重置**正在生效的停滞窗口**：它的判据分布在 `run_state`（开发链路）与
    `aiauto_run_state`（测试链路）两处，只清冻结字段不清计数，下个 tick 判据原封不动成立 →
    立刻重冻。而恢复指引给的正是本入口（`--manual`），照做就成了「解冻→重冻」死循环。
    两类窗口都重置，因为冻结 reason 不区分是哪条链路先撞的。
    """
    failed = []
    before = (_load_baseline(root) or {}).get("versions", {}).get(version) or {}
    if before.get("freeze_reason") == "plan-transient":
        dispatch_fields = ["subagent_retry_at", "subagent_retry_round", "subagent_retry_stage", "subagent_retry_phase"]
        extra_fields = [*extra_fields, *dispatch_fields]
        if before.get("current_build"):
            r = _be_cmd(root, ["--version", version, "--build", before["current_build"], "del", *dispatch_fields])
            if r.returncode:
                return ["清当前 build 调度退避状态失败"]
    r = _be_cmd(root, ["--version", version, "del", *FREEZE_FIELDS, *extra_fields])
    if r.returncode != 0:
        failed.append("del versions.%s 冻结字段 rc=%s %s" % (version, r.returncode, (r.stderr or "").strip()[:120]))
    if before.get("freeze_reason") == "stuck-phase":
        for key, label in (("run_state", "开发阶段"), ("aiauto_run_state", "测试阶段")):
            if not isinstance(before.get(key), dict):
                continue
            reset = _be_cmd(root, ["--version", version, "set", f"{key}.phase_enter_count", "1",
                                   f"{key}.phase_first_entered_at", "@now",
                                   f"{key}.phase_tick_id", '""'])
            if reset.returncode:
                failed.append(f"{label}停滞窗口重置失败")
    d = _load_baseline(root) or {}
    if d.get("aiauto_blocked_reason") == "frozen:%s@%s" % (before.get("freeze_reason"), version):
        r = _be_cmd(root, ["del", "aiauto_blocked_reason"])
        if r.returncode != 0:
            failed.append("del aiauto_blocked_reason rc=%s" % r.returncode)
    return failed


# 环境类冻结里「恢复动作就是改某个配置文件」的少数几类：文件在冻结后被改过即立即复探（不等退避）。
# 只认 mtime（与配置类解冻同一口径）；复探放行后重新冻结的 frozen_at 会晚于该 mtime，不会反复触发。
ENV_CONFIG_TRIGGERS = {"pipeline-unknown": ("memory/aidp-config.yaml",)}


def _config_changed_since(root, reason, frozen_at):
    if not frozen_at:
        return False
    for rel in ENV_CONFIG_TRIGGERS.get(reason, ()):
        try:
            if os.path.getmtime(os.path.join(root, rel)) > frozen_at:
                return True
        except OSError:
            continue
    return False


def env_reprobe(root, version, apply=False, now=None):
    """环境类冻结的自动复探：到期（冻结后 min(20min×2^n, 4h)）即放行一次，最多 10 次。"""
    import time as _t
    now = now if now is not None else _t.time()
    d = _load_baseline(root)
    if d is None:
        return {"reprobe": False, "applied": False, "note": "baseline 不可读"}
    vn = (d.get("versions") or {}).get(version) or {}
    fr = vn.get("freeze_reason") or ""
    out = {"version": version, "reason": fr, "reprobe": False, "applied": False, "exhausted": False}
    if not vn.get("needs_human") or not fr:
        out["note"] = "未冻结"
        return out
    try:
        _env_reasons = env_class_reasons(root if os.path.isfile(os.path.join(root, ENV_ENUM_FILE)) else None)
    except FreezeEnumError as exc:
        # ★ fail-loud：枚举表解析不出环境类时**绝不**把它当「非环境类」静默放走 ——
        #   那会让整类环境冻结永不复探。这里明确报错，让调用方/运维看到。
        out["note"] = f"冻结枚举权威表不可解析，无法判定环境类：{exc}"
        out["error"] = "freeze-enum-unreadable"
        return out
    if fr not in _env_reasons:
        out["note"] = "非环境类冻结，不走自动复探"
        return out
    try:
        attempts = int(vn.get("env_reprobe_attempts") or 0)
    except (TypeError, ValueError):
        attempts = 0
    last_at = _ts(vn.get("env_reprobe_last_at"))
    if last_at and _ts(vn.get("last_deployed_at")) > last_at:
        attempts = 0                    # 复探后环境已恢复过（有新部署）→ 退避重新计
    out["attempts"] = attempts
    frozen_at = _ts(vn.get("aiauto_frozen_at")) or _ts(vn.get("probe_frozen_at"))
    # 用户冻结后修了对应配置：即使退避次数已用尽，也再放行一次真实尝试（复探计数继续累加，仍有界）
    config_changed = _config_changed_since(root, fr, frozen_at)
    if attempts >= REPROBE_MAX_ATTEMPTS and not config_changed:
        out["exhausted"] = True
        out["note"] = "自动复探已用尽（%d 次），转人工：`autopilot_unfreeze.py --manual %s`" % (attempts, version)
        if apply and not vn.get("env_reprobe_exhausted_at"):
            _be_cmd(root, ["--version", version, "set", "env_reprobe_exhausted_at", "@now"])
            try:
                sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
                import aidp_paths
                aidp_paths.append_alert(root, kind="env-reprobe-exhausted", version=version,
                                        title="环境类冻结自动复探已用尽：%s" % fr, detail=out["note"])
            except Exception:  # noqa: BLE001
                pass
        return out
    wait = min(REPROBE_BASE_SECONDS * (2 ** attempts), REPROBE_MAX_INTERVAL)
    due = (frozen_at or now) + wait
    from datetime import datetime as _dt
    out["next_at"] = _dt.fromtimestamp(due).isoformat(timespec="seconds")
    if now < due and config_changed:
        out["trigger"] = "config-changed"      # 用户修了对应配置：不必再等退避间隔（最长 4 小时）
        due = now
    if now < due:
        out["note"] = "未到复探时刻"
        return out
    out["reprobe"] = True
    if apply:
        # 到期放行一次真实尝试：预算不能仍处于耗尽态；退避次数和冻结快照不属于重试预算。
        retry_fields = ["dev_fail_streak", "dev_fail_phase", "dev_fail_reason", "probe_fail_streak",
                        "push_probe_fail_streak", "prerelease_deploy_block_streak",
                        "cicd_unreachable_streak", "cicd_cli_fail_streak", "cicd_run.cicd_retry_count"]
        failed = []
        build = vn.get("current_build")
        if build:
            r = _be_cmd(root, ["--version", version, "--build", build, "del", *retry_fields])
            if r.returncode:
                failed.append("清当前 build 重试预算失败")
        # Phase 2 的 hold 只重判部署证据，不执行部署；需恢复到部署入口才可能产新证据。
        if fr == "deploy-unreachable" and (vn.get("run_state") or {}).get("next_phase") == "2-prerelease":
            r = _be_cmd(root, ["--version", version, "set", "run_state.next_phase", "3.2.1-deploy"])
            if r.returncode:
                failed.append("恢复部署游标失败")
        if not failed:
            failed = _clear_version(root, version, extra_fields=retry_fields)
        if failed:
            out.update(errors=failed, note="复探准备失败，未完成放行")
            return out
        r = _be_cmd(root, ["--version", version, "set", "env_reprobe_attempts", str(attempts + 1),
                           "env_reprobe_last_at", "@now"])
        if r.returncode != 0:
            failed.append("写 env_reprobe_attempts 失败")
        out["applied"] = not failed
        out["attempts"] = attempts + 1
        if failed:
            out["note"] = "⛔ 放行未完成：" + "；".join(failed)
            out["errors"] = failed        # 供 main 转成非零退出码：写盘失败不得报成功
    return out


def clear_if_reason(root, version, reason):
    """成功路径显式解冻：仅当该版 freeze_reason == reason 时清（幂等）。"""
    vn = ((_load_baseline(root) or {}).get("versions") or {}).get(version) or {}
    if vn.get("freeze_reason") != reason:
        return {"cleared": False, "note": "当前冻结原因不是 %s，不动" % reason,
                "reason_now": vn.get("freeze_reason") or ""}
    failed = _clear_version(root, version)
    return {"cleared": not failed, "reason": reason, "errors": failed}


def _budget_root_path(root, version):
    data = _load_baseline(root) or {}
    vn = (data.get("versions") or {}).get(version) or {}
    return vn.get("autopilot_root_context") or (data.get("autopilot") or {}).get("execution_context")


def renew_budget(root, version, budget, source):
    """用户续额根任务预算：沿 entry_context revise 的真实用户来源，不新造授权模型，不清零已用量。

    source 必须是用户真实请求（kind=user-text，保留 request_id 与原文）；预算值是新的绝对上限，
    未列出的资源保持原限额。续额后覆盖原耗尽项即自动解冻 budget-exhausted。
    """
    if not isinstance(source, dict) or source.get("kind") != "user-text":
        return {"renewed": False, "error": "续额必须有用户真实来源：--authorization-source 须为 kind=user-text 且含 request_id 与原话"}
    if not isinstance(budget, dict) or not budget:
        return {"renewed": False, "error": "--budget-json 必须是非空对象（资源名 -> 新的绝对上限）"}
    path = _budget_root_path(root, version)
    if not path:
        return {"renewed": False, "error": "baseline 无 %s 的根任务上下文，无法续额" % version}
    try:
        from entry_context import revise_context
        revise_context(root, path, authorization_source=source, execution_budget=budget)
        from execution_policy import budget_exhaustion
        status, items = budget_exhaustion(root, path)
    except (ValueError, OSError) as exc:
        return {"renewed": False, "error": "%s: %s" % (getattr(exc, "status", type(exc).__name__), exc)}
    out = {"renewed": True, "version": version, "budget_state": status, "unmet": items if status == "exhausted" else []}
    if status == "renewed":
        out["unfreeze"] = clear_if_reason(root, version, "budget-exhausted")
    return out


def manual_unfreeze(root, version):
    """人工解冻：清冻结四件套、复测上限冻结字段、顶层阻塞原因与该版全部失败计数。"""
    vn = ((_load_baseline(root) or {}).get("versions") or {}).get(version)
    if vn is None:
        return {"cleared": False, "note": "baseline 无版本 %s" % version}
    if vn.get("freeze_reason") == "budget-exhausted":
        path = _budget_root_path(root, version)
        status = "none"
        if path:
            try:
                from execution_policy import budget_exhaustion
                status, _ = budget_exhaustion(root, path)
            except (ValueError, OSError):
                pass
        if status == "exhausted":
            return {"cleared": False, "refused": True, "version": version,
                    "note": "预算仍耗尽，--manual 不会重置根预算（解冻后下个 tick 会立即再次冻结）；"
                            "请用户明确续额：--renew-budget %s --budget-json '{...}' --authorization-source '{\"kind\":\"user-text\",...}'" % version}
    failed = _clear_version(root, version, extra_fields=["needs_human_kind", "retest_cap_frozen_at",
                                                         *STREAK_FIELDS])
    return {"cleared": not failed, "version": version, "was": vn.get("freeze_reason")
            or vn.get("needs_human_kind") or "", "errors": failed}


def main():
    ap = argparse.ArgumentParser(description="autopilot / aiauto-test 冻结解冻入口（幂等）")
    ap.add_argument("reason", nargs="?", default=None,
                    help=f"前置熔断 reason，仅接受：{' / '.join(sorted(VALID))}")
    ap.add_argument("--aiauto-probe", metavar="VERSION", default=None,
                    help="改为判定该版本的 aiauto 冻结是否具备解冻证据（只判不写）")
    ap.add_argument("--aiauto-probe-all", action="store_true",
                    help="对全部 needs_human=true 的版本逐个探测（只判不写）——"
                         "被冻版本会被选版逻辑剔除，不遍历就永远探不到")
    ap.add_argument("--notify-reprobe", action="store_true",
                    help="复探里程碑通知通道：冷启动被关掉后，配置恢复即自动重开")
    ap.add_argument("--env-reprobe", metavar="VERSION", default=None,
                    help="环境类冻结自动复探（指数退避 20min×2^n、封顶 4h、最多 10 次）；配 --apply 才写")
    ap.add_argument("--apply", action="store_true", help="与 --env-reprobe 连用：到期即放行")
    ap.add_argument("--clear", metavar="VERSION", default=None,
                    help="成功路径显式解冻：仅当该版 freeze_reason == --reason 时清")
    ap.add_argument("--reason", dest="clear_reason", default="", help="与 --clear 连用")
    ap.add_argument("--manual", metavar="VERSION", default=None,
                    help="人工解冻：清该版冻结字段、复测上限冻结与全部失败计数")
    ap.add_argument("--renew-budget", metavar="VERSION", default=None,
                    help="用户续额该版根任务预算（须配 --budget-json 与 user-text 的 --authorization-source；不清零已用量）")
    ap.add_argument("--budget-json", type=json.loads, default=None, help="与 --renew-budget 连用：新的绝对上限，如 {\"elapsed_seconds\":14400}")
    ap.add_argument("--authorization-source", type=json.loads, default=None, help="与 --renew-budget 连用：用户真实请求来源")
    ap.add_argument("--root", default=".")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()
    if args.renew_budget:
        r = renew_budget(args.root, args.renew_budget, args.budget_json, args.authorization_source)
        print(json.dumps(r, ensure_ascii=False) if args.json else
              ("💳 %s 根预算已续额（%s）" % (args.renew_budget, r["budget_state"]) if r.get("renewed")
               else "⛔ %s" % r.get("error")))
        return 0 if r.get("renewed") else 2
    if args.env_reprobe:
        r = env_reprobe(args.root, args.env_reprobe, apply=args.apply)
        print(json.dumps(r, ensure_ascii=False) if args.json else
              ("🔓 %s 环境类复探放行（第 %s 次）" % (args.env_reprobe, r.get("attempts"))
               if r.get("applied") else "🔒 %s：%s" % (args.env_reprobe, r.get("note") or "到期可放行（未 --apply）")))
        # 「到期未放行」是正常态（rc=0）；只有**该放行却写盘失败**或**冻结枚举表不可解析**才是错。
        # ★ 后者（error="freeze-enum-unreadable"）必须非零 + stderr：表漂移会让环境类复探整类失效，
        #   若这里静默 rc=0，7×24 运行期没人看得到，环境类冻结会永久停住（2026-12 复审发现）。
        if r.get("errors"):
            sys.stderr.write("❌ 环境类复探写盘失败：%s\n" % r["errors"])
            return 1
        if r.get("error"):
            sys.stderr.write("❌ 环境类冻结枚举不可解析（%s）：%s\n"
                             % (r.get("error"), r.get("note") or ""))
            return 2
        return 0
    if args.clear:
        if not args.clear_reason:
            sys.stderr.write("❌ --clear 需要 --reason <freeze_reason>\n")
            return 2
        r = clear_if_reason(args.root, args.clear, args.clear_reason)
        print(json.dumps(r, ensure_ascii=False) if args.json else
              ("🔓 %s 已解冻（%s）" % (args.clear, args.clear_reason) if r.get("cleared") else "ℹ️ %s" % r.get("note", r)))
        # ⛔ 写失败必须非零：`errors` 非空 = 冻结字段还在盘上，而上面已经打印了「已解冻」。
        #    丢弃它 = 恒报成功，调用方与人都以为解冻了，下个 tick 照样被冻（本文件开篇的同病）。
        if r.get("errors"):
            sys.stderr.write("❌ 解冻写盘失败：%s\n" % r["errors"])
            return 1
        return 0
    if args.manual:
        r = manual_unfreeze(args.root, args.manual)
        print(json.dumps(r, ensure_ascii=False) if args.json else
              ("🔓 %s 已人工解冻（原冻结：%s）" % (args.manual, r.get("was") or "无") if r.get("cleared")
               else "⛔ %s" % (r.get("note") or r.get("errors"))))
        if r.get("refused"):
            return 2
        return 0 if r.get("cleared") or r.get("note") else 1
    if args.notify_reprobe:
        r = notify_reprobe(args.root)
        if args.json:
            print(json.dumps(r, ensure_ascii=False))
        elif r.get("reprobed"):
            print("🔓 里程碑通知通道已重开（%s）" % r["evidence"])
        else:
            print("🔒 里程碑通知保持关闭（%s）" % r.get("note", ""))
        # 「没有恢复证据」是正常态（rc=0）；清字段失败则必须非零，否则恒报「已重开」。
        if r.get("errors"):
            sys.stderr.write("❌ 通知字段清除失败：%s\n" % r["errors"])
            return 1
        return 0
    if args.aiauto_probe_all:
        res = aiauto_probe_all(args.root)
        if args.json:
            print(json.dumps(res, ensure_ascii=False))
        else:
            for r in res.get("probed") or []:
                mark = "🔓 可解冻" if r.get("unfreeze") else "🔒 保持冻结"
                print(f"{mark} {r['version']}（{r.get('evidence') or r.get('note') or r.get('reason')}）")
            if not res.get("probed"):
                print("ℹ️ 无 needs_human=true 的版本")
        return 0

    if args.aiauto_probe:
        res = aiauto_probe(args.root, args.aiauto_probe)
        if args.json:
            print(json.dumps(res, ensure_ascii=False))
        elif res.get("unfreeze"):
            print(f"🔓 {args.aiauto_probe} {res['evidence']} → 可解冻")
        else:
            print(f"🔒 {args.aiauto_probe} 保持冻结（{res.get('note') or res.get('reason')}）")
        return 0
    if not args.reason:
        sys.stderr.write("❌ 需要 reason 参数，或用 --aiauto-probe <VERSION>\n")
        return 2
    res = unfreeze(args.reason, args.root)
    if args.json:
        print(json.dumps(res, ensure_ascii=False))
    elif not res["ok"]:
        sys.stderr.write(f"❌ 未知 reason：{args.reason}（仅接受 {res['valid']}）\n")
    elif res.get("cleared"):
        print(f"✅ 已解冻前置熔断（reason={args.reason}）")
    return 0 if res["ok"] else 2


if __name__ == "__main__":
    sys.exit(main())
