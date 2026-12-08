#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""aidp_scheduler.py —— 7×24 无人值守的操作系统调度装配器（开发、测试与独立巡检定时任务）。

## 为什么用操作系统调度

`/sprint-autopilot`（开发链路）与 `/sprint-aiauto-test`（测试链路）都是「被反复唤起的单次执行体」。
Claude Code 会话内的 `/loop` 是会话级定时任务：会话关闭即停、定时任务 7 天后过期、只在会话空闲时触发，
同一会话里挂两条时实际串行。7×24 需要两个**独立进程**分别按周期唤起两条链路，互不阻塞，
并用第三个任务独立巡检（两条链路均未启动时也能告警），这正是操作系统调度器
（systemd timer / cron / launchd / Windows 计划任务）的职责。

每个定时任务调用 `AIDP_HOME/scripts/agent_loop.sh --once <命令> --unattended`：
agent_loop 负责选 Agent、拼非交互命令、补 `--no-loop`、flock 互斥、写日志；本脚本只负责装配与巡检。

## 子命令

    install    [--agent A] [--dev-interval 10m] [--test-interval 5m] [--platform P] [--dry-run] [--json]
               [--authorization-text "<用户原话>" [--authorization-request-id ID] [--auto-renew-budget N]]
    uninstall  [--platform P] [--dry-run] [--json]
    status     [--platform P] [--json]
    watchdog   [--quiet] [--json]          # 心跳巡检：定时唤醒时无心跳从首次巡检起计时，超时告警
    tick-result --command C --rc N [--tick-max S] [--log P] [--log-offset N]  # 所有失败归因、计数与告警
    tick-check  --command C [--token T] [--tick-args "<参数串>"] [--json]
                                           # 持链路锁后的唯一准入判据：退避 / 测试委派 / 授权来源 / 预算耗尽；
                                           # rc=4 跳过，rc=5 无授权来源（已告警）；不能调用 tick-result
    --self-check

平台（`--platform` 缺省自动判定）：
  systemd   Linux 且 `systemctl --user` 可用 → `~/.config/systemd/user/aidp-<项目>-{dev,test,watchdog}.{service,timer}`
  cron      Linux 无 systemd 用户实例 → 用户 crontab 中带 `# AIDP-SCHEDULER <项目>` 标记的三行
  launchd   macOS → `~/Library/LaunchAgents/com.aidp.<项目>.{dev,test,watchdog}.plist`
  schtasks  Windows → 只输出 `schtasks` 命令（需在 Git Bash / WSL 等可运行 bash 的环境下执行），不自动执行

配置：`memory/aidp-config.yaml` 的 `scheduler` 段（`dev_interval` / `test_interval` / `agent` / `stale_cycles` / `tick_max_seconds` / `exec`），
安装命令行参数优先。成功装配后将周期保存到 `memory/.aidp/scheduler-installation.json`；
watchdog / status 优先使用此快照，配置周期热改须重装才生效，无安装态（含手工 loop）时使用配置。
status 的 installation 返回上次成功装配快照，config 返回当前配置。失败重装保留旧快照，
不承诺回滚已执行的系统命令；dry-run 和 schtasks 仅输出命令，不写安装态。
心跳：开发链路 `autopilot_loop_heartbeat_at`、测试链路 `aiauto_test_heartbeat_at`（baseline 顶层）。

## 无头 tick 的授权来源（绝不伪造）

调度唤起的 autopilot tick 没有“本轮用户消息”。授权来源只有两种真实出处：用户在 `install --authorization-text`
给出的持续执行原话（落盘 `memory/.aidp/scheduler-authorization.json`，卸载即撤销），或用户在
`memory/aidp-config.yaml` 明确选择的 `execution_policy.authorization_source`（project-policy）。
tick-check 仅在“已有根不带持续来源”时据前者生成 `explicit-command` 来源（request_id=本轮令牌、persistent=true、
options=被调度命令原始参数），由 agent_loop 以 `AUTHORIZATION_SOURCE_JSON` 交给执行 LLM；两者都没有则
写 `loop-no-authorization` 告警（UNVERIFIED，去重）并停止本轮，而不是让执行 LLM 自编来源。模板默认/配置存在不是授权。

## 其他确定性处置（均在 tick-check）

  · 测试链路：待测版本无可信委派 → 刷新测试心跳 + 告警（按 version+build 去重，连续 3 轮）+ 标 `manifest-missing@V`，
    开发链路据此以 reason=manifest-missing 收尾，不再误称“测试链路未挂载”。
  · 开发链路：根预算耗尽（budget.json 旁的 exhausted.json 事实且限额未续）→ 以 reason=budget-exhausted 冻结；
    续额只能 `autopilot_unfreeze.py --renew-budget`（user-text 真实来源 + 新绝对上限），`--manual` 不重置预算。

## 退出码

  0 = 成功（watchdog：无陈旧链路）
  2 = 用法错 / 平台不支持 / 装配命令执行失败
  3 = watchdog 检出故障链路 / tick-result 连续失败达阈（本地告警可见）
  4 = tick-check 本轮跳过（退避 / 待测版本无可信委派；未执行，不记成功或失败）
  5 = tick-check 本轮不执行且已写告警：无授权来源（loop-no-authorization）
      或 headless 权限 deny 缺口（loop-headless-permission）
"""
import sys as _aidp_sys
from pathlib import Path as _AidpPath
_aidp_scripts = str(_AidpPath(__file__).resolve().parent)
if _aidp_scripts not in _aidp_sys.path:
    _aidp_sys.path.insert(0, _aidp_scripts)
from aidp_runtime import runtime_relpath, runtime_text
import argparse
import hashlib
import json
import os
import re
import shutil
import shlex
import subprocess
import sys
import time
from datetime import datetime, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

CHAINS = {
    "dev": {"command": "sprint-autopilot", "heartbeat": "autopilot_loop_heartbeat_at",
            "interval_key": "dev_interval", "label": "开发链路"},
    "test": {"command": "sprint-aiauto-test", "heartbeat": "aiauto_test_heartbeat_at",
             "interval_key": "test_interval", "label": "测试链路"},
}
PLATFORMS = ("systemd", "cron", "launchd", "schtasks")
BASELINE_REL = os.path.join("memory", ".sprint-autopilot-baseline.json")
ALERTS_REL = os.path.join("memory", ".aidp", "alerts.jsonl")
WATCHDOG_STATE_REL = os.path.join("memory", ".aidp", "scheduler-watchdog.json")
INSTALLATION_STATE_REL = os.path.join("memory", ".aidp", "scheduler-installation.json")
# 沿用旧路径兼容升级；现记录所有非零退出，只有成功执行才清零。
TICK_TIMEOUT_STATE_REL = os.path.join("memory", ".aidp", "tick-timeouts.json")
# 连续失败达阈后，原因 + rc 分键通知一次，直到成功恢复。兼容旧环境变量名。
try:
    TICK_TIMEOUT_ALERT_AFTER = max(1, int(os.environ.get("AIDP_TICK_TIMEOUT_ALERT_AFTER", "3") or 3))
except ValueError:
    TICK_TIMEOUT_ALERT_AFTER = 3
# 用户在 install 时明确给出的持续执行指令（无头 tick 的授权来源，缺失即停并告警，绝不伪造）。
AUTHORIZATION_STATE_REL = os.path.join("memory", ".aidp", "scheduler-authorization.json")
# 调度侧诊断去重状态（委派缺口 / 无授权告警），与失败退避状态分文件。
GAP_STATE_REL = os.path.join("memory", ".aidp", "scheduler-gaps.json")
DELEGATION_GAP_ALERT_AFTER = 3     # 待测版本连续多少轮无可信委派才升级为告警 + 阻塞标记
AUTH_ALERT_EVERY_SECONDS = 6 * 3600
# 根任务执行预算是有限硬顶（耗尽后只有用户原话续额一条路）：占用达此百分比起预警，避免「突然冻结」。
BUDGET_WARN_PCTS = (80, 95)
# 同一版本的 autopilot tick 连续因硬超时被杀达此次数 = 「无进展」（被 TERM 的 tick 到不了 Phase 出口，
# stuck_check 的计数不涨）：冻结该版（stuck-phase，仅人工解冻）并发 #4，不再无限重跑耗额度。
TICK_TIMEOUT_FREEZE_AFTER = 5
BUDGET_CAPACITY_NOTE = ("根任务预算（sprint-autopilot 默认 elapsed 7200 秒 / scanned_files 50000 / retries 12 等累计量，"
                        "跨 tick 累计，见 execution_policy.py COMMAND_BUDGETS；agents/processes 是并发上限，不累计）"
                        "是有限硬顶：真实耗尽即 budget-exhausted 冻结。续额必须有用户真实原话——要 0 人工，请在 install 时用 "
                        "`--auto-renew-budget N` 一次性授权 N 次自动续额（只放宽执行资源，不授予业务动作），"
                        "用完仍冻结等人，AI/调度不能自行重置")
TIMEOUT_RCS = (124, 137)
CRON_MARK = "# AIDP-SCHEDULER"
GRACE_SECONDS = 300
TICK_FINISH_GRACE_SECONDS = 180
MAX_BACKOFF_ROUNDS = 32


def env_file_values():
    """读取可选 KEY=VALUE / export KEY=VALUE 文件；只解引号，不展开或执行 shell。

    文件值覆盖进程环境，保持 agent_loop 历史优先级。非法行忽略，值永不输出诊断。
    """
    values = {}
    path = os.path.join(os.path.expanduser("~"), ".config", "aidp", "env")
    try:
        with open(path, encoding="utf-8") as fh:
            lines = fh.readlines()
    except FileNotFoundError:
        return values
    for line in lines:
        match = re.fullmatch(r"\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)=(.*)", line.rstrip("\r\n"))
        if not match:
            continue
        key, raw = match.groups()
        try:
            # comments=False 保留 webhook URL 中的 #；尾随空白注释单独处理。
            parts = shlex.split(raw, comments=False, posix=True)
        except ValueError:
            continue
        if not parts:
            value = ""
        elif len(parts) == 1 or (len(parts) > 1 and parts[1].startswith("#")):
            value = parts[0]
        else:
            continue
        if "\x00" not in value:
            values[key] = value
    return values


def scheduler_env():
    return dict(os.environ, **env_file_values())


def effective_tick_max(root, env=None):
    """wrapper 与独立巡检共享：env 文件 > 进程环境 > 项目配置 > 7200。"""
    env = scheduler_env() if env is None else env
    raw = env.get("AIDP_TICK_MAX_SECONDS") or scheduler_config(root).get("tick_max_seconds", 7200)
    text = str(raw)
    return int(text) if re.fullmatch(r"[0-9]+", text) else 7200


# ───────────────────────── 通用 ─────────────────────────

def parse_interval(text):
    """`30s` / `10m` / `1h` → 秒；非法返回 None。定时任务最小粒度 1 分钟。"""
    m = re.fullmatch(r"\s*(\d+)\s*([smh])\s*", str(text or ""))
    if not m:
        return None
    n, unit = int(m.group(1)), m.group(2)
    secs = n * {"s": 1, "m": 60, "h": 3600}[unit]
    return secs if secs >= 60 else None


def project_root(start="."):
    """调度目标根由调用参数决定，不依赖 Git 仓库探测。"""
    return os.path.abspath(start)


def project_slug(root):
    """项目标识：目录名（仅保留安全字符）+ 绝对路径短哈希，避免同名目录的定时任务互相覆盖。"""
    base = re.sub(r"[^A-Za-z0-9_-]+", "-", os.path.basename(os.path.abspath(root))).strip("-") or "project"
    h = hashlib.sha1(os.path.abspath(root).encode("utf-8")).hexdigest()[:8]
    return f"{base}-{h}"


_SCHEDULER_FALLBACK = {"dev_interval": "10m", "test_interval": "5m", "agent": "auto",
                       "stale_cycles": 3, "tick_max_seconds": 7200}


def scheduler_config(root):
    try:
        import aidp_config
        return aidp_config.scheduler_config(root)
    except Exception:  # noqa: BLE001
        # 默认值单一信源 = aidp_config.SCHEDULER_DEFAULTS；仅当 aidp_config 整体不可导入时才用这份兜底，
        # 一致性由 test_aidp_scheduler 的断言守住（改默认值只改 aidp_config）。
        return dict(_SCHEDULER_FALLBACK, exec={})


def detect_platform():
    if sys.platform == "darwin":
        return "launchd"
    if sys.platform.startswith(("win", "cygwin", "msys")):
        return "schtasks"
    if shutil.which("systemctl"):
        try:
            r = subprocess.run(["systemctl", "--user", "show-environment"],
                               capture_output=True, text=True, timeout=10)
            if r.returncode == 0:
                return "systemd"
        except (OSError, subprocess.SubprocessError):
            pass
    return "cron"


def _q(s):
    """POSIX shell 单引号转义。"""
    return "'" + str(s).replace("'", "'\"'\"'") + "'"


def chain_argv(root, chain):
    return ["/bin/bash", os.path.join(root, runtime_relpath("scripts/agent_loop.sh", __file__)),
            "--once", CHAINS[chain]["command"], "--unattended"]


def watchdog_argv(root):
    return [sys.executable, os.path.join(root, runtime_relpath("scripts/aidp_scheduler.py", __file__)),
            "watchdog", "--scheduled", "--root", root, "--quiet"]


def chain_env(agent):
    """定时任务环境：装配时刻的 PATH（调度器默认 PATH 通常找不到 claude / codex 等 CLI）+ 可选 AIDP_AGENT。

    通知 webhook、CICD 令牌等凭据环境变量不写进定时任务定义：放 `~/.config/aidp/env`（KEY=VALUE 行），
    由 agent_loop.sh 每轮加载。
    """
    env = {"PATH": os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin")}
    if agent and agent != "auto":
        env["AIDP_AGENT"] = agent
    return env


# ───────────────────────── 渲染 ─────────────────────────

def _systemd_span(secs):
    """systemd 按秒精确表达（不截断到分钟）：90s → 90s，90m → 5400s。"""
    return f"{secs}s"


def render_systemd(root, agent, intervals):
    """→ {文件路径: 内容}；落 `~/.config/systemd/user/`。"""
    slug = project_slug(root)
    d = os.path.join(os.path.expanduser("~"), ".config", "systemd", "user")
    files = {}
    for chain, meta in CHAINS.items():
        unit = f"aidp-{slug}-{chain}"
        env_lines = "".join(f"Environment=\"{k}={v}\"\n" for k, v in chain_env(agent).items())
        argv = " ".join(_q(a) if " " in a else a for a in chain_argv(root, chain))
        files[os.path.join(d, unit + ".service")] = (
            "[Unit]\n"
            f"Description=AIDP {meta['label']}（{meta['command']}）· {root}\n\n"
            "[Service]\n"
            "Type=oneshot\n"
            f"WorkingDirectory={root}\n"
            f"{env_lines}"
            f"ExecStart={argv}\n"
            "TimeoutStartSec=infinity\n")
        files[os.path.join(d, unit + ".timer")] = (
            "[Unit]\n"
            f"Description=AIDP {meta['label']} 定时器 · {root}\n\n"
            "[Timer]\n"
            "OnBootSec=2min\n"
            f"OnUnitInactiveSec={_systemd_span(intervals[chain])}\n"
            f"Unit={unit}.service\n"
            "Persistent=true\n\n"
            "[Install]\n"
            "WantedBy=timers.target\n")
    unit = f"aidp-{slug}-watchdog"
    argv = " ".join(_q(a) if " " in a else a for a in watchdog_argv(root))
    files[os.path.join(d, unit + ".service")] = (
        "[Unit]\n"
        f"Description=AIDP 心跳巡检 · {root}\n\n"
        "[Service]\n"
        "Type=oneshot\n"
        f"WorkingDirectory={root}\n"
        f"ExecStart={argv}\n")
    files[os.path.join(d, unit + ".timer")] = (
        "[Unit]\n"
        f"Description=AIDP 心跳巡检定时器 · {root}\n\n"
        "[Timer]\n"
        "OnBootSec=2min\n"
        "OnUnitActiveSec=5min\n"
        f"Unit={unit}.service\n"
        "Persistent=true\n\n"
        "[Install]\n"
        "WantedBy=timers.target\n")
    return files


def exact_period_error(plat, secs):
    """周期能否被该后端「精确恒定」表达。None = 可精确表达；否则返回拒绝原因（安装前 rc2，不截断、不改频率）。
    systemd / launchd 按秒原生表达，任何 ≥60s 的周期都精确；cron / schtasks 只有分钟粒度，须整除表达。"""
    if plat in ("systemd", "launchd"):
        return None
    if secs % 60:
        return "不是整分钟（cron / schtasks 只有分钟粒度，不能截断）"
    mins = secs // 60
    if plat == "schtasks":
        return None if mins <= 1439 else "超出 schtasks MINUTE 上限 1439 分钟"
    if plat == "cron":
        if mins < 60:
            return None if 60 % mins == 0 else "分钟周期须整除 60（如 5m / 10m / 20m / 30m）"
        if mins % 60:
            return "超过 1 小时的周期须为整小时"
        return None if 24 % (mins // 60) == 0 else "小时周期须整除 24（如 1h / 2h / 3h / 4h / 6h / 8h / 12h / 24h）"
    return None


def schedule_exactness_errors(plat, intervals):
    """逐链路检查；返回 [说明]（空 = 全部精确可表达）。"""
    out = []
    for chain, secs in intervals.items():
        why = exact_period_error(plat, secs)
        if why:
            out.append(f"{CHAINS[chain]['interval_key']}={secs}s：{why}")
    return out


def _cron_schedule(secs):
    mins = secs // 60
    if mins < 60:
        return f"*/{mins} * * * *"
    return f"0 */{mins // 60} * * *"


def render_cron(root, agent, intervals):
    """→ 带标记的 crontab 行列表。"""
    slug = project_slug(root)
    lines = []
    for chain in CHAINS:
        env = " ".join(f"{k}={_q(v)}" for k, v in chain_env(agent).items())
        cmd = " ".join(_q(a) for a in chain_argv(root, chain))
        lines.append(f"{_cron_schedule(intervals[chain])} cd {_q(root)} && "
                     f"{(env + ' ') if env else ''}{cmd} >/dev/null 2>&1 {CRON_MARK} {slug} {chain}")
    cmd = " ".join(_q(a) for a in watchdog_argv(root))
    lines.append(f"*/5 * * * * cd {_q(root)} && {cmd} >/dev/null 2>&1 {CRON_MARK} {slug} watchdog")
    return lines


def render_launchd(root, agent, intervals):
    slug = project_slug(root)
    d = os.path.join(os.path.expanduser("~"), "Library", "LaunchAgents")
    files = {}
    for chain, meta in CHAINS.items():
        label = f"com.aidp.{slug}.{chain}"
        args = "".join(f"    <string>{_xml(a)}</string>\n" for a in chain_argv(root, chain))
        env = chain_env(agent)
        env_xml = ""
        if env:
            env_xml = ("  <key>EnvironmentVariables</key>\n  <dict>\n"
                       + "".join(f"    <key>{_xml(k)}</key><string>{_xml(v)}</string>\n" for k, v in env.items())
                       + "  </dict>\n")
        log = os.path.join(root, "memory", ".aidp", "logs", f"launchd-{chain}.log")
        files[os.path.join(d, label + ".plist")] = (
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            '<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" '
            '"http://www.apple.com/DTDs/PropertyList-1.0.dtd">\n'
            '<plist version="1.0">\n<dict>\n'
            f"  <key>Label</key><string>{_xml(label)}</string>\n"
            f"  <key>ProgramArguments</key>\n  <array>\n{args}  </array>\n"
            f"  <key>WorkingDirectory</key><string>{_xml(root)}</string>\n"
            f"{env_xml}"
            f"  <key>StartInterval</key><integer>{intervals[chain]}</integer>\n"
            "  <key>RunAtLoad</key><true/>\n"
            f"  <key>StandardOutPath</key><string>{_xml(log)}</string>\n"
            f"  <key>StandardErrorPath</key><string>{_xml(log)}</string>\n"
            "</dict>\n</plist>\n")
    label = f"com.aidp.{slug}.watchdog"
    args = "".join(f"    <string>{_xml(a)}</string>\n" for a in watchdog_argv(root))
    log = os.path.join(root, "memory", ".aidp", "logs", "launchd-watchdog.log")
    files[os.path.join(d, label + ".plist")] = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" '
        '"http://www.apple.com/DTDs/PropertyList-1.0.dtd">\n'
        '<plist version="1.0">\n<dict>\n'
        f"  <key>Label</key><string>{_xml(label)}</string>\n"
        f"  <key>ProgramArguments</key>\n  <array>\n{args}  </array>\n"
        f"  <key>WorkingDirectory</key><string>{_xml(root)}</string>\n"
        "  <key>StartInterval</key><integer>300</integer>\n"
        "  <key>RunAtLoad</key><true/>\n"
        f"  <key>StandardOutPath</key><string>{_xml(log)}</string>\n"
        f"  <key>StandardErrorPath</key><string>{_xml(log)}</string>\n"
        "</dict>\n</plist>\n")
    return files


def _xml(s):
    return str(s).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def render_schtasks(root, agent, intervals, uninstall=False):
    slug = project_slug(root)
    cmds = []
    for chain in (*CHAINS, "watchdog"):
        name = f"AIDP\\{slug}-{chain}"
        if uninstall:
            cmds.append(f'schtasks /Delete /TN "{name}" /F')
            continue
        if chain == "watchdog":
            # ⛔ 不写死 python3：Windows 上通常只有 python / py，写死即 "不是内部或外部命令"。
            #    systemd / cron / launchd 三条路径早已走 watchdog_argv()（sys.executable），
            #    唯独这里漏了 —— 而 schtasks 恰恰只在 Windows 上用。
            argv = " ".join(_q(a) if " " in a else a for a in watchdog_argv(root))
            inner = f"cd '{root}' && {argv}"
            mins = 5
        else:
            env = "".join(f"export {k}={v}; " for k, v in chain_env(agent).items())
            inner = runtime_text(
                f"cd '{root}' && {env}__AIDP_HOME__/scripts/agent_loop.sh --once {CHAINS[chain]['command']} --unattended",
                __file__,
            )
            mins = intervals[chain] // 60
        cmds.append(f'schtasks /Create /SC MINUTE /MO {mins} /TN "{name}" /TR "bash -lc \\"{inner}\\"" /F')
    return cmds


# ───────────────────────── 装配 ─────────────────────────

def _run(argv):
    try:
        r = subprocess.run(argv, capture_output=True, text=True, timeout=60)
        return r.returncode, (r.stdout or "") + (r.stderr or "")
    except (OSError, subprocess.SubprocessError) as e:
        return 127, str(e)


def _read_crontab():
    rc, out = _run(["crontab", "-l"])
    return out.splitlines() if rc == 0 else []


def _write_crontab(lines):
    try:
        r = subprocess.run(["crontab", "-"], input="\n".join(lines) + "\n",
                           capture_output=True, text=True, timeout=60)
        return r.returncode, (r.stderr or "")
    except (OSError, subprocess.SubprocessError) as e:
        return 127, str(e)


def resolve_intervals(root, a):
    cfg = scheduler_config(root)
    out = {}
    for chain, meta in CHAINS.items():
        raw = getattr(a, meta["interval_key"], None) or cfg.get(meta["interval_key"])
        secs = parse_interval(raw)
        if secs is None:
            raise ValueError(f"{meta['interval_key']}={raw!r} 非法（形如 90s / 10m / 45m / 1h，最小 1 分钟）")
        out[chain] = secs
    return out


CLAUDE_REQUIRED_ALLOW = ("Bash", "Agent", "Skill")


def _effective_agent(root, agent=None):
    """计算本轮实际生效的 Agent（`AIDP_AGENT` 环境变量 > 传入 agent > scheduler.agent > detect > claude）。
    判不出时返回 ""（不做按 Agent 的检查）。install_preflight 与 tick-check 共用同一判据。"""
    raw = os.environ.get("AIDP_AGENT") or agent
    if not raw:
        try:
            raw = (scheduler_config(root) or {}).get("agent") or "auto"
        except Exception:  # noqa: BLE001
            raw = "auto"
    eff = str(raw).split(",", 1)[0]
    if eff == "auto":
        try:
            import agent_env
            eff = (agent_env.detect_agents(root) or ["claude"])[0]
        except Exception:  # noqa: BLE001 —— 判不出就不做按 Agent 的检查
            eff = ""
    return eff


def _claude_permission_rules(root):
    """用户级 + 项目级 settings 里的 (allow, deny) 规则；读不到的文件当空。"""
    allow, deny = [], []
    for path in (os.path.expanduser("~/.claude/settings.json"),
                 os.path.join(root, ".claude", "settings.json"),
                 os.path.join(root, ".claude", "settings.local.json")):
        try:
            with open(path, encoding="utf-8") as fh:
                permissions = (json.load(fh) or {}).get("permissions") or {}
            allow.extend(permissions.get("allow") or [])
            deny.extend(permissions.get("deny") or [])
        except (OSError, ValueError, AttributeError, TypeError):
            continue
    return allow, deny


def _claude_allow_gaps(root):
    """`.claude/settings.json` 的 permissions.allow 未覆盖的必需工具（读不到配置视为全缺）。"""
    allow, deny = _claude_permission_rules(root)
    # 细粒度规则不证明整轮可执行（Bash(python3:*) 不能覆盖 git/curl）；仍提示人工核验。
    return [t for t in CLAUDE_REQUIRED_ALLOW if t not in allow
            or any(isinstance(x, str) and (x == t or x.startswith(t + "(")) for x in deny)]


def _claude_denied_tools(root):
    """被 permissions.deny **整体**禁用的必需工具（`Bash` / `Bash(*)` 这类）。

    与 allow 缺口不同，这是确定性证据：deny 优先于 allow，且在 bypass 权限模式下同样生效，
    无头 tick 一调用该工具就被拒、整轮零进展。allow 缺口则可能由更宽的权限模式或托管策略补上，只能 WARN。
    """
    _allow, deny = _claude_permission_rules(root)
    whole = lambda rule, tool: isinstance(rule, str) and rule.strip() in (tool, tool + "(*)", tool + "(:*)")  # noqa: E731
    return [t for t in CLAUDE_REQUIRED_ALLOW if any(whole(x, t) for x in deny)]


def _env_file_has(key):
    """`~/.config/aidp/env`（agent_loop 每轮加载）里是否给了非空的 KEY。"""
    try:
        with open(os.path.join(os.path.expanduser("~"), ".config", "aidp", "env"), encoding="utf-8") as fh:
            return any(ln.strip().startswith(key + "=") and ln.strip()[len(key) + 1:].strip()
                       for ln in fh)
    except OSError:
        return False


def _notify_readiness(root):
    """通知渠道就绪度（离线本地判定，不发送探测）-> {ready, reason}。判不出按未就绪，不抛。"""
    try:
        import notify
        rep = notify.check_notify_config(root)
        return {"ready": bool(rep.get("ready")), "reason": rep.get("reason") or rep.get("status") or ""}
    except Exception as exc:  # noqa: BLE001 —— 预检旁路，不得阻断 install/status
        return {"ready": False, "reason": f"无法判定（{type(exc).__name__}）"}


def install_preflight(root, agent, plat):
    """装配前预检 → (errors, warnings)。

    ⛔ 装上一个注定跑不起来的定时任务比不装更糟：每轮都失败、而失败只落在没人看的日志里。
    """
    errors, warns = [], []
    # ★ 枚举校验：scheduler.agent 写错（如 foo）此前只在每轮 tick 才暴露，装上即注定每轮失败。
    from aidp_config import SCHEDULER_AGENTS
    bad = [x.strip() for x in str(agent or "auto").split(",") if x.strip() and x.strip() not in SCHEDULER_AGENTS]
    if bad:
        errors.append("scheduler.agent / --agent 含未知取值 %s（可选：%s，可用逗号给出备选顺序）"
                      % ("/".join(bad), "/".join(SCHEDULER_AGENTS)))
    if plat in ("systemd", "cron", "launchd"):
        if not shutil.which("flock"):
            try:
                import file_lock  # noqa: F401
                warns.append("未找到 flock 命令：agent_loop 将退回 python3 file_lock（POSIX flock / Windows LockFileEx）加锁")
            except ImportError:
                errors.append("既无 flock 命令也无可用的 python3 文件锁（file_lock）：agent_loop 无法互斥，定时任务每轮都会拒绝执行")
        if not (shutil.which("timeout") or shutil.which("gtimeout")):
            warns.append("未找到 timeout / gtimeout：agent_loop 将用 python3 回退实现 tick 硬超时"
                         "（macOS 可 `brew install coreutils` 获得 gtimeout）")
    cfg = scheduler_config(root)
    eff = _effective_agent(root, agent)
    if eff == "dsh" and not (os.environ.get("AIDP_AGENT_EXEC") or (cfg.get("exec") or {}).get("dsh")
                             or _env_file_has("AIDP_AGENT_EXEC")):
        errors.append("Agent=dsh 没有内置的非交互执行命令：请先在 memory/aidp-config.yaml 的 "
                      "scheduler.exec.dsh 配置（{prompt} 为占位符），否则每轮 agent_loop 都会 exit 2")
    if eff == "claude":
        denied = _claude_denied_tools(root)
        if denied:
            errors.append(f"permissions.deny 整体禁用了 {'/'.join(denied)}：deny 优先于 allow 且 bypass 模式下同样生效，"
                          "无人值守 tick 必被拒绝、整轮零进展（rc=0 也不会被记账）。请先由用户解除该 deny 再安装；"
                          "仅「未配置 allow」不在此列，那只给 WARN")
        gaps = _claude_allow_gaps(root)
        if gaps:
            warns.append(f"permissions.allow 尚不能确认覆盖 {'/'.join(gaps)}（含用户级与项目级配置）："
                         "请核验所需 Bash/Agent/Skill 与（浏览器实测时）mcp__chrome-* 细粒度规则及 deny；headless 未授权调用会被拒，"
                         "且 rc=0 的整轮零进展不会被记账，首个 tick 后请核对日志。"
                         "安装器只读检查，不改权限、不注入权限绕过参数；确认后可把下列规则并入 .claude/settings.json 的 "
                         'permissions.allow：["Bash", "Agent", "Skill"]（需更细粒度时按项目安全要求收窄，如 Bash(python3:*)、Bash(git:*)）')
    # ★ 无人值守首个 tick 才暴露的前置缺口，改在安装时一次性列出（用户只需处理一次）
    try:
        from aidp_config import branch_policy as _branch_policy
        if _branch_policy(root).get("needs_choice"):
            errors.append("development.branch_policy 尚未选择（Git 项目）：无人值守无法询问，首个写 code/** 的子 Agent 会被入口门拒绝并"
                          "累计失败。请先由用户选择一次：`python3 aidp_config.py set development.branch_policy current|new`")
    except Exception:  # noqa: BLE001 —— 预检旁路，判不出不阻断安装
        pass
    try:
        from aidp_config import project_visibility as _visibility
        if _visibility(root).get("needs_choice"):
            warns.append("project.visibility 尚未选择：无人值守无法询问，凭据一律按 public 口径处理（写 `${ENV:示例值}`，字面真实口令判 ERROR）。"
                         "团队内闭源项目请由用户选择一次：`python3 aidp_config.py set project.visibility internal|public`")
    except Exception:  # noqa: BLE001 —— 预检旁路，判不出不阻断安装
        pass
    if not os.path.isfile(os.path.join(root, "docs", "architecture", "技术选型.md")):
        warns.append("docs/architecture/技术选型.md 不存在：若 PRD 也没有技术边界声明，autopilot 规划阶段会冻结等人补声明（D3 门）。"
                     "请在挂载前补齐技术选型或在 PRD 中声明技术边界，避免首个版本才停下")
    ready = _notify_readiness(root)
    if not ready["ready"]:
        warns.append(f"通知渠道未就绪（{ready['reason']}）：冻结 #4 / loop-tick-hung / loop-agent-quota 等告警将只写本地台账 "
                     "memory/.aidp/alerts.jsonl，无人值守时没人看得到。请先配置 memory/aidp-config.yaml 的 "
                     "notify（enabled + channels）并运行 notify.py --check-config --json")
    return errors, warns


def do_install(root, a):
    cfg = scheduler_config(root)
    agent = a.agent or cfg.get("agent") or "auto"
    intervals = resolve_intervals(root, a)
    plat = a.platform or detect_platform()
    res = {"action": "install", "platform": plat, "root": root, "agent": agent,
           "intervals": intervals, "dry_run": bool(a.dry_run), "files": {}, "commands": [], "notes": []}
    # ★ 副作用前拒绝：不能精确恒定表达的周期不截断、不改频率，任何文件 / 任务 / crontab 都不写
    exact_errs = schedule_exactness_errors(plat, intervals)
    if exact_errs:
        res["error"] = (f"{plat} 无法精确表达下列周期（{'；'.join(exact_errs)}）。未写入任何文件或计划任务；"
                        "请改用可精确表达的周期，或换用 systemd / launchd（按秒精确）")
        return 2, res
    errs, warns = install_preflight(root, agent, plat)
    res["warnings"] = warns
    if errs:
        res["error"] = "；".join(errs)
        return 2, res
    auth_text = (getattr(a, "authorization_text", None) or "").strip()
    auto_renew = getattr(a, "auto_renew_budget", 0)
    request_id = (getattr(a, "authorization_request_id", None) or "").strip()
    try:
        _check_install_authorization(auth_text, request_id, auto_renew, load_authorization(root))
    except ValueError as exc:
        res["error"] = str(exc)
        return 2, res
    if not auth_text and not authorization_available(root, "sprint-autopilot"):
        res["warnings"].append(
            "未记录用户持续执行指令：无头 autopilot tick 没有可追溯的授权来源，每轮将以 UNVERIFIED 写告警并停止"
            "（kind=loop-no-authorization）。请在用户明确要求持续运行后用 `install --authorization-text \"<用户原话>\"` 重装；"
            "模板默认或配置存在不构成授权。")
    if auth_text and not auto_renew:
        res["warnings"].append(
            "未授权自动续额（auto-renew-budget=0）：autopilot 累计预算（elapsed_seconds / retries 等）耗尽后将冻结，"
            "只能由用户原话续额；多 Sprint 长周期版本不承诺 0 人工。续额次数 N 只能来自用户本次明确授权，AI 不得自选，"
            "获授权后用 `install --authorization-text \"<用户原话>\" --auto-renew-budget N` 重装。")
    if plat == "systemd":
        files = render_systemd(root, agent, intervals)
        res["files"] = files
        units = sorted(os.path.basename(p) for p in files if p.endswith(".timer"))
        res["commands"] = [["systemctl", "--user", "daemon-reload"]] + \
            [["systemctl", "--user", "enable", "--now", u] for u in units]
        res["notes"].append("注销登录后仍要运行时执行一次：loginctl enable-linger \"$USER\"")
    elif plat == "cron":
        lines = render_cron(root, agent, intervals)
        res["cron_lines"] = lines
    elif plat == "launchd":
        files = render_launchd(root, agent, intervals)
        res["files"] = files
        res["commands"] = [["launchctl", "load", "-w", p] for p in sorted(files)]
    elif plat == "schtasks":
        res["commands"] = render_schtasks(root, agent, intervals)
        res["notes"].append("Windows 计划任务需手工在管理员终端执行上述 schtasks 命令（需可运行 bash 的环境）")
        if auth_text and not a.dry_run:
            try:
                res["authorization"] = record_authorization(root, auth_text, request_id, auto_renew=auto_renew)
            except (ValueError, OSError) as exc:
                res["error"] = str(exc)
                return 2, res
        return 0, res
    else:
        res["error"] = f"不支持的平台：{plat}"
        return 2, res
    res["notes"].append(runtime_text('非交互执行需 Agent 预授权工具权限，详见 __AIDP_HOME__/reference/agent-tools.md 第三节', __file__))
    if a.dry_run:
        return 0, res
    from baseline_edit import LockedBaseline
    # ★ 先落授权、再启用定时器：启用后第一轮 tick 就可能触发，授权晚于启用会让那一轮以 UNVERIFIED 告警停下；
    #   而「已启用却记不下授权」更糟（每轮都无来源）。授权写不进去就根本不启用；启用失败则把授权回退到安装前状态，
    #   不留下「没装上调度、授权文件却已更新」的半成品（卸载即撤销，同口径）。
    auth_snapshot, installed = None, False
    if auth_text:
        auth_snapshot = _authorization_snapshot(root)
        try:
            res["authorization"] = record_authorization(root, auth_text, request_id, auto_renew=auto_renew)
        except (ValueError, OSError) as exc:
            res["error"] = str(exc)
            return 2, res
    try:
        rc = _activate_schedule(root, plat, intervals, res, LockedBaseline)
        installed = rc == 0
    finally:
        if auth_text and not installed:
            _authorization_restore(root, auth_snapshot)
            res.pop("authorization", None)
    return rc, res


def _authorization_snapshot(root):
    """装配前的授权文件原始字节（不存在 → None），供启用失败时回退。"""
    try:
        with open(os.path.join(root, AUTHORIZATION_STATE_REL), "rb") as fh:
            return fh.read()
    except OSError:
        return None


def _authorization_restore(root, snapshot):
    path = os.path.join(root, AUTHORIZATION_STATE_REL)
    try:
        if snapshot is None:
            if os.path.exists(path):
                os.remove(path)
        else:
            tmp = path + ".restore"
            with open(tmp, "wb") as fh:
                fh.write(snapshot)
            os.replace(tmp, path)
    except OSError:
        pass  # 回退失败只会留下一份用户确实给出过的授权，不放宽任何权限；装配错误本身已报告。


def _activate_schedule(root, plat, intervals, res, LockedBaseline):
    """写单元 / crontab 并启用；成功 0，失败 2（错误写入 res["error"]）。"""
    # 装配与记录共用一把锁，避免并发重装把较早的周期覆盖到较晚的任务上。
    # 只有全部成功才写回；dry-run / schtasks 仅输出命令均不会进入此处。
    with LockedBaseline(os.path.join(root, INSTALLATION_STATE_REL), write=True) as locked:
        locked.write = False
        os.makedirs(os.path.join(root, "memory", ".aidp", "logs"), exist_ok=True)
        if plat == "cron":
            slug = project_slug(root)
            keep = [ln for ln in _read_crontab() if f"{CRON_MARK} {slug} " not in ln]
            rc, err = _write_crontab(keep + res["cron_lines"])
            if rc != 0:
                res["error"] = f"crontab 写入失败：{err.strip()[:200]}"
                return 2
        else:
            for p, body in res["files"].items():
                os.makedirs(os.path.dirname(p), exist_ok=True)
                with open(p, "w", encoding="utf-8") as fh:
                    fh.write(body)
            for argv in res["commands"]:
                rc, out = _run(argv)
                if rc != 0:
                    res["error"] = f"{' '.join(argv)} 失败（rc={rc}）：{out.strip()[:200]}"
                    return 2
        locked.data = {"platform": plat, "intervals": intervals,
                       "installed_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
        locked.write = True
    return 0


def _check_install_authorization(text, request_id, auto_renew, previous=None):
    """预览与落盘共用校验；续额次数只能来自同次真实用户指令。"""
    from execution_policy import _text
    if type(auto_renew) is not int or auto_renew < 0:
        raise ValueError("--auto-renew-budget 必须为非负整数（0 表示不授权自动续额）")
    if (text or auto_renew) and not _text(text):
        raise ValueError("--auto-renew-budget N>0 必须同次提供真实 --authorization-text；不接受模板/占位值")
    if not previous or not text:
        return
    old_auto = previous.get("auto_renew") or {}
    if request_id and previous.get("install_request_id") == request_id:
        if previous.get("text") != text or old_auto.get("max", 0) != auto_renew:
            raise ValueError("同一 authorization-request-id 的授权原文或自动续额次数冲突")
    elif old_auto.get("pending"):
        raise ValueError("自动续额 pending 尚未完成，不能替换其授权来源；请先恢复原续额")


def record_authorization(root, text, request_id=None, auto_renew=0):
    """落盘用户在 install 时明确给出的持续执行指令；之后每个 autopilot tick 据此生成确定性授权来源。

    auto_renew = 用户在同一次授权里同意的「根预算自动续额」次数上限（0 = 不授权，耗尽即冻结等人）。
    续额只放宽执行资源额度，不授予任何业务动作；用完次数后仍按原路径冻结。
    """
    import uuid
    from baseline_edit import LockedBaseline
    from execution_policy import _text
    if not _text(text):
        raise ValueError("--authorization-text 必须是用户真实的持续执行指令原文")
    text, request_id = text.strip(), (request_id or "").strip()
    _check_install_authorization(text, request_id, auto_renew)
    with LockedBaseline(os.path.join(root, AUTHORIZATION_STATE_REL), write=True) as locked:
        locked.write = False
        previous = locked.data
        _check_install_authorization(text, request_id, auto_renew, previous)
        if request_id and previous.get("install_request_id") == request_id:
            rec = previous  # 同来源重装保留 used / history / pending，不重置次数。
        else:
            rec = {"kind": "explicit-command", "persistent": True, "text": text,
                   "install_request_id": request_id or "scheduler-install-" + uuid.uuid4().hex,
                   "recorded_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                   "auto_renew": {"max": auto_renew, "used": 0, "history": []}}
            locked.data, locked.write = rec, True
    out = {k: rec[k] for k in ("install_request_id", "recorded_at")}
    out["auto_renew_budget"] = (rec.get("auto_renew") or {}).get("max", 0)
    return out


def load_authorization(root):
    """读 install 时记录的持续指令；缺失或字段不合法返回 None（不补默认、不从配置推断）。"""
    from execution_policy import _text
    try:
        with open(os.path.join(root, AUTHORIZATION_STATE_REL), encoding="utf-8") as fh:
            rec = json.load(fh)
    except (OSError, ValueError):
        return None
    if (not isinstance(rec, dict) or rec.get("persistent") is not True or not _text(rec.get("text"))
            or not _text(rec.get("install_request_id"))):
        return None
    return rec


def _root_has_persistent_source(root, command):
    """与 entry_context._pipeline_source(persistent=True) 同判据：已有根上是否带可持续的命令来源。

    返回 True/False；上下文不可读返回 None（由调用方按需处理，不当作有来源）。
    """
    from aidp_paths import baseline
    try:
        state = json.loads(_AidpPath(baseline(root)).read_text(encoding="utf-8"))
        path = (state.get("autopilot") or {}).get("execution_context")
        if not isinstance(path, str) or not path:
            return False
        from entry_context import load_context
        ctx = load_context(root, path)
    except (OSError, ValueError, KeyError, TypeError):
        return None
    for src in ctx.get("authorization_source") or []:
        if not isinstance(src, dict) or str(src.get("command", "")).lstrip("/") != command:
            continue
        if src.get("kind") == "project-policy" or (src.get("kind") == "explicit-command"
                                                    and src.get("persistent") is True):
            return True
    return False


def _chosen_project_policy(root, command):
    """用户在配置里明确选择的持续执行策略（execution_policy.authorization_source，须指向本命令）。"""
    try:
        from aidp_config import read_execution_policy
        policy = read_execution_policy(root)
    except (OSError, ValueError, ImportError):
        return False
    source = (policy or {}).get("authorization_source") or {}
    return str(source.get("command", "")).lstrip("/") == command


def authorization_available(root, command):
    return load_authorization(root) is not None or _chosen_project_policy(root, command)


def tick_authorization(root, command, token, args_text):
    """无头 autopilot tick 的授权来源 -> (status, source|None, info)。

    not-needed：已有根带持续来源或用户已选 project-policy；supplied：用 install 时记录的用户指令确定性生成；
    missing：需要来源却没有用户指令（调用方必须告警并停止，不能让执行 LLM 自编来源）。
    """
    if command != "sprint-autopilot":
        return "not-needed", None, {}
    has = _root_has_persistent_source(root, command)
    if has or _chosen_project_policy(root, command):
        return "not-needed", None, {}
    rec = load_authorization(root)
    if rec is None:
        return "missing", None, {"detail": "既无已有根的持续来源，也无 install 时记录的用户持续指令"}
    try:
        options = shlex.split(args_text or "")
    except ValueError:
        options = (args_text or "").split()
    source = {"kind": "explicit-command", "request_id": token, "command": "/" + command,
              "persistent": True, "text": rec["text"], "options": [o for o in options if o.startswith("--")],
              "install_request_id": rec["install_request_id"]}
    return "supplied", source, {}


def do_uninstall(root, a):
    plat = a.platform or detect_platform()
    slug = project_slug(root)
    res = {"action": "uninstall", "platform": plat, "root": root, "dry_run": bool(a.dry_run),
           "removed": [], "commands": []}
    dummy = {c: 600 for c in CHAINS}
    if plat == "systemd":
        files = sorted(render_systemd(root, "auto", dummy))
        res["commands"] = [["systemctl", "--user", "disable", "--now", os.path.basename(p)]
                           for p in files if p.endswith(".timer")] + [["systemctl", "--user", "daemon-reload"]]
        res["removed"] = files
    elif plat == "launchd":
        files = sorted(render_launchd(root, "auto", dummy))
        res["commands"] = [["launchctl", "unload", "-w", p] for p in files]
        res["removed"] = files
    elif plat == "cron":
        res["removed"] = [ln for ln in _read_crontab() if f"{CRON_MARK} {slug} " in ln] if not a.dry_run else []
    elif plat == "schtasks":
        res["commands"] = render_schtasks(root, "auto", dummy, uninstall=True)
        return 0, res
    else:
        res["error"] = f"不支持的平台：{plat}"
        return 2, res
    if a.dry_run:
        return 0, res
    from baseline_edit import LockedBaseline
    with LockedBaseline(os.path.join(root, INSTALLATION_STATE_REL), write=True) as locked:
        locked.write = False
        if plat == "cron":
            keep = [ln for ln in _read_crontab() if f"{CRON_MARK} {slug} " not in ln]
            rc, err = _write_crontab(keep)
            if rc != 0:
                res["error"] = f"crontab 写入失败：{err.strip()[:200]}"
                return 2, res
        else:
            timers_first = [c for c in res["commands"] if "daemon-reload" not in c]
            for argv in timers_first:
                rc, out = _run(argv)
                # 未装过时仍幂等；有任务文件却停用失败，不能清除其安装周期。
                if rc != 0 and any(os.path.isfile(p) for p in res["removed"]):
                    res["error"] = f"{' '.join(argv)} 失败（rc={rc}）：{out.strip()[:200]}"
                    return 2, res
            for p in res["removed"]:
                try:
                    os.remove(p)
                except FileNotFoundError:
                    pass
            for argv in res["commands"]:
                if "daemon-reload" in argv:
                    rc, out = _run(argv)
                    if rc != 0:
                        res["error"] = f"{' '.join(argv)} 失败（rc={rc}）：{out.strip()[:200]}"
                        return 2, res
        if locked.data.get("platform") == plat:
            # 空记录表示无已知安装；保留锁 inode，不能删锁文件制造第二把锁。
            locked.data = {}
            locked.write = True
    try:
        os.remove(os.path.join(root, AUTHORIZATION_STATE_REL))   # 卸载即撤销 install 时的持续指令
    except FileNotFoundError:
        pass
    return 0, res


# ───────────────────────── 心跳巡检 ─────────────────────────

def _parse_ts(v):
    if not v:
        return None
    try:
        dt = datetime.fromisoformat(str(v).replace("Z", "+00:00"))
    except (ValueError, TypeError):
        return None
    if dt.tzinfo is None:
        dt = dt.astimezone()
    return dt


def lock_started_at(path):
    """持锁方写进锁文件的本轮起点（epoch 秒）；读不到返回 None。

    写方：`agent_loop.sh` 取得锁**之后**写 `{"owner":"agent_loop","started_at":…}`，
    直接 tick 的持久占位（`autopilot_tick_flags.py parse`）写同一格式。
    """
    try:
        with open(path, encoding="utf-8") as fh:
            raw = fh.read().strip()
    except OSError:
        return None
    if not raw:
        return None
    try:
        v = json.loads(raw)
        v = v.get("started_at") if isinstance(v, dict) else v
        return float(v)
    except (ValueError, TypeError):
        return None


def lock_hold_age(root, command, now=None):
    """锁被持有了多久（秒）。未被持有返回 None。

    ★ 判据优先取锁文件内容里的 `started_at`（持锁方取得锁后写入）；内容缺失时退回 mtime。
    ⛔ 不能只看 mtime：旧版 agent_loop 用 `9>"$lock"` 在 flock **之前**截断打开，
    每次「上一轮仍在运行，跳过」都会刷新 mtime → 持锁时长恒 ≈ 一个调度周期 → 挂死永不判出。
    """
    if not lock_held(root, command):
        return None
    p = os.path.join(root, "memory", ".aidp", "locks", f"loop-{command}.lock")
    started = lock_started_at(p)
    try:
        if started is None:
            started = os.path.getmtime(p)
        return max(0, int((time.time() if now is None else now.timestamp()) - started))
    except OSError:
        return None


def lock_held(root, command):
    """该链路的 agent_loop 互斥锁当前是否被持有（= 一轮正在执行，长 tick 不算失联）。"""
    p = os.path.join(root, "memory", ".aidp", "locks", f"loop-{command}.lock")
    if not os.path.isfile(p):
        return False
    import file_lock
    try:
        with open(p, "a+", encoding="utf-8") as fh:
            try:
                file_lock.lock(fh, blocking=False)
            except BlockingIOError:
                return True
            # 直接 tick 的持久占位跨工具调用保留，只有 finish 才清除。
            fh.seek(0)
            try:
                rec = json.loads(fh.read() or "{}")
                reserved = isinstance(rec, dict) and rec.get("owner") == "session"
            except ValueError:
                reserved = False
            file_lock.unlock(fh)
            return reserved
    except OSError:
        return False
    return False


def installed_schedule(root):
    """上次成功装配的周期快照；只读原子替换后的完整文件，不把配置热改当成已重装。"""
    try:
        with open(os.path.join(root, INSTALLATION_STATE_REL), encoding="utf-8") as fh:
            state = json.load(fh)
    except FileNotFoundError:
        return {}
    if not isinstance(state, dict):
        raise ValueError("scheduler 安装态必须是 JSON 对象")
    if not state:
        return {}
    intervals = state.get("intervals")
    if state.get("platform") not in PLATFORMS or not isinstance(intervals, dict) or any(
            type(intervals.get(c)) is not int or intervals[c] < 60 for c in CHAINS):
        raise ValueError("scheduler 安装态周期无效，请重新 install")
    return state


def heartbeat_report(root, now=None, intervals=None):
    cfg = scheduler_config(root)
    installed = installed_schedule(root).get("intervals", {})
    now = now or datetime.now(timezone.utc)
    try:
        with open(os.path.join(root, BASELINE_REL), encoding="utf-8") as fh:
            bl = json.load(fh)
        if not isinstance(bl, dict):
            bl = {}
    except (OSError, ValueError):
        bl = {}
    out = {}
    for chain, meta in CHAINS.items():
        secs = (intervals or {}).get(chain) or installed.get(chain) \
            or parse_interval(cfg.get(meta["interval_key"])) \
            or parse_interval(_SCHEDULER_FALLBACK[meta["interval_key"]])
        threshold = int(cfg.get("stale_cycles") or 3) * secs + GRACE_SECONDS
        # 允许硬超时后的 TERM/KILL 与记账通知收尾；环境覆盖与 wrapper 使用同一解析器。
        hung_threshold = max(threshold, effective_tick_max(root) + TICK_FINISH_GRACE_SECONDS, 3600)
        raw = bl.get(meta["heartbeat"])
        dt = _parse_ts(raw)
        age = int((now - dt).total_seconds()) if dt else None
        out[chain] = {"command": meta["command"], "heartbeat_key": meta["heartbeat"],
                      "heartbeat_at": raw, "age_seconds": age, "threshold_seconds": threshold,
                      "state": "unknown" if dt is None else ("stale" if age > threshold else "fresh")}
        if lock_held(root, meta["command"]):
            # ⛔ 「持锁 = 正在跑」**不能无上限**：Agent 进程挂死（网络悬停 / 模型侧无响应 /
            #    等一个永不回来的工具结果）时锁被永久持有，后续每次调度都被
            #    `agent_loop.sh` 的 `flock -n` 判成「上一轮仍在运行，跳过」，而这里又判
            #    `running` —— 于是**永不 stale、永不告警、告警台账一行不写**。
            #    tick 内部的 stuck 熔断也救不了：那跑在 tick 里，而 tick 根本没开始。
            #    净效果 = 整条链路静默停摆、零信号、无恢复路径（G-AUTOPILOT-6 的非法形态）。
            hold = lock_hold_age(root, meta["command"], now=now)
            out[chain]["lock_hold_seconds"] = hold
            out[chain]["lock_hung_threshold_seconds"] = hung_threshold
            if hold is not None and hold > hung_threshold:
                out[chain]["state"] = "hung"    # 持锁超期 = 挂死，必须响
            else:
                out[chain]["state"] = "running"     # 本轮仍在执行（长 tick），不判失联
    return out


def _append_alert(root, rec):
    path = os.path.join(root, ALERTS_REL)
    try:
        import aidp_paths
        fn = getattr(aidp_paths, "alerts_ledger", None)
        if callable(fn):
            path = fn(root)
    except Exception:  # noqa: BLE001
        pass
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
        return path
    except OSError:
        return None


def _notify_alert(root, rec, title):
    """状态锁释放后通知；失败留本地台账，不输出子进程中的凭据。"""
    notify = os.path.join(root, runtime_relpath("scripts/notify.py", __file__))
    try:
        result = subprocess.run([sys.executable, notify, "--auto", "--alert", "--header-color", "red",
                                 "--title", title, "--section", rec["message"], "--repo-root", root],
                                capture_output=True, text=True, timeout=90, cwd=root, env=scheduler_env())
        status = "sent" if result.returncode == 0 else f"exit-{result.returncode}"
    except (OSError, subprocess.SubprocessError):
        status = "unavailable"
    if status != "sent":
        failure = {"at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                   "source": "aidp_scheduler", "kind": "loop-notify-failed", "command": rec["command"],
                   "alert_kind": rec["kind"], "status": status,
                   "message": f"通知未送达（{status}），原始告警保留在本地台账"}
        _append_alert(root, failure)
        sys.stderr.write(f"[AIDP-ALERT] {failure['message']}\n")
    return status


def do_watchdog(root, a, now=None, send_notify=True):
    from baseline_edit import LockedBaseline
    notifications = []
    with LockedBaseline(os.path.join(root, WATCHDOG_STATE_REL), write=True) as locked:
        if not isinstance(locked.data, dict):
            raise ValueError("watchdog 状态必须是 JSON 对象")
        rc, res = _watchdog(root, a, locked.data, notifications, now=now)
    res["notifications"] = [_notify_alert(root, rec, title) for rec, title in notifications] if send_notify else []
    return rc, res


def _watchdog(root, a, state, notifications, now=None):
    # 状态读取、心跳判断、去重标记与原子写回全部处于同一把锁内。
    rep = heartbeat_report(root, now=now)
    now = now or datetime.now(timezone.utc)
    stale, alerted = [], []
    for chain, r in rep.items():
        missing_key = f"{chain}_missing_since"
        if r["state"] == "unknown" and not getattr(a, "scheduled", False):
            continue
        if r["state"] == "unknown":
            missing_since = _parse_ts(state.get(missing_key))
            if missing_since is None:
                missing_since = now
                state[missing_key] = now.isoformat()
            r["age_seconds"] = max(0, int((now - missing_since).total_seconds()))
            if r["age_seconds"] > r["threshold_seconds"]:
                r["state"] = "running" if lock_held(root, r["command"]) else "never-started"
            else:
                state.pop(chain, None)
        else:
            state.pop(missing_key, None)
        if r["state"] not in ("stale", "never-started", "hung"):
            if r["state"] == "fresh":
                state.pop(chain, None)
            continue
        stale.append(chain)
        marker = r["heartbeat_at"] if r["state"] == "stale" else r["state"]
        if state.get(chain) == marker:
            continue                      # 同一失联状态只告警一次
        label = CHAINS[chain]["label"]
        last = f"最后心跳 {r['heartbeat_at']}" if r["heartbeat_at"] else "从未收到心跳"
        if r["state"] == "hung":
            msg = (runtime_text(
                f"{label}（{r['command']}）本轮 tick 已持锁 {(r.get('lock_hold_seconds') or 0) // 60} 分钟"
                f"未结束（上限 {(r.get('lock_hung_threshold_seconds') or 0) // 60} 分钟，{last}）——"
                "疑似 Agent 进程挂死，后续每轮调度都会被互斥锁跳过、链路已静默停摆。"
                "处置：确认原 tick 已停止；OS tick 终止后会释放 flock，直接 tick 用其原 token 调 "
                "autopilot_tick_flags.py finish --command <链路> --lock-token <原token>。"
                "禁止删除锁文件（会形成两把不同 inode 的锁并放行并发）。"
                "再跑 python3 __AIDP_HOME__/scripts/aidp_scheduler.py status 复核", __file__))
        else:
            msg = (runtime_text(f"{label}（{r['command']}）已 {r['age_seconds'] // 60} 分钟无心跳"
                   f"（阈值 {r['threshold_seconds'] // 60} 分钟，{last}）。"
                   "请检查定时任务：python3 __AIDP_HOME__/scripts/aidp_scheduler.py status", __file__))
        rec = {"at": datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds"),
               "source": "aidp_scheduler.watchdog", "kind": {
                   "never-started": "loop-heartbeat-never-started",
                   "hung": "loop-tick-hung"}.get(r["state"], "loop-heartbeat-stale"),
               "chain": chain, "command": r["command"], "heartbeat_at": r["heartbeat_at"],
               "age_seconds": r["age_seconds"], "threshold_seconds": r["threshold_seconds"],
               "message": msg}
        ledger = _append_alert(root, rec)
        sys.stderr.write(f"[AIDP-ALERT] {msg}\n")
        if ledger:
            state[chain] = marker
            alerted.append(chain)
        else:
            sys.stderr.write("[AIDP-ALERT] 告警台账写入失败，下次巡检重试\n")
        notifications.append((rec, f"{label}心跳中断"))
    return (3 if stale else 0), {"action": "watchdog", "chains": rep, "stale": stale, "alerted": alerted}


def tick_failure_kind(root, a):
    """只读本轮日志尾 16KiB 作归因；不把可能含凭据的原文写入通知或台账。"""
    rc = int(a.rc)
    if rc in TIMEOUT_RCS:
        return "loop-tick-timeout"
    text = ""
    if a.log:
        path = a.log if os.path.isabs(a.log) else os.path.join(root, a.log)
        try:
            with open(path, "rb") as fh:
                fh.seek(0, os.SEEK_END)
                fh.seek(max(0, fh.tell() - 16384, int(getattr(a, "log_offset", 0) or 0)))
                text = fh.read(16384).decode("utf-8", errors="replace").lower()
        except OSError:
            pass
    if re.search(r"insufficient[_ -]quota|quota.{0,40}(?:exceed|exhaust)|credit balance.{0,30}(?:low|insufficient)|"
                 r"(?:usage|spending|billing) limit|out of credits|额度不足|余额不足|配额.{0,12}(?:耗尽|超限)", text):
        return "loop-agent-quota"
    if re.search(r"\b429\b|rate[_ -]?limit|too many requests|请求过于频繁", text):
        return "loop-agent-rate-limit"
    if re.search(r"\b(?:401|403)\b|unauthori[sz]ed|authentication.{0,20}(?:fail|error)|invalid[_ -](?:api[_ -])?key|"
                 r"(?:token|credentials?).{0,20}(?:expir|invalid)|not logged in|鉴权失败|认证失败", text):
        return "loop-agent-auth"
    if rc == 127 or re.search(r"command not found|(?:cli|executable).{0,30}not found", text):
        return "loop-agent-cli-missing"
    return "loop-agent-failed"


def test_handoff_context(root, execution_context=None):
    """独立进程只继承明确测试交接；命令名、activeContext、历史 build 不构成委派。"""
    from entry_context import load_context
    from execution_policy import validate_test_binding
    from aidp_paths import baseline
    state = json.loads(_AidpPath(baseline(root)).read_text(encoding="utf-8"))
    handoff = state.get("aiauto") or {}
    path = execution_context or handoff.get("execution_context")
    if not isinstance(path, str) or not path:
        raise ValueError("缺可追溯测试委派 aiauto.execution_context")
    context = load_context(root, path)
    validate_test_binding(root, context, context["version"], context.get("build_id"))
    node = (state.get("versions") or {}).get(context["version"]) or {}
    if node.get("current_build") != context.get("build_id"):
        raise ValueError("测试委派不是当前版本当前 build，拒绝历史 build")
    if node.get("internal_released_at"):
        raise ValueError("测试委派所属版本已内部发布，不能重放旧交接")
    row = next((item for item in node.get("builds", []) if item.get("build") == context["build_id"]), {})
    if row.get("ai_report_finalized"):
        raise ValueError("测试委派 build 已定稿，不能重放旧交接")
    return path, context


def _pending_test_nodes(root):
    """已部署、未内部发布、且当前 build 仍需测试的版本 -> [(version, build)]。

    “需测试”= 当前 build 未定稿，且尚无晚于最近部署的测试完成时刻。已测完未发布的窗口
    （aiauto_tested_at ≥ last_deployed_at 或 build 已 finalized）不再算待测目标，
    否则会被当成“有待测却无委派”而无故跳过、停刷心跳。
    """
    from aidp_paths import baseline
    try:
        state = json.loads(_AidpPath(baseline(root)).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    if not isinstance(state, dict):
        return []
    out = []
    for version, node in sorted((state.get("versions") or {}).items()):
        if not (isinstance(node, dict) and node.get("phase_beta_done_at") and not node.get("internal_released_at")):
            continue
        build = node.get("current_build") or ""
        row = next((b for b in node.get("builds") or [] if isinstance(b, dict) and b.get("build") == build), {})
        if row.get("ai_report_finalized"):
            continue
        tested, deployed = _parse_ts(node.get("aiauto_tested_at")), _parse_ts(node.get("last_deployed_at"))
        if tested and (not deployed or tested >= deployed):
            continue
        out.append((version, build))
    return out


def _test_target_selection(root):
    """逐版本只读选择原根；一个版本的跳过选择不得吞掉另一版本的待测交接。

    复用根选择器：同版当前 incoming 优先，跨版回到版本索引；缺失/损坏不借宽根，
    保留为待诊断目标。只在所有待测版本均明确跳过时返回 skipped，不创建授权或预算。
    """
    from aidp_paths import baseline
    from entry_context import resolve_autopilot_root
    nodes = _pending_test_nodes(root)
    if not nodes:
        return "none", []
    try:
        state = json.loads(_AidpPath(baseline(root)).read_text(encoding="utf-8"))
        current = (state.get("autopilot") or {}).get("execution_context")
    except (OSError, ValueError, AttributeError):
        return "target", nodes
    pending = []
    for version, build in nodes:
        try:
            selected = resolve_autopilot_root(root, version, execution_context=current or None,
                                              existing_only=True)
            allowed = set(selected["context"]["allowed_actions"])
            if not {"live-tests", "full-regression"} & allowed:
                continue
        except (OSError, ValueError, KeyError, TypeError):
            pass  # 无可信根不等于用户跳过；只告警，不执行测试。
        pending.append((version, build))
    return ("target", pending) if pending else ("skipped", [])


def _test_target_state(root):
    """与命令入口共用 target / skipped / none；版本根选择见 _test_target_selection。"""
    return _test_target_selection(root)[0]


def _has_pending_test_target(root):
    return _test_target_state(root) == "target"


def _gap_update(root, mutate):
    """锁内读改写调度诊断状态；返回 mutate 的结果。状态不可写时退化为不去重，不阻断 tick。"""
    from baseline_edit import LockedBaseline
    try:
        with LockedBaseline(os.path.join(root, GAP_STATE_REL), write=True) as locked:
            if not isinstance(locked.data, dict):
                locked.data = {}
            return mutate(locked.data)
    except (OSError, SystemExit):
        return mutate({})


def _refresh_heartbeat(root, chain):
    """链路确实存活但本轮被确定性拦下：刷新该链路心跳，让 watchdog 看到的是具体告警而非“无心跳”。"""
    from baseline_edit import LockedBaseline
    try:
        with LockedBaseline(os.path.join(root, BASELINE_REL), write=True) as locked:
            if isinstance(locked.data, dict):
                locked.data[CHAINS[chain]["heartbeat"]] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    except (OSError, SystemExit):
        pass


def _set_blocked_marker(root, value, only_if=None):
    """写/清顶层 aiauto_blocked_reason；清除只在当前值恰为本模块所写的标记时发生。"""
    from baseline_edit import LockedBaseline
    try:
        with LockedBaseline(os.path.join(root, BASELINE_REL), write=True) as locked:
            if not isinstance(locked.data, dict):
                return
            cur = str(locked.data.get("aiauto_blocked_reason") or "")
            if value is None:
                if cur.startswith("manifest-missing@") and (only_if is None or cur == only_if):
                    locked.data.pop("aiauto_blocked_reason", None)
            elif not cur:
                locked.data["aiauto_blocked_reason"] = value
    except (OSError, SystemExit):
        pass


def _note_delegation_gap(root, exc):
    """待测版本无可信委派：刷新测试链路心跳；连续达阈按 version+build 去重写一次告警并标记阻塞原因。"""
    _state, nodes = _test_target_selection(root)
    version, build = nodes[0] if nodes else ("", "")
    key = f"{version}|{build}"
    reason = "待测版本无可信委派/清单缺失"
    _refresh_heartbeat(root, "test")

    def mutate(data):
        gap = data.get("delegation") if isinstance(data.get("delegation"), dict) else {}
        if gap.get("key") != key:
            gap = {"key": key, "streak": 0, "alerted": False}
        gap["streak"] += 1
        due = gap["streak"] >= DELEGATION_GAP_ALERT_AFTER and not gap["alerted"]
        if due:
            gap["alerted"] = True
        data["delegation"] = gap
        return gap["streak"], due

    streak, due = _gap_update(root, mutate)
    out = {"gap_streak": streak, "gap_reason": reason, "version": version, "build": build, "alerted": False}
    if due:
        msg = (f"{reason}：{version}（{build}）已部署待测，但没有可核验的测试委派（{exc}）；测试链路保持存活但不会执行测试。"
               "请检查开发链路是否已产出并交接测试清单（manifest），补齐前测试不会启动")
        out["alerted"] = bool(_append_alert(root, {
            "at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "source": "agent_loop",
            "kind": "test-delegation-unverified", "command": "sprint-aiauto-test", "version": version,
            "build": build, "streak": streak, "message": msg}))
        sys.stderr.write(f"[AIDP-ALERT] {msg}\n")
        _set_blocked_marker(root, f"manifest-missing@{version}")
    return out


def _clear_delegation_gap(root):
    """委派恢复（或不再有待测目标）：清去重状态与本模块写的阻塞标记。"""
    if not os.path.exists(os.path.join(root, GAP_STATE_REL)):
        return   # 健康 tick 不制造状态文件
    def mutate(data):
        gap = data.pop("delegation", None)
        return gap if isinstance(gap, dict) else None
    gap = _gap_update(root, mutate)
    if gap and gap.get("alerted") and gap.get("key"):
        _set_blocked_marker(root, None, only_if=f"manifest-missing@{gap['key'].split('|', 1)[0]}")


def _run_script(root, name, *argv):
    """以项目根为 cwd 调同目录脚本（失败处置等），返回退出码；超时/缺失按失败 2。"""
    try:
        return subprocess.run([sys.executable, os.path.join(HERE, name), *argv], cwd=root,
                              capture_output=True, text=True, timeout=120).returncode
    except (OSError, subprocess.SubprocessError):
        return 2


def _budget_headroom(root):
    """各版本根任务预算占用 -> [{version, max_pct, max_resource, resources}]（只读；读不到的版本跳过）。"""
    from aidp_paths import baseline
    try:
        state = json.loads(_AidpPath(baseline(root)).read_text(encoding="utf-8"))
        from execution_policy import budget_usage
    except (OSError, ValueError, ImportError):
        return []
    out = []
    for version, node in sorted((state.get("versions") or {}).items() if isinstance(state, dict) else []):
        if isinstance(node, dict) and node.get("autopilot_root_context"):
            usage = budget_usage(root, node["autopilot_root_context"])
            if usage:
                out.append(dict(usage, version=version, frozen=bool(node.get("needs_human"))))
    return out


def _warn_budget_near_exhaustion(root, command="sprint-autopilot"):
    """占用首次越过 80% / 95% 时各发一条告警（按版本+档位去重）；返回本次新告警的版本列表。

    只预警、不放宽：续额仍只能由用户真实来源经 autopilot_unfreeze --renew-budget 完成。
    """
    fired = []
    for row in _budget_headroom(root):
        key = f"{row['version']}"
        if row["frozen"]:
            continue
        if row["max_pct"] < BUDGET_WARN_PCTS[0]:
            # 占用回落到首档以下（典型：用户续额抬高了上限）→ 清该版去重记录，
            # 否则续额后 80% / 95% 预警永久失声，第二次耗尽只剩冻结时那一条。
            def reset(data, key=key):
                seen = data.get("budget_warned")
                if isinstance(seen, dict) and key in seen:
                    del seen[key]
                    return True
                return False
            _gap_update(root, reset)
            continue
        level = max(p for p in BUDGET_WARN_PCTS if row["max_pct"] >= p)

        def mutate(data, key=key, level=level):
            seen = data.setdefault("budget_warned", {})
            prev = int(seen.get(key) or 0)
            if prev >= level:
                if prev > level:   # 部分续额后档位下降：只下调记录（锁内改写即落盘），不重复发本档告警
                    seen[key] = level
                return False
            seen[key] = level
            return True
        if not _gap_update(root, mutate):
            continue
        res = row["resources"][row["max_resource"]]
        msg = (f"根任务执行预算接近耗尽：{row['version']} 的 {row['max_resource']} 已用 {res['used']}/{res['limit']}"
               f"（{row['max_pct']}%）。耗尽后该版整体冻结（budget-exhausted），只有用户明确续额才能恢复："
               f"`autopilot_unfreeze.py --renew-budget {row['version']} --budget-json '{{...}}' "
               "--authorization-source '{\"kind\":\"user-text\",...}'`。请在冻结前决定是否续额")
        rec = {"at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "source": "agent_loop",
               "kind": "loop-budget-near-exhausted", "command": command, "version": row["version"],
               "message": msg}
        _append_alert(root, rec)
        sys.stderr.write(f"[AIDP-ALERT] {msg}\n")
        _notify_alert(root, rec, f"[AIDP] {row['version']} 执行预算已用 {row['max_pct']}%")
        fired.append(row["version"])
    return fired


def _reap_previous_tick_slots(root, a):
    """tick 开始时回收同链路上一轮遗留的并发槽位/排队票据（崩溃或被 kill 的子 Agent 不会永久占满 agents 池）。"""
    from aidp_paths import baseline
    try:
        state = json.loads(_AidpPath(baseline(root)).read_text(encoding="utf-8"))
        from execution_policy import reap_slots
    except (OSError, ValueError, ImportError):
        return 0
    total = 0
    for node in (state.get("versions") or {}).values() if isinstance(state, dict) else ():
        path = node.get("autopilot_root_context") if isinstance(node, dict) else None
        if not path:
            continue
        try:
            total += reap_slots(root, path, a.command, keep_tick=getattr(a, "token", "") or "")["reaped"]
        except (ValueError, OSError, KeyError, TypeError):
            continue
    return total


def _auto_renew_budget(root, version, path, items):
    """用户在 install 时一次性授权的自动续额：耗尽时在次数上限内放宽根预算，再解冻。成功返回 True。

    只放宽执行资源额度（每次加一个 sprint-autopilot 基本量），来源是 install 记录的用户原话；
    不授予 deploy/full-regression 等业务动作，不清零已用量；次数用完或失败则返回 False，沿原路径冻结等人。
    """
    try:
        from baseline_edit import LockedBaseline
        from execution_policy import COMMAND_BUDGETS, CONCURRENT_RESOURCES, budget_exhaustion
        from entry_context import load_context
        import autopilot_unfreeze as unfreeze
        ledger = os.path.join(root, AUTHORIZATION_STATE_REL)
        if not load_authorization(root):
            return False
        # 第一段事务先固定来源、绝对目标和已消费次数。退出锁并成功落盘后，才允许 revise。
        with LockedBaseline(ledger, write=True) as locked:
            locked.write = False
            rec = locked.data
            auto = rec.get("auto_renew")
            if (not isinstance(auto, dict) or type(auto.get("max")) is not int
                    or type(auto.get("used")) is not int or not 0 <= auto["used"] <= auto["max"]):
                return False
            pending = auto.get("pending")
            if pending:
                if pending.get("version") != version or pending.get("path") != path:
                    return False
            else:
                if auto["used"] >= auto["max"] or budget_exhaustion(root, path)[0] != "exhausted":
                    return False
                base = COMMAND_BUDGETS["sprint-autopilot"]
                limits = load_context(root, path)["execution_budget"]
                new = {row["resource"]: limits[row["resource"]] + base[row["resource"]] for row in items
                       if row["resource"] in base and row["resource"] in limits
                       and row["resource"] not in CONCURRENT_RESOURCES}
                if not new:
                    return False
                number = auto["used"] + 1
                pending = {"version": version, "path": path, "number": number, "new_limits": new,
                           "at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                           "source": {"kind": "user-text", "request_id": f"{rec['install_request_id']}#auto-renew-{number}",
                                      "text": rec["text"], "persistent": True}}
                auto["used"], auto["pending"] = number, pending
                locked.write = True
        # 第二段持同一台账锁重放。其他 tick/重装不能覆盖 pending，也不能重复消费次数。
        with LockedBaseline(ledger, write=True) as locked:
            locked.write = False
            auto = locked.data.get("auto_renew") or {}
            if auto.get("pending") != pending:
                return budget_exhaustion(root, path)[0] == "renewed"
            result = unfreeze.renew_budget(root, version, pending["new_limits"], pending["source"])
            if not result.get("renewed") or (result.get("unfreeze") or {}).get("errors"):
                return False
            # 即使这一基本量尚不足以覆盖耗尽项，次数也已消费，不能重复领取。
            auto.setdefault("history", []).append({"version": version, "at": pending["at"],
                "number": pending["number"], "new_limits": pending["new_limits"]})
            del auto["pending"]
            locked.write = True
    except (ImportError, OSError, ValueError, KeyError, TypeError):
        return False
    try:
        from aidp_paths import append_alert
        append_alert(root, kind="loop-budget-auto-renewed", version=version, renewal=f"{auto['used']}/{auto['max']}",
                     new_limits=pending["new_limits"], budget_state=result.get("budget_state"),
                     note="根预算按 install 时的用户授权自动续额；只放宽累计执行资源，不授予业务动作")
    except (ImportError, OSError, ValueError):
        pass
    return result.get("budget_state") != "exhausted"


def _freeze_exhausted_budgets(root):
    """根任务预算耗尽且未续额：按 budget-exhausted 冻结该版（幂等；不清零任何预算）。返回已冻结版本。"""
    from aidp_paths import baseline
    try:
        state = json.loads(_AidpPath(baseline(root)).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    if not isinstance(state, dict):
        return []
    roots = {}
    rec = load_authorization(root) or {}
    pending = (rec.get("auto_renew") or {}).get("pending") or {}
    for version, node in (state.get("versions") or {}).items():
        if not isinstance(node, dict) or not node.get("autopilot_root_context"):
            continue
        recovering = pending.get("version") == version and pending.get("path") == node["autopilot_root_context"]
        if not node.get("needs_human") or (node.get("freeze_reason") == "budget-exhausted" and recovering):
            roots[version] = (node["autopilot_root_context"], recovering, bool(node.get("needs_human")))
    frozen = []
    try:
        from execution_policy import budget_exhaustion
    except ImportError:
        return []
    for version, (path, recovering, already_frozen) in sorted(roots.items()):
        status, items = budget_exhaustion(root, path)
        if status != "exhausted" and not recovering:
            continue
        if _auto_renew_budget(root, version, path, items):
            continue
        if already_frozen:
            continue
        need = ",".join(f"{row['resource']}>={row['required']}" for row in items)
        rc = _run_script(root, "autopilot_fail_handle.py", "--version", version, "--phase", "budget-exhausted",
                         "--reason", "budget-exhausted", "--freeze-now", "--extra", f"budget_exhausted_need={need}",
                         "--why", f"根任务执行预算已耗尽（{need}），子任务不得自行扩预算；需用户明确续额")
        if rc in (0, 3):
            frozen.append(version)
    return frozen


def _headless_permission_gap(root):
    """每 tick 复查 headless 权限 deny 缺口（安装期已查一次，但用户之后可能改 settings）。

    返回被 permissions.deny **整体**禁用的请求工具列表（确定性证据：deny 优先于 allow、
    bypass 模式同样生效 → 无头 tick 一调用就被拒、整轮零进展）。空列表 = 无缺口。
    ⛔ 只报整体 deny（`Bash` / `Bash(*)` 这类）；「未配置 allow」既不可靠、也只 WARN，不在此处反复告警。
    ★ **仅当实际生效 Agent 是 claude 时检查**（与 install_preflight 的 `eff=="claude"` 门一致）：
      项目用 codex/dsh 时 `.claude/settings.json` 里残留的 deny 与此链路无关，误拦会让非 Claude 链路持续停摆。
    """
    try:
        if _effective_agent(root) != "claude":
            return []
        return _claude_denied_tools(root)
    except Exception:  # noqa: BLE001 —— 诊断失败不得阻断 tick
        return []


def _permission_alert_due(root):
    """headless 权限 deny 告警按时间去重：每 AUTH_ALERT_EVERY_SECONDS 秒最多一条（不刷屏）。

    ⚠️ 不是「解除后下一次缺口立即再响」——`permission_alerted_at` 无清除路径，缺口持续期间
    始终按 6h 间隔提醒（足以让运维看到、又不刷屏）；缺口消失后该值留作上次提醒时刻，无需清理。
    """
    now = time.time()

    def mutate(data):
        last = data.get("permission_alerted_at")
        if isinstance(last, (int, float)) and now - last < AUTH_ALERT_EVERY_SECONDS:
            return False
        data["permission_alerted_at"] = now
        return True
    return _gap_update(root, mutate)


def do_tick_check(root, a):
    """一次调度唤醒消费一个退避轮；调用方应先取得链路锁。跳过不写 tick-result。

    也是 wrapper 的唯一准入判据：测试链路的委派核验、autopilot 的授权来源与预算耗尽处置都在此一处完成，
    结果经 JSON 的 execution_context / authorization_source 交给 agent_loop，不再各处重算而漂移。
    """
    from baseline_edit import LockedBaseline
    context_path = None
    extra = {}
    # ★ headless 权限 deny 缺口（每轮复查，不只安装期）：deny 整体禁用请求工具时，无头 tick 一调用
    #   就被拒、整轮零进展但 rc=0 —— tick-result 记成「健康」。此处提前拦截：写本地告警台账（停得响）、
    #   本轮 skip 并说明原因，避免「看似健康、实则每轮空转」到有人读日志才发现。
    _denied = _headless_permission_gap(root)
    if _denied:
        msg = (f"headless 权限缺口：permissions.deny 整体禁用了 {'/'.join(_denied)}——无头 tick 一调用即被拒、"
               f"整轮零进展（rc=0 不会被记账）。解除 memory/aidp-config.yaml 对应 deny 或在 .claude/settings.json 放行后自动恢复。")
        due = _permission_alert_due(root)
        if due:
            _append_alert(root, {"at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                                 "source": "agent_loop", "kind": "loop-headless-permission",
                                 "command": a.command, "message": msg})
            sys.stderr.write(f"[AIDP-ALERT] {msg}\n")
        _refresh_heartbeat(root, "dev" if a.command == "sprint-autopilot" else "test")
        return 5, {"action": "tick-check", "command": a.command, "skip": True,
                   "reason": "headless-permission-denied", "error": msg, "alerted": due}
    if a.command == "sprint-aiauto-test":
        try:
            context_path, _ = test_handoff_context(root, getattr(a, "execution_context", None))
            from execution_policy import reap_slots
            extra['slots_reaped'] = reap_slots(root, context_path, a.command,
                                               keep_tick=getattr(a, 'token', '') or '')['reaped']
            _clear_delegation_gap(root)
        except (OSError, ValueError, KeyError, TypeError) as exc:
            # 没有已部署待测版本时无需委派：放行让命令入口自己输出 NO_TARGET 并保持心跳，
            # 否则空转 tick 被吞，watchdog 会把正常空闲误判成链路失联。
            state = _test_target_state(root)
            if state != "target":
                # ★ B-07 确定性空闲门：无待测目标（none）或根已显式跳过测试（skipped）时，命令入口的唯一动作
                #   就是刷新心跳后输出 NO_TARGET / NOT_REQUESTED 退出（见 sprint-aiauto-test.md 路由前置）。
                #   这里等价地刷新心跳并跳过，不再为一次空转拉起完整 LLM 会话（稳态空闲时每天数百次纯耗额度）。
                _clear_delegation_gap(root)
                _refresh_heartbeat(root, "test")
                return 4, {"action": "tick-check", "command": a.command, "skip": True,
                           "reason": "no-test-target" if state == "none" else "test-not-requested",
                           "idle": True}
            else:
                return 4, {"action": "tick-check", "command": a.command, "skip": True,
                           "reason": "test-delegation-unverified", "error": str(exc),
                           **_note_delegation_gap(root, exc)}
    elif a.command == "sprint-autopilot":
        extra["slots_reaped"] = _reap_previous_tick_slots(root, a)
        extra["budget_frozen"] = _freeze_exhausted_budgets(root)
        extra["budget_warned"] = _warn_budget_near_exhaustion(root, a.command)
        token = getattr(a, "token", None) or __import__("uuid").uuid4().hex
        status, source, info = tick_authorization(root, a.command, token, getattr(a, "tick_args", "") or "")
        extra["authorization"] = status
        if status == "missing":
            _refresh_heartbeat(root, "dev")
            first = _auth_alert_due(root)
            msg = ("UNVERIFIED：无头 autopilot tick 没有可追溯的用户授权来源——" + info["detail"]
                   + "；已停止本轮（不由执行 LLM 自编来源）。用户明确要求持续运行后请 "
                   "`aidp_scheduler.py install --authorization-text \"<用户原话>\"` 重装，"
                   "或在 memory/aidp-config.yaml 记录用户选择的 execution_policy.authorization_source。")
            if first:
                _append_alert(root, {"at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                                     "source": "agent_loop", "kind": "loop-no-authorization",
                                     "command": a.command, "message": msg})
                sys.stderr.write(f"[AIDP-ALERT] {msg}\n")
            return 5, dict(extra, action="tick-check", command=a.command, skip=True,
                           reason="authorization-unverified", error=msg, alerted=first)
        extra["authorization_source"] = json.dumps(source, ensure_ascii=False) if source else None
    with LockedBaseline(os.path.join(root, TICK_TIMEOUT_STATE_REL), write=True) as locked:
        if not isinstance(locked.data, dict):
            raise ValueError("tick 状态必须是 JSON 对象")
        cur = locked.data.get(a.command) or {}
        remaining = max(0, int(cur.get("skip_remaining") or 0))
        if remaining:
            cur["skip_remaining"] = remaining - 1
        return (4 if remaining else 0), dict({"action": "tick-check", "command": a.command,
                                        "skip": bool(remaining), "skip_remaining": max(0, remaining - 1),
                                        "streak": int(cur.get("streak") or 0), "reason": "backoff" if remaining else "ok",
                                        "execution_context": context_path}, **extra)


def _auth_alert_due(root):
    """无授权告警按时间去重：每 AUTH_ALERT_EVERY_SECONDS 秒最多一条，恢复（有来源）后下次缺失立即再响。"""
    now = time.time()

    def mutate(data):
        last = data.get("authorization_alerted_at")
        if isinstance(last, (int, float)) and now - last < AUTH_ALERT_EVERY_SECONDS:
            return False
        data["authorization_alerted_at"] = now
        return True
    return _gap_update(root, mutate)


def do_tick_result(root, a, send_notify=True):
    # 开发/测试并发结束时锁内重读原子替换；网络通知不持状态锁。
    from baseline_edit import LockedBaseline
    notifications = []
    with LockedBaseline(os.path.join(root, TICK_TIMEOUT_STATE_REL), write=True) as locked:
        if not isinstance(locked.data, dict):
            raise ValueError("tick 状态必须是 JSON 对象")
        rc, res = _tick_result(root, a, locked.data, notifications)
    if send_notify and notifications:
        rec, title = notifications[0]
        res["notification_status"] = _notify_alert(root, rec, title)
    if res.get("freeze_candidate"):
        res["frozen"] = _freeze_timeout_stuck(root, res["freeze_candidate"], a)
    return rc, res


def _freeze_timeout_stuck(root, count, a):
    """连续硬超时无进展 -> 冻结进行中的版本（stuck-phase，仅人工解冻）；幂等。返回已冻结版本或 ''。"""
    from aidp_paths import baseline
    try:
        state = json.loads(_AidpPath(baseline(root)).read_text(encoding="utf-8"))
        ap = state.get("autopilot") or {}
        # 无目标版本时（仅跑准发布的稳态 tick）回落到准发布版：否则该稳态下 tick 每次超时也永不熔断
        version = (ap.get("target_version") or ap.get("pre_release_version") or "").strip()
        node = (state.get("versions") or {}).get(version) or {}
    except (OSError, ValueError, AttributeError):
        return ""
    if not version or node.get("needs_human"):
        return ""
    rc = _run_script(root, "autopilot_fail_handle.py", "--version", version, "--phase", "tick-timeout-no-progress",
                     "--reason", "stuck-phase", "--freeze-now",
                     "--why", f"autopilot tick 已连续 {count} 次触发硬超时（{a.tick_max}s）被终止、无任何 Phase 出口落账，"
                              "继续重跑只会耗额度；请人工查看 tick 日志，确认该版单 tick 是否需要更长 AIDP_TICK_MAX_SECONDS "
                              "或拆分 Sprint 后解冻")
    return version if rc in (0, 3) else ""


def _tick_result(root, a, state, notifications):
    """所有非零退出累计，原因+rc 在本次连续故障期内各通知一次；成功清除整个状态。"""
    cmd, rc = a.command, int(a.rc)
    cur = state.get(cmd) if isinstance(state.get(cmd), dict) else {}
    res = {"action": "tick-result", "command": cmd, "rc": rc, "timed_out": rc in TIMEOUT_RCS,
           "streak": 0, "skip_remaining": 0, "alerted": False, "notified": False}
    if rc == 0:
        state.pop(cmd, None)
        return 0, res
    streak = int(cur.get("streak") or 0) + 1
    kind = tick_failure_kind(root, a)
    key = f"{kind}:{rc}"
    failures = cur.get("failures") or {}
    failure = failures.setdefault(key, {"count": 0, "alerted": False})
    failure["count"] += 1
    n = max(1, TICK_TIMEOUT_ALERT_AFTER)
    skip = min(MAX_BACKOFF_ROUNDS, 2 ** min(5, streak - n)) if streak >= n else 0
    now_iso = datetime.now(timezone.utc).isoformat(timespec="seconds")
    state[cmd] = {"streak": streak, "last_at": now_iso, "last_rc": rc,
                  "first_at": cur.get("first_at") or now_iso, "kind": kind, "failure_key": key,
                  "failures": failures, "skip_remaining": skip}
    label = next((m["label"] for m in CHAINS.values() if m["command"] == cmd), cmd)
    reason = {"loop-tick-timeout": f"tick 超过 {a.tick_max}s 上限被终止",
              "loop-agent-quota": "Agent 额度或余额不足", "loop-agent-rate-limit": "Agent 请求被限流",
              "loop-agent-auth": "Agent 鉴权失败", "loop-agent-cli-missing": "Agent CLI 不存在",
              "loop-agent-failed": "Agent 执行失败"}[kind]
    msg = (f"{label}（{cmd}）{reason}（rc={rc}，连续第 {streak} 次，本原因/退出码第 {failure['count']} 次）"
           + (f"，日志 {a.log}" if a.log else "") + f"；后续跳过 {skip} 轮再试")
    due = streak >= n and not failure["alerted"]
    rec = {"at": now_iso, "source": "agent_loop", "kind": kind, "command": cmd, "rc": rc,
           "tick_max_seconds": a.tick_max, "streak": streak, "failure_key": key,
           "failure_count": failure["count"], "notification_due": due,
           "skip_remaining": skip, "log": a.log or None, "message": msg}
    ledger = _append_alert(root, rec)
    sys.stderr.write(f"[AIDP-ALERT] {msg}\n")
    if due:
        # 只有落下可见台账才能消费通知去重标记；通知失败由独立记录呈现。
        failure["alerted"] = bool(ledger)
        notifications.append((rec, f"{label} tick 连续 {streak} 次失败"))
    res.update(streak=streak, kind=kind, failure_key=key, skip_remaining=skip,
               alerted=bool(ledger), notified=due)
    if kind == "loop-tick-timeout" and cmd == "sprint-autopilot" and failure["count"] >= TICK_TIMEOUT_FREEZE_AFTER:
        res["freeze_candidate"] = failure["count"]
    return (3 if streak >= n else 0), res


def _write_json(path, data):
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False)
    except OSError:
        pass


def do_status(root, a):
    plat = a.platform or detect_platform()
    slug = project_slug(root)
    installed = {}
    if plat == "systemd":
        for p in render_systemd(root, "auto", {c: 600 for c in CHAINS}):
            if p.endswith(".timer"):
                installed[os.path.basename(p)] = os.path.isfile(p)
    elif plat == "launchd":
        for p in render_launchd(root, "auto", {c: 600 for c in CHAINS}):
            installed[os.path.basename(p)] = os.path.isfile(p)
    elif plat == "cron":
        tab = _read_crontab()
        for chain in (*CHAINS, "watchdog"):
            installed[f"cron:{chain}"] = any(f"{CRON_MARK} {slug} {chain}" in ln for ln in tab)
    return 0, {"action": "status", "platform": plat, "root": root, "slug": slug,
               "installed": installed, "config": scheduler_config(root),
               "installation": installed_schedule(root), "heartbeats": heartbeat_report(root),
               "budget": _budget_headroom(root), "budget_note": BUDGET_CAPACITY_NOTE,
               "notify": _notify_readiness(root)}


# ───────────────────────── 自检 ─────────────────────────

def _self_check():
    import tempfile
    ok = []
    d = tempfile.mkdtemp()
    home = tempfile.mkdtemp()
    old_home = os.environ.get("HOME")
    os.environ["HOME"] = home
    try:
        iv = {"dev": 600, "test": 300}
        sd = render_systemd(d, "codex", iv)
        ok.append(("systemd 渲染 3 service + 3 timer", len(sd) == 6))
        ok.append(("systemd ExecStart 走 agent_loop --once 且带 --unattended",
                   all("agent_loop.sh --once" in v and "--unattended" in v
                       for k, v in sd.items() if k.endswith(".service") and "-watchdog." not in k)))
        ok.append(("systemd 独立 watchdog 定时唤醒", any("watchdog --scheduled" in v for v in sd.values())))
        ok.append(("systemd 周期正确（按秒精确）", any("OnUnitInactiveSec=600s" in v for v in sd.values())
                   and any("OnUnitInactiveSec=300s" in v for v in sd.values())))
        cr = render_cron(d, "auto", iv)
        ok.append(("cron 三行带标记", len(cr) == 3 and all(CRON_MARK in ln for ln in cr)
                   and cr[0].startswith("*/10 ") and cr[1].startswith("*/5 ")
                   and "watchdog' '--scheduled'" in cr[2]))
        ld = render_launchd(d, "auto", iv)
        ok.append(("launchd 三条任务含 watchdog", len(ld) == 3 and any("<integer>300</integer>" in v
                   and "<string>--scheduled</string>" in v for v in ld.values())))
        ok.append(("schtasks 输出三条", len(render_schtasks(d, "auto", iv)) == 3))
        ok.append(("周期解析", parse_interval("10m") == 600 and parse_interval("30s") is None
                   and parse_interval("x") is None))
        os.makedirs(os.path.join(d, "memory"))
        old = "2000-01-01T00:00:00+00:00"
        with open(os.path.join(d, BASELINE_REL), "w", encoding="utf-8") as fh:
            json.dump({"aiauto_test_heartbeat_at": old}, fh)
        ns = argparse.Namespace(quiet=True, json=True, scheduled=True)
        rc, res = do_watchdog(d, ns, send_notify=False)
        ok.append(("watchdog：测试链路陈旧 → rc=3 + 告警台账", rc == 3 and res["stale"] == ["test"]
                   and os.path.isfile(os.path.join(d, ALERTS_REL))))
        ok.append(("watchdog：首次无心跳记录 → unknown 不告警", res["chains"]["dev"]["state"] == "unknown"))
        rc2, res2 = do_watchdog(d, ns, send_notify=False)
        ok.append(("watchdog：同一陈旧心跳不重复告警", rc2 == 3 and res2["alerted"] == []))
        with open(os.path.join(d, WATCHDOG_STATE_REL), encoding="utf-8") as fh:
            missing_since = _parse_ts(json.load(fh)["dev_missing_since"])
        overdue = missing_since.timestamp() + res["chains"]["dev"]["threshold_seconds"] + 1
        rc3, res3 = do_watchdog(d, ns, now=datetime.fromtimestamp(overdue, timezone.utc), send_notify=False)
        ok.append(("watchdog：无心跳超过宽限 → never-started 告警", rc3 == 3
                   and res3["chains"]["dev"]["state"] == "never-started"
                   and res3["alerted"] == ["dev"]))
    finally:
        if old_home is None:
            os.environ.pop("HOME", None)
        else:
            os.environ["HOME"] = old_home
        shutil.rmtree(d, ignore_errors=True)
        shutil.rmtree(home, ignore_errors=True)
    for name, r in ok:
        print(("  ✅ " if r else "  ❌ FAIL: ") + name)
    return 0 if all(r for _, r in ok) else 1


# ───────────────────────── CLI ─────────────────────────

def _print(res, as_json, quiet=False):
    if as_json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return
    if quiet:
        return
    act = res.get("action")
    if res.get("error"):
        sys.stderr.write(f"⛔ {res['error']}\n")
    if act in ("install", "uninstall"):
        print(f"[{act}] platform={res.get('platform')} root={res.get('root')}"
              + (" （dry-run，未写入）" if res.get("dry_run") else ""))
        for p, body in (res.get("files") or {}).items():
            print(f"--- {p}\n{body}")
        for ln in res.get("cron_lines") or []:
            print(ln)
        for p in res.get("removed") or []:
            print(f"  - {p}")
        for c in res.get("commands") or []:
            print("  $ " + (c if isinstance(c, str) else " ".join(c)))
        for n in res.get("notes") or []:
            print("  ℹ️ " + n)
        for w in res.get("warnings") or []:
            print("  ⚠️ " + w)
    elif act == "status":
        print(f"platform={res['platform']} slug={res['slug']}")
        for k, v in res["installed"].items():
            print(f"  {'✅' if v else '❌'} {k}")
        for chain, r in res["heartbeats"].items():
            print(f"  {CHAINS[chain]['label']}: {r['state']}（{r['heartbeat_key']}={r['heartbeat_at']}）")
    elif act == "watchdog":
        for chain, r in res["chains"].items():
            print(f"  {CHAINS[chain]['label']}: {r['state']}")


def main(argv=None):
    ap = argparse.ArgumentParser(description="AIDP 7×24 操作系统调度装配（开发链路 + 测试链路）")
    ap.add_argument("action", nargs="?", choices=("install", "uninstall", "status", "watchdog", "tick-result", "tick-check"))
    ap.add_argument("--agent", choices=("auto", "claude", "codex", "dsh"), default=None)
    ap.add_argument("--dev-interval", dest="dev_interval", default=None)
    ap.add_argument("--test-interval", dest="test_interval", default=None)
    ap.add_argument("--platform", choices=PLATFORMS, default=None)
    ap.add_argument("--root", default=".")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--quiet", action="store_true")
    ap.add_argument("--scheduled", action="store_true", help=argparse.SUPPRESS)
    ap.add_argument("--command", default=None, help="tick-result：链路命令名（如 sprint-autopilot）")
    ap.add_argument("--execution-context", help="测试 tick 明确继承的 autopilot 子任务；默认只读 aiauto.execution_context")
    ap.add_argument("--token", default=None, help="tick-check：本轮 tick 令牌（作为授权来源的 request_id）")
    ap.add_argument("--tick-args", dest="tick_args", default="", help="tick-check：被调度命令的原始参数串（写入来源 options）")
    ap.add_argument("--authorization-text", dest="authorization_text", default=None,
                    help="install：用户明确要求持续运行的原话，记录为无头 tick 的授权来源")
    ap.add_argument("--authorization-request-id", dest="authorization_request_id", default=None,
                    help="install：该用户请求的标识（缺省自动生成）")
    ap.add_argument("--auto-renew-budget", dest="auto_renew_budget", type=int, default=0,
                    help="install：用户同意的根预算自动续额次数上限（须同时给 --authorization-text；"
                         "每次续额放宽一个 COMMAND_BUDGETS 基本量，只放宽执行资源，不授予业务动作）")
    ap.add_argument("--rc", type=int, default=None, help="tick-result：本轮 tick 退出码")
    ap.add_argument("--tick-max", dest="tick_max", default="", help="tick-result：本轮硬超时秒数（仅用于告警文案）")
    ap.add_argument("--log", default="", help="tick-result：本轮日志路径（读取尾部作失败归因）")
    ap.add_argument("--log-offset", type=int, default=0, help="tick-result：本轮日志起始字节，排除旧轮次错误")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--self-check", action="store_true")
    a = ap.parse_args(argv)
    if a.self_check:
        return _self_check()
    if not a.action:
        ap.print_help(sys.stderr)
        return 2
    root = project_root(a.root)
    try:
        if a.action == "install":
            rc, res = do_install(root, a)
        elif a.action == "uninstall":
            rc, res = do_uninstall(root, a)
        elif a.action == "status":
            rc, res = do_status(root, a)
        elif a.action in ("tick-result", "tick-check"):
            if not a.command or (a.action == "tick-result" and a.rc is None):
                sys.stderr.write("tick-result 需要 --command 与 --rc；tick-check 需要 --command\n")
                return 2
            rc, res = do_tick_result(root, a) if a.action == "tick-result" else do_tick_check(root, a)
        else:
            rc, res = do_watchdog(root, a)
    except ValueError as e:
        sys.stderr.write(f"[aidp_scheduler] {e}\n")
        return 2
    except OSError as e:
        sys.stderr.write(f"[aidp_scheduler] 操作失败（{type(e).__name__}）\n")
        return 2
    _print(res, a.json, quiet=a.quiet)
    return rc


if __name__ == "__main__":
    sys.exit(main())
