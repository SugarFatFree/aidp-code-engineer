#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""aidp_scheduler.py + agent_loop.sh 单测（离线；不真装定时任务、不调用真实 Agent CLI）。

覆盖：
  · install --dry-run：systemd / cron / launchd / schtasks 渲染三条任务（链路周期、独立 watchdog、PATH、AIDP_AGENT）
  · install 在临时 HOME 下 dry-run 不落任何文件
  · 周期非法 → rc=2
  · watchdog：陈旧链路与超时从未启动链路写 alerts.jsonl + rc=3；去重、恢复清状态、启动宽限
  · agent_loop.sh --once：自动补 --unattended --no-loop、导出 AIDP_TICK_COMMAND / ARGUMENTS、写日志；
    执行失败透传 rc、锁竞争正常跳过；dsh 无执行模板 → rc=2；scheduler.exec.<agent> 生效
  · agent_loop 硬超时：超时写 alerts.jsonl + 连续计数（tick-result）；跳过不截断锁文件、取锁后写起点；
    后台常驻进程不继承锁 fd；无 flock / timeout 时退回 python3（macOS 形态）
  · watchdog 持锁时长优先读锁内容 started_at；install 预检（dsh 未配 exec → rc=2，claude 权限缺口 WARN）
  · autopilot_tick_flags：LOOP_EVIDENCE 按 tick 间隔自适应；tick 级互斥（并发 → rc=4 + 告警，agent_loop 内不自锁）
  · baseline_edit epoch：跨平台 ISO8601 → epoch

直接跑：`python3 .aidp/scripts/tests/test_aidp_scheduler.py`
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.dirname(HERE)
sys.path.insert(0, SCRIPTS)
SCHED = os.path.join(SCRIPTS, "aidp_scheduler.py")
LOOP = os.path.join(SCRIPTS, "agent_loop.sh")

import aidp_scheduler as S  # noqa: E402

_passed = _failed = 0


def check(name, cond):
    global _passed, _failed
    if cond:
        _passed += 1
        print(f"  ✅ {name}")
    else:
        _failed += 1
        print(f"  ❌ FAIL: {name}")


def _mkproj(config="", authorized=True, choose_branch_policy=True):
    """authorized=True 时按 install --authorization-text 的真实落点记录用户持续指令（无头 autopilot tick 的前提）。"""
    d = tempfile.mkdtemp(prefix="aidp-sched-")
    subprocess.run(["git", "init", "-q", d], check=True)
    os.makedirs(os.path.join(d, ".aidp"))
    shutil.copytree(SCRIPTS, os.path.join(d, ".aidp", "scripts"),
                    ignore=shutil.ignore_patterns("tests", "__pycache__"))
    os.makedirs(os.path.join(d, "memory"))
    # 所有真实子进程用离线通知替身，不能继承维护者通知配置访问外网。
    notify_path = os.path.join(d, ".aidp", "scripts", "notify.py")
    with open(notify_path, encoding="utf-8") as fh:
        notify_source = fh.read()
    with open(notify_path, "w", encoding="utf-8") as fh:
        fh.write(notify_source.replace("sys.exit(main())", "sys.exit(3)"))
    if choose_branch_policy and "branch_policy" not in config:
        # 安装预检要求 Git 项目已选择分支偏好（无人值守无法询问）；绝大多数用例与该前置无关
        config = config.rstrip("\n") + ("\n" if config else "") + "development:\n  branch_policy: current\n"
    if config:
        with open(os.path.join(d, "memory", "aidp-config.yaml"), "w", encoding="utf-8") as fh:
            fh.write(config)
    if authorized:
        S.record_authorization(d, "请 7x24 持续运行 /sprint-autopilot，直到所有版本完成")
    return d


def _sched(args, root, home):
    env = dict(os.environ, HOME=home)
    return subprocess.run([sys.executable, SCHED] + args + ["--root", root],
                          capture_output=True, text=True, env=env)


def test_render():
    print("【install --dry-run 渲染】")
    root = _mkproj()
    home = tempfile.mkdtemp()
    try:
        r = _sched(["install", "--platform", "systemd", "--dry-run", "--json", "--agent", "codex"], root, home)
        res = json.loads(r.stdout)
        svc = {k: v for k, v in res["files"].items() if k.endswith(".service")}
        tmr = {k: v for k, v in res["files"].items() if k.endswith(".timer")}
        check("systemd：rc=0 且 3 service + 3 timer", r.returncode == 0 and len(svc) == 3 and len(tmr) == 3)
        check("systemd：ExecStart = agent_loop.sh --once <命令> --unattended",
              any("--once sprint-autopilot --unattended" in v for v in svc.values())
              and any("--once sprint-aiauto-test --unattended" in v for v in svc.values()))
        check("systemd：独立 watchdog 定时器在双链路未启动时也会唤醒",
              any("aidp_scheduler.py watchdog --scheduled" in v for v in svc.values())
              and any("OnUnitActiveSec=5min" in v and "OnBootSec=2min" in v for v in tmr.values()))
        check("systemd：链路服务注入 AIDP_AGENT 与 PATH",
              all('Environment="AIDP_AGENT=codex"' in v and 'Environment="PATH=' in v
                  for k, v in svc.items() if "-watchdog." not in k))
        check("systemd：默认周期 10min / 5min",
              any("OnUnitInactiveSec=600s" in v for v in tmr.values())
              and any("OnUnitInactiveSec=300s" in v for v in tmr.values()))
        check("systemd：文件落在 HOME/.config/systemd/user", all(k.startswith(home) for k in res["files"]))
        check("dry-run 不落文件", not os.path.exists(os.path.join(home, ".config")))

        r = _sched(["install", "--platform", "cron", "--dry-run", "--json",
                    "--dev-interval", "15m", "--test-interval", "2h"], root, home)
        lines = json.loads(r.stdout)["cron_lines"]
        check("cron：两条链路和独立 watchdog 均带标记", len(lines) == 3 and lines[0].startswith("*/15 ")
              and lines[1].startswith("0 */2 ") and all(S.CRON_MARK in ln for ln in lines)
              and "aidp_scheduler.py' 'watchdog' '--scheduled'" in lines[2])
        from unittest.mock import patch
        with patch.object(S, "_read_crontab", return_value=lines):
            _, status = S.do_status(root, type("A", (), {"platform": "cron"})())
        check("cron status 显示独立 watchdog 是否安装", status["installed"].get("cron:watchdog") is True)

        r = _sched(["install", "--platform", "launchd", "--dry-run", "--json"], root, home)
        files = json.loads(r.stdout)["files"]
        check("launchd：三份 plist，含独立 watchdog",
              len(files) == 3 and any("<integer>600</integer>" in v for v in files.values())
              and any("<integer>300</integer>" in v and "<string>--scheduled</string>" in v
                      for v in files.values()))

        r = _sched(["install", "--platform", "schtasks", "--dry-run", "--json"], root, home)
        cmds = json.loads(r.stdout)["commands"]
        check("schtasks：输出三条命令，含独立 watchdog", len(cmds) == 3
              and all(c.startswith("schtasks /Create") for c in cmds)
              and "aidp_scheduler.py watchdog --scheduled" in cmds[2])

        r = _sched(["install", "--platform", "cron", "--dry-run", "--dev-interval", "30s"], root, home)
        check("周期 < 1 分钟 → rc=2", r.returncode == 2)

        cfg_root = _mkproj("scheduler:\n  dev_interval: 20m\n  test_interval: 15m\n")
        r = _sched(["install", "--platform", "cron", "--dry-run", "--json"], cfg_root, home)
        lines = json.loads(r.stdout)["cron_lines"]
        check("scheduler 段周期生效（20m/15m 可精确表达）", lines[0].startswith("*/20 ") and lines[1].startswith("*/15 "))
        shutil.rmtree(cfg_root, ignore_errors=True)
        bad_root = _mkproj("scheduler:\n  dev_interval: 20m\n  test_interval: 7m\n")
        r = _sched(["install", "--platform", "cron", "--dry-run", "--json"], bad_root, home)
        check("scheduler 段 7m：cron 无法精确表达 → rc=2 且不截断成别的频率", r.returncode == 2
              and "无法精确表达" in json.loads(r.stdout).get("error", ""))
        shutil.rmtree(bad_root, ignore_errors=True)

        r = _sched(["uninstall", "--platform", "systemd", "--dry-run", "--json"], root, home)
        res = json.loads(r.stdout)
        check("uninstall --dry-run：列出三条任务的文件与停用命令",
              r.returncode == 0 and len(res["removed"]) == 6
              and sum("disable" in c for c in res["commands"]) == 3)
    finally:
        shutil.rmtree(root, ignore_errors=True)
        shutil.rmtree(home, ignore_errors=True)


def test_interval_precision_and_cron_limits():
    print("【周期精确性：不能精确恒定表达的周期安装前 rc2，零副作用；不截断、不改频率】")
    from pathlib import Path
    from types import SimpleNamespace
    from unittest.mock import patch
    check("parse_interval 通用格式保留：90s / 90m / 45m 解析为秒，30s 非法",
          S.parse_interval("90s") == 90 and S.parse_interval("90m") == 5400
          and S.parse_interval("45m") == 2700 and S.parse_interval("30s") is None)
    cron_bad = [90, 5400, 2700, 420, 18000, 90000, 172800]   # 90s 90m 45m 7m 5h 25h 48h
    cron_ok = [300, 600, 1200, 3600, 7200, 10800, 86400]     # 5m 10m 20m 1h 2h 3h 24h
    check("cron：90s/90m/45m/7m/5h/25h/48h 拒绝，5m/10m/20m/1h/2h/3h/24h 放行",
          all(S.exact_period_error("cron", v) for v in cron_bad) and all(S.exact_period_error("cron", v) is None for v in cron_ok))
    check("schtasks：非整分钟（90s）与超 1439 分钟拒绝，90m 原生 MINUTE 精确放行",
          S.exact_period_error("schtasks", 90) and S.exact_period_error("schtasks", 1440 * 60)
          and S.exact_period_error("schtasks", 5400) is None)
    check("systemd / launchd 按秒原生精确：90s、90m 均放行",
          S.exact_period_error("systemd", 90) is None and S.exact_period_error("launchd", 5400) is None)
    check("cron 渲染：5m→*/5，1h→0 */1，2h→0 */2（整除表达，恒定）",
          S._cron_schedule(300) == "*/5 * * * *" and S._cron_schedule(3600) == "0 */1 * * *"
          and S._cron_schedule(7200) == "0 */2 * * *")
    iv = {"dev": 90, "test": 5400}
    with patch.dict(os.environ, {"HOME": tempfile.mkdtemp()}):
        root = _mkproj()
        timers = [v for k, v in S.render_systemd(root, "codex", iv).items()
                  if k.endswith(".timer") and "-watchdog." not in k]
        check("systemd 渲染 OnUnitInactiveSec=90s / 5400s（秒精确）",
              any("OnUnitInactiveSec=90s\n" in v for v in timers) and any("OnUnitInactiveSec=5400s\n" in v for v in timers))

    # 副作用前拒绝：cron / schtasks 的不可表达周期 → rc2，且无任何文件、crontab、计划任务、安装态
    for platform, bad in (("cron", {"dev_interval": "90s", "test_interval": "1h"}),
                          ("cron", {"dev_interval": "10m", "test_interval": "90m"}),
                          ("cron", {"dev_interval": "45m", "test_interval": "1h"}),
                          ("cron", {"dev_interval": "25h", "test_interval": "1h"}),
                          ("schtasks", {"dev_interval": "90s", "test_interval": "1h"})):
        root, home = _mkproj(), tempfile.mkdtemp()
        state = Path(root, "memory", ".aidp", "scheduler-installation.json")
        ns = SimpleNamespace(platform=platform, agent="codex", dry_run=False, scheduled=True, **bad)
        def tree(*roots):
            return sorted((str(p), p.read_bytes() if p.is_file() else None)
                          for r in roots for p in Path(r).rglob("*"))
        before = tree(root, home)
        with patch.dict(os.environ, {"HOME": home}), patch.object(S, "install_preflight", return_value=([], [])), \
                patch.object(S, "_run", return_value=(0, "")) as run, patch.object(S, "_read_crontab", return_value=[]), \
                patch.object(S, "_write_crontab", return_value=(0, "")) as write_tab:
            rc, res = S.do_install(root, ns)
            check(f"{platform} {bad} rc2 且说明无法精确表达", rc == 2 and "无法精确表达" in res.get("error", ""))
            check(f"{platform} {bad} 零副作用：无 crontab/计划任务调用、文件树不变",
                  not write_tab.called and not run.called and tree(root, home) == before and not state.exists())
    # 负例在旧实现上必须失败：旧版会截断 90s→1m、90m→每小时并返回 rc=0
    root, home = _mkproj(), tempfile.mkdtemp()
    ns = SimpleNamespace(platform="cron", agent="codex", dev_interval="90s", test_interval="1h", dry_run=True, scheduled=True)
    with patch.dict(os.environ, {"HOME": home}), patch.object(S, "install_preflight", return_value=([], [])):
        rc, res = S.do_install(root, ns)
        check("负例：cron 90s 不得被截断成 1m 放行（rc 必须为 2）", rc == 2)

    # 精确周期：装配成功，快照与心跳阈值即请求周期（无截断偏差）
    root, home = _mkproj(), tempfile.mkdtemp()
    state = Path(root, "memory", ".aidp", "scheduler-installation.json")
    ns = SimpleNamespace(platform="cron", agent="codex", dev_interval="5m", test_interval="1h", dry_run=False, scheduled=True)
    with patch.dict(os.environ, {"HOME": home}), patch.object(S, "install_preflight", return_value=([], [])), \
            patch.object(S, "_run", return_value=(0, "")), patch.object(S, "_read_crontab", return_value=[]), \
            patch.object(S, "_write_crontab", return_value=(0, "")) as write_tab:
        rc, res = S.do_install(root, ns)
        check("cron 5m/1h 精确装配成功并写 crontab", rc == 0 and write_tab.called)
        check("快照记录精确周期 {dev:300, test:3600}", json.loads(state.read_text()).get("intervals")
              == {"dev": 300, "test": 3600})
        rep = S.heartbeat_report(root)
        check("心跳阈值按精确周期（3×周期+宽限）",
              rep["dev"]["threshold_seconds"] == 3 * 300 + S.GRACE_SECONDS
              and rep["test"]["threshold_seconds"] == 3 * 3600 + S.GRACE_SECONDS)
    # systemd 90s 精确装配 + schtasks 90m 原生分钟参数
    root, home = _mkproj(), tempfile.mkdtemp()
    with patch.dict(os.environ, {"HOME": home}), patch.object(S, "install_preflight", return_value=([], [])):
        rc, res = S.do_install(root, SimpleNamespace(platform="systemd", agent="codex", dev_interval="90s",
                                                     test_interval="90m", dry_run=True, scheduled=True))
        check("systemd 90s/90m 精确预览 rc0", rc == 0)
        rc, res = S.do_install(root, SimpleNamespace(platform="schtasks", agent="codex", dev_interval="5m",
                                                     test_interval="90m", dry_run=True, scheduled=True))
        check("schtasks 90m 原生 /MO 90（不截断）", rc == 0 and any("/MO 90 " in c for c in res["commands"]))


def test_installed_intervals():
    print("【安装周期跨进程巡检、重装与卸载】")
    from pathlib import Path
    from types import SimpleNamespace
    from unittest.mock import patch
    for platform in ("systemd", "cron", "launchd"):
        root, home = _mkproj(), tempfile.mkdtemp()
        state = Path(root, "memory", ".aidp", "scheduler-installation.json")
        ns = SimpleNamespace(platform=platform, agent="codex", dev_interval="1h",
                             test_interval="1h", dry_run=False, scheduled=True)
        start = datetime.now(timezone.utc) - timedelta(minutes=40)
        Path(root, S.BASELINE_REL).write_text(json.dumps(
            {m["heartbeat"]: start.isoformat() for m in S.CHAINS.values()}))
        try:
            with patch.dict(os.environ, {"HOME": home}), \
                    patch.object(S, "install_preflight", return_value=([], [])), \
                    patch.object(S, "_run", return_value=(0, "")) as run, \
                    patch.object(S, "_read_crontab", return_value=[]), \
                    patch.object(S, "_write_crontab", return_value=(0, "")) as write_tab:
                ns.dry_run = True
                S.do_install(root, ns)
                check(f"{platform} dry-run 不写安装态或执行装配", not state.exists()
                      and not run.called and not write_tab.called)
                ns.dry_run = False
                rc, install = S.do_install(root, ns)
                check(f"{platform} 成功安装保存实际 1h 周期", rc == 0 and state.exists()
                      and json.loads(state.read_text()).get("intervals") == {"dev": 3600, "test": 3600})
                rep = S.heartbeat_report(root, now=start + timedelta(minutes=40))
                check(f"{platform} 40min 未到下次唤醒不误报", all(
                    r["state"] == "fresh" and r["threshold_seconds"] == 11100 for r in rep.values()))
                # 新进程只拿 root，不继承安装命令行或内存里的 intervals。
                result = _sched(["watchdog", "--scheduled", "--json"], root, home)
                check(f"{platform} 独立 watchdog 消费安装周期", result.returncode == 0 and all(
                    r["threshold_seconds"] == 11100 for r in json.loads(result.stdout)["chains"].values()))
                Path(root, "memory", "aidp-config.yaml").write_text(
                    "scheduler:\n  dev_interval: 2m\n  test_interval: 3m\n")
                _, status = S.do_status(root, ns)
                check(f"{platform} 配置热改不伪装 timer 已重装", status["config"]["dev_interval"] == "2m"
                      and all(r["threshold_seconds"] == 11100 for r in status["heartbeats"].values())
                      and status.get("installation", {}).get("intervals") == {"dev": 3600, "test": 3600})
                # 显式传周期的手工调用继续优先，未安装模式仍走配置。
                manual = S.heartbeat_report(root, intervals={"dev": 120, "test": 180})
                check(f"{platform} 显式手工周期优先", manual["dev"]["threshold_seconds"] == 660
                      and manual["test"]["threshold_seconds"] == 840)
                before = state.read_bytes() if state.exists() else b""
                ns.dev_interval = ns.test_interval = "2h"
                ns.dry_run = True
                S.do_install(root, ns)
                S.do_uninstall(root, ns)
                check(f"{platform} 重装/卸载 dry-run 保留安装态", state.exists() and state.read_bytes() == before)
                ns.dry_run = False
                run.return_value = write_tab.return_value = (1, "offline failure")
                rc, _ = S.do_install(root, ns)
                check(f"{platform} 失败重装不写入新周期", rc == 2 and state.exists()
                      and state.read_bytes() == before)
                rc, _ = S.do_uninstall(root, ns)
                check(f"{platform} 失败卸载保留安装周期", rc == 2 and state.exists()
                      and state.read_bytes() == before)
                run.return_value = write_tab.return_value = (0, "")
                S.do_install(root, ns)
                check(f"{platform} 成功重装更新周期", all(r["threshold_seconds"] == 21900
                      for r in S.heartbeat_report(root).values()))
                ns.dev_interval = ns.test_interval = None
                S.do_install(root, ns)
                check(f"{platform} 无覆盖重装采用当前配置", S.heartbeat_report(root)["dev"]["threshold_seconds"] == 660)
                rc, _ = S.do_uninstall(root, ns)
                check(f"{platform} 卸载清除有效安装周期", rc == 0
                      and (not state.exists() or not json.loads(state.read_text()))
                      and S.heartbeat_report(root)["test"]["threshold_seconds"] == 840)
                run.return_value = write_tab.return_value = (1, "offline failure")
                ns.dev_interval = ns.test_interval = "1h"
                rc, _ = S.do_install(root, ns)
                check(f"{platform} 首次安装失败无成功安装态", rc == 2
                      and (not state.exists() or not json.loads(state.read_text())))
        finally:
            shutil.rmtree(root, ignore_errors=True)
            shutil.rmtree(home, ignore_errors=True)


def test_installation_state_edges():
    print("【安装态失败边界、锁与超期去重】")
    from pathlib import Path
    from types import SimpleNamespace
    from unittest.mock import patch
    from baseline_edit import lock_path
    root, home = _mkproj(), tempfile.mkdtemp()
    state = Path(root, "memory", ".aidp", "scheduler-installation.json")
    ns = SimpleNamespace(platform="systemd", agent="codex", dev_interval="1h",
                         test_interval="1h", dry_run=False, scheduled=True)
    try:
        with patch.dict(os.environ, {"HOME": home}), \
                patch.object(S, "install_preflight", return_value=([], [])), \
                patch.object(S, "_run", return_value=(0, "")) as run:
            run.side_effect = [(0, ""), (0, ""), (1, "late failure")]
            rc, _ = S.do_install(root, ns)
            check("部分任务启动后失败也不保存成功安装态", rc == 2 and not state.exists())
            run.side_effect = None
            def installed_under_lock(argv):
                check("外部装配时已持安装态锁且未提前公布成功", not _lock_free(lock_path(str(state)))
                      and not state.exists())
                return 0, ""
            run.side_effect = installed_under_lock
            S.do_install(root, ns)
            run.side_effect = None
            before = state.read_bytes()
            ns.dev_interval = ns.test_interval = "2h"
            with patch.object(S.os, "replace", side_effect=OSError("offline disk failure")):
                try:
                    S.do_install(root, ns)
                except OSError:
                    failed = True
                else:
                    failed = False
            check("安装态原子写失败不返回成功且旧记录完整", failed and state.read_bytes() == before
                  and _lock_free(lock_path(str(state))))
            ns.platform = "schtasks"
            S.do_install(root, ns)
            S.do_uninstall(root, ns)
            check("schtasks 仅输出命令不伪造或清除成功安装态", state.read_bytes() == before)
            ns.platform = "cron"
            with patch.object(S, "_read_crontab", return_value=[]), \
                    patch.object(S, "_write_crontab", return_value=(0, "")):
                S.do_uninstall(root, ns)
            check("卸载其他平台不清除已装平台周期", state.read_bytes() == before)

            start = datetime(2026, 1, 1, tzinfo=timezone.utc)
            Path(root, S.BASELINE_REL).write_text(json.dumps(
                {m["heartbeat"]: start.isoformat() for m in S.CHAINS.values()}))
            at_boundary = start + timedelta(seconds=11100)
            rc, res = S.do_watchdog(root, ns, now=at_boundary, send_notify=False)
            check("1h 安装周期仍保留 stale_cycles 与 300s 宽限", rc == 0 and res["stale"] == [])
            rc, res = S.do_watchdog(root, ns, now=at_boundary + timedelta(seconds=1), send_notify=False)
            check("超过真实阈值仍告警两条链路", rc == 3 and res["alerted"] == ["dev", "test"])
            rc, res = S.do_watchdog(root, ns, now=at_boundary + timedelta(seconds=2), send_notify=False)
            check("安装周期下仍保持同一心跳通知去重", rc == 3 and res["alerted"] == [] and len(_alerts(root)) == 2)
            Path(root, S.BASELINE_REL).unlink()
            Path(root, S.WATCHDOG_STATE_REL).unlink()
            S.do_watchdog(root, ns, now=start, send_notify=False)
            rc, res = S.do_watchdog(root, ns, now=start + timedelta(minutes=40), send_notify=False)
            check("1h 安装后从未启动也按安装周期给宽限", rc == 0
                  and all(r["state"] == "unknown" for r in res["chains"].values()))
            rc, res = S.do_watchdog(root, ns, now=at_boundary + timedelta(seconds=1), send_notify=False)
            check("从未启动超安装周期宽限仍报故障", rc == 3
                  and all(r["state"] == "never-started" for r in res["chains"].values()))
    finally:
        shutil.rmtree(root, ignore_errors=True)
        shutil.rmtree(home, ignore_errors=True)


def test_watchdog():
    print("【watchdog 心跳巡检】")
    root = _mkproj()
    try:
        now = datetime.now(timezone.utc)
        bl = {"autopilot_loop_heartbeat_at": (now - timedelta(minutes=5)).isoformat(),
              "aiauto_test_heartbeat_at": (now - timedelta(hours=3)).isoformat()}
        bp = os.path.join(root, S.BASELINE_REL)
        with open(bp, "w", encoding="utf-8") as fh:
            json.dump(bl, fh)
        ns = type("A", (), {"quiet": True, "json": True})()
        rc, res = S.do_watchdog(root, ns, send_notify=False)
        alerts = os.path.join(root, S.ALERTS_REL)
        check("测试链路 3h 无心跳 → rc=3 + stale=[test]", rc == 3 and res["stale"] == ["test"])
        check("开发链路 5 分钟前心跳 → fresh", res["chains"]["dev"]["state"] == "fresh")
        recs = [json.loads(x) for x in open(alerts, encoding="utf-8").read().splitlines()]
        check("告警台账追加一条 loop-heartbeat-stale", len(recs) == 1
              and recs[0]["kind"] == "loop-heartbeat-stale" and recs[0]["chain"] == "test")
        rc, res = S.do_watchdog(root, ns, send_notify=False)
        check("同一陈旧心跳不重复告警", rc == 3 and res["alerted"] == []
              and len(open(alerts, encoding="utf-8").read().splitlines()) == 1)
        bl["aiauto_test_heartbeat_at"] = now.isoformat()
        with open(bp, "w", encoding="utf-8") as fh:
            json.dump(bl, fh)
        rc, res = S.do_watchdog(root, ns, send_notify=False)
        check("心跳恢复 → rc=0", rc == 0 and res["stale"] == [])
        bl["aiauto_test_heartbeat_at"] = (now - timedelta(hours=5)).isoformat()
        with open(bp, "w", encoding="utf-8") as fh:
            json.dump(bl, fh)
        rc, res = S.do_watchdog(root, ns, send_notify=False)
        check("恢复后再次陈旧 → 重新告警", rc == 3 and res["alerted"] == ["test"])
        import fcntl
        lockd = os.path.join(root, "memory", ".aidp", "locks")
        os.makedirs(lockd, exist_ok=True)
        with open(os.path.join(lockd, "loop-sprint-aiauto-test.lock"), "w") as lk:
            fcntl.flock(lk.fileno(), fcntl.LOCK_EX)
            rc, res = S.do_watchdog(root, ns, send_notify=False)
            check("陈旧但本轮仍持锁执行（长 tick）→ running、不判失联",
                  rc == 0 and res["chains"]["test"]["state"] == "running")
        # ★★ 持锁超期 = 挂死，必须响。⛔ 「持锁即 running」不能无上限：Agent 进程挂死时
        #    锁被永久持有 → 后续每轮调度被 `flock -n` 跳过 → watchdog 永远判 running
        #    → 永不 stale、永不告警、台账一行不写 = 整条链路静默停摆（G-AUTOPILOT-6 非法形态）。
        lock_path = os.path.join(lockd, "loop-sprint-aiauto-test.lock")
        with open(lock_path, "w") as lk:
            fcntl.flock(lk.fileno(), fcntl.LOCK_EX)
            os.utime(lock_path, (0, 0))          # mtime 拉到远古 = 持锁已远超上限
            before = len(open(alerts, encoding="utf-8").read().splitlines()) \
                if os.path.isfile(alerts) else 0
            rc, res = S.do_watchdog(root, ns, send_notify=False)
            chain = res["chains"]["test"]
            after = open(alerts, encoding="utf-8").read().splitlines()
            check("★★持锁超期（挂死）→ state=hung、rc=3、进 stale 名单",
                  chain["state"] == "hung" and rc == 3 and res["stale"] == ["test"])
            check("★★挂死必落告警台账 kind=loop-tick-hung（没有通知渠道也要停得响）",
                  len(after) == before + 1
                  and json.loads(after[-1])["kind"] == "loop-tick-hung")
        os.remove(bp)
        rc, res = S.do_watchdog(root, ns, send_notify=False)
        check("baseline 缺失 → 两链路 unknown、rc=0",
              rc == 0 and all(c["state"] == "unknown" for c in res["chains"].values()))
    finally:
        shutil.rmtree(root, ignore_errors=True)


def test_watchdog_never_started():
    print("【watchdog 从未启动的链路】")
    root = _mkproj()
    ns = type("A", (), {"quiet": True, "json": True, "scheduled": True})()
    try:
        start = datetime(2026, 1, 1, tzinfo=timezone.utc)
        rc, res = S.do_watchdog(root, ns, now=start, send_notify=False)
        check("首次无心跳观察 → unknown、无告警", rc == 0 and res["alerted"] == []
              and all(r["state"] == "unknown" for r in res["chains"].values()))
        threshold = res["chains"]["test"]["threshold_seconds"]
        rc, res = S.do_watchdog(root, ns, now=start + timedelta(seconds=threshold), send_notify=False)
        check("未超过宽限阈值 → unknown、无告警", rc == 0 and res["alerted"] == [])
        rc, res = S.do_watchdog(root, ns, now=start + timedelta(seconds=threshold + 1), send_notify=False)
        check("测试链路宽限超时且从未有心跳 → rc=3、告警", rc == 3
              and res["stale"] == ["test"] and res["alerted"] == ["test"]
              and res["chains"]["test"]["state"] == "never-started")
        alerts = os.path.join(root, S.ALERTS_REL)
        recs = [json.loads(x) for x in open(alerts, encoding="utf-8").read().splitlines()] if os.path.isfile(alerts) else []
        check("从未启动告警记录并区分于陈旧心跳", len(recs) == 1
              and recs[0]["chain"] == "test" and recs[0]["kind"] == "loop-heartbeat-never-started")
        rc, res = S.do_watchdog(root, ns, now=start + timedelta(seconds=threshold + 2), send_notify=False)
        check("同一从未启动链路只告警一次", rc == 3 and res["alerted"] == []
              and len(open(alerts, encoding="utf-8").read().splitlines()) == 1)
        import fcntl
        lockd = os.path.join(root, "memory", ".aidp", "locks")
        os.makedirs(lockd, exist_ok=True)
        with open(os.path.join(lockd, "loop-sprint-aiauto-test.lock"), "w") as lk:
            fcntl.flock(lk.fileno(), fcntl.LOCK_EX)
            rc, res = S.do_watchdog(root, ns, now=start + timedelta(seconds=threshold + 3), send_notify=False)
            check("从未有心跳但正在运行 → running、不判失联", rc == 0
                  and res["chains"]["test"]["state"] == "running"
                  and res["stale"] == [])
        bp = os.path.join(root, S.BASELINE_REL)
        with open(bp, "w", encoding="utf-8") as fh:
            json.dump({"aiauto_test_heartbeat_at": (start + timedelta(seconds=threshold + 4)).isoformat()}, fh)
        rc, res = S.do_watchdog(root, ns, now=start + timedelta(seconds=threshold + 4), send_notify=False)
        check("首次心跳恢复后清除从未启动告警状态", rc == 0
              and res["chains"]["test"]["state"] == "fresh")
    finally:
        shutil.rmtree(root, ignore_errors=True)


def test_watchdog_manual_without_install():
    print("【手动模式无安装不误报】")
    root = _mkproj()
    ns = type("A", (), {"quiet": True, "json": True, "scheduled": False})()
    try:
        start = datetime(2026, 1, 1, tzinfo=timezone.utc)
        S.do_watchdog(root, ns, now=start, send_notify=False)
        rc, res = S.do_watchdog(root, ns, now=start + timedelta(days=1), send_notify=False)
        check("手动模式无心跳逾期不触发 never-started 告警", rc == 0
              and res["stale"] == [] and res["alerted"] == []
              and all(r["state"] == "unknown" for r in res["chains"].values())
              and not os.path.isfile(os.path.join(root, S.ALERTS_REL)))
    finally:
        shutil.rmtree(root, ignore_errors=True)


def _deploy_pending_test_target(root, version="V1.0.0"):
    """已部署且未内部发布的版本，但 baseline 里没有 aiauto.execution_context：
    这是“应有委派却缺失”的场景，调度必须拒绝启动，不能凭命令名获得授权。"""
    path = os.path.join(root, "memory", ".sprint-autopilot-baseline.json")
    with open(path, "w", encoding="utf-8") as fh:
        json.dump({"versions": {version: {"phase_beta_done_at": "2026-01-01T00:00:00Z",
                                           "current_build": version + "_build1001",
                                           "builds": [{"build": version + "_build1001"}]}}}, fh)


def _loop(root, args, env_extra):
    env = dict(os.environ, **env_extra)
    env.pop("AIDP_TICK_COMMAND", None)
    return subprocess.run(["bash", os.path.join(root, ".aidp", "scripts", "agent_loop.sh")] + args,
                          capture_output=True, text=True, cwd=root, env=env, timeout=120)


def _path_without_python3(base):
    """符号链接农场：复制 /usr/bin、/bin 的全部命令但剔除 python*，再补一个只叫 python 的转发壳。"""
    farm = os.path.join(base, "farm")
    os.makedirs(farm)
    for d in ("/usr/bin", "/bin"):
        if not os.path.isdir(d):
            continue
        for name in os.listdir(d):
            link = os.path.join(farm, name)
            if name.startswith("python") or os.path.lexists(link):
                continue
            os.symlink(os.path.join(d, name), link)
    py = os.path.join(farm, "python")
    with open(py, "w", encoding="utf-8") as fh:
        fh.write('#!/bin/sh\nexec "%s" "$@"\n' % sys.executable)
    os.chmod(py, 0o755)
    return farm


def test_agent_loop_python_only_device():
    print("【agent_loop.sh：设备只有 python、没有 python3】")
    home = tempfile.mkdtemp()
    base = tempfile.mkdtemp()
    root = _mkproj()
    try:
        farm = _path_without_python3(base)
        probe = subprocess.run(["sh", "-c", "command -v python3"], env={"PATH": farm}, capture_output=True, text=True)
        check("前置：农场 PATH 确无 python3", probe.returncode != 0)
        out = os.path.join(root, "captured.txt")
        tpl = "python3 -c \"print('PY3-OK')\" > " + out
        r = _loop(root, ["--once", "sprint-autopilot", "--unattended"],
                  {"HOME": home, "PATH": farm, "AIDP_AGENT": "claude", "AIDP_AGENT_EXEC": tpl})
        text = open(out, encoding="utf-8").read() if os.path.isfile(out) else ""
        check("只有 python 时 --once 仍 rc=0", r.returncode == 0)
        check("被唤起的 Agent 会话里 python3 可用（PATH 前置转发壳）", "PY3-OK" in text)
    finally:
        shutil.rmtree(home, ignore_errors=True)
        shutil.rmtree(base, ignore_errors=True)
        shutil.rmtree(root, ignore_errors=True)


def test_agent_loop():
    print("【agent_loop.sh --once】")
    home = tempfile.mkdtemp()
    root = _mkproj()
    try:
        out = os.path.join(root, "captured.txt")
        tpl = ("printf '%s\\n' {prompt} > " + out +
               " && echo \"TICK=$AIDP_TICK_COMMAND\" >> " + out +
               " && echo \"ARGS=$ARGUMENTS\" >> " + out)
        r = _loop(root, ["--once", "sprint-autopilot", "--unattended"],
                  {"HOME": home, "AIDP_AGENT": "claude", "AIDP_AGENT_EXEC": tpl})
        text = open(out, encoding="utf-8").read() if os.path.isfile(out) else ""
        check("--once rc=0", r.returncode == 0)
        check("claude 提示词 = /<命令> + 自动补 --no-loop、不重复 --unattended",
              text.splitlines()[0:1] == ["/sprint-autopilot --unattended --no-loop"])
        check("导出 AIDP_TICK_COMMAND", "TICK=sprint-autopilot" in text)
        check("导出 ARGUMENTS", "ARGS=--unattended --no-loop" in text)
        check("日志落 memory/.aidp/logs/<命令>.log",
              os.path.isfile(os.path.join(root, "memory", ".aidp", "logs", "sprint-autopilot.log")))

        os.remove(out)
        # 无已部署待测版本的空转 tick（B-07 确定性空闲门）：tick-check 自己刷新心跳并跳过，不再拉起 Agent 会话。
        r = _loop(root, ["--once", "sprint-aiauto-test"],
                  {"HOME": home, "AIDP_AGENT": "codex", "AIDP_AGENT_EXEC": tpl})
        hb = json.load(open(os.path.join(root, "memory", ".sprint-autopilot-baseline.json"), encoding="utf-8")) \
            if os.path.isfile(os.path.join(root, "memory", ".sprint-autopilot-baseline.json")) else {}
        check("无待测版本的空转测试 tick 不启动 Agent、但刷新测试心跳",
              r.returncode == 0 and not os.path.isfile(out) and bool(hb.get("aiauto_test_heartbeat_at")))
        # (out 在上一步未生成，无需清理)
        # 有已部署待测版本却没有可核验的 autopilot 测试委派：只跳过，不启动 Agent、不靠命令名获得授权。
        _deploy_pending_test_target(root)
        r = _loop(root, ["--once", "sprint-aiauto-test"],
                  {"HOME": home, "AIDP_AGENT": "codex", "AIDP_AGENT_EXEC": tpl})
        check("有待测版本但无委派的测试 tick 不启动 Agent", not os.path.isfile(out) and r.returncode != 1)
        os.path.isfile(os.path.join(root, "memory", ".sprint-autopilot-baseline.json")) and os.remove(
            os.path.join(root, "memory", ".sprint-autopilot-baseline.json"))

        r = _loop(root, ["--once", "sprint-autopilot"], {"HOME": home, "AIDP_AGENT": "dsh", "AIDP_AGENT_EXEC": ""})
        check("dsh 无执行模板 → rc=2 并提示配置", r.returncode == 2 and "scheduler.exec.dsh" in r.stderr)

        with open(os.path.join(root, "memory", "aidp-config.yaml"), "w", encoding="utf-8") as fh:
            fh.write("scheduler:\n  agent: dsh\n  exec: {dsh: \"printf '%s' {prompt} > " + out + "\"}\n")
        os.path.isfile(out) and os.remove(out)
        env = {"HOME": home, "AIDP_AGENT_EXEC": ""}
        r = _loop(root, ["--once", "sprint-autopilot"], dict(env, AIDP_AGENT=""))
        text = open(out, encoding="utf-8").read() if os.path.isfile(out) else ""
        check("scheduler.agent + scheduler.exec.<agent> 使用 DSH 原生命令",
              r.returncode == 0 and text.startswith("/sprint-autopilot --unattended --no-loop"))
        check("dsh 提示词不含 aidp-cmd", "aidp-cmd" not in text.splitlines()[0])

        r = _loop(root, ["--once", "sprint-autopilot"],
                  {"HOME": home, "AIDP_AGENT": "claude", "AIDP_AGENT_EXEC": "sh -c 'exit 17'"})
        log = os.path.join(root, "memory", ".aidp", "logs", "sprint-autopilot.log")
        check("执行失败 → --once 返回原始 rc=17", r.returncode == 17)
        check("执行失败日志记录原始 rc", "结束 rc=17" in open(log, encoding="utf-8").read())

        import fcntl
        lock = os.path.join(root, "memory", ".aidp", "locks", "loop-sprint-autopilot.lock")
        with open(lock, "w") as lk:
            fcntl.flock(lk.fileno(), fcntl.LOCK_EX)
            r = _loop(root, ["--once", "sprint-autopilot"],
                      {"HOME": home, "AIDP_AGENT": "claude", "AIDP_AGENT_EXEC": "sh -c 'exit 17'"})
            check("锁竞争跳过 → --once 正常退出", r.returncode == 0)

        r = subprocess.run(["bash", "-n", LOOP], capture_output=True, text=True)
        check("bash -n 语法检查通过", r.returncode == 0)
    finally:
        shutil.rmtree(root, ignore_errors=True)
        shutil.rmtree(home, ignore_errors=True)


def test_agent_loop_installed_layouts():
    print("【安装后平铺运行根启动双链路】")
    from pathlib import Path
    scaffold_scripts = Path(SCRIPTS).parents[1] / "skills" / "aidp-code-engineer" / "scripts"
    sys.path.insert(0, str(scaffold_scripts))
    from runtime_layout import render_text

    for runtime_home, agent in ((".claude", "claude"), (".agents", "codex"), (".agents", "dsh")):
        root = _mkproj()
        _deploy_pending_test_target(root)
        home = tempfile.mkdtemp()
        try:
            installed = Path(root) / runtime_home / "scripts"
            installed.parent.mkdir()
            shutil.move(str(Path(root) / ".aidp" / "scripts"), str(installed))
            for path in installed.iterdir():
                if path.suffix in {".py", ".sh"}:
                    path.write_text(render_text(path.read_text(encoding="utf-8"), runtime_home), encoding="utf-8")
            for command in ("sprint-autopilot", "sprint-aiauto-test"):
                env = dict(os.environ, HOME=home, AIDP_AGENT=agent,
                           AIDP_AGENT_EXEC='printf "%s\\n" "$PWD" "$AIDP_HOME" {prompt} > captured.txt')
                for key in ("AIDP_HOME", "AIDP_PROJECT_ROOT", "AIDP_TICK_COMMAND", "AIDP_TICK_TOKEN"):
                    env.pop(key, None)
                (Path(root) / "captured.txt").unlink(missing_ok=True)
                result = subprocess.run(["bash", str(installed / "agent_loop.sh"), "--once", command],
                                        cwd=home, env=env, capture_output=True, text=True, timeout=30)
                capture = Path(root) / "captured.txt"
                lines = capture.read_text(encoding="utf-8").splitlines() if capture.exists() else []
                prefix = "$" if agent == "codex" else "/"
                if command == "sprint-aiauto-test":
                    # 测试链路必须带可核验 autopilot 委派；无委派时只定位根并跳过，不启动 Agent。
                    check(f"{runtime_home}/{agent}/{command} 有待测版本无委派不启动", not lines)
                else:
                    check(f"{runtime_home}/{agent}/{command} 从外部目录启动并定位项目根",
                          result.returncode == 0 and lines == [root, str(installed.parent),
                              f"{prefix}{command} --unattended --no-loop"])
                check(f"{runtime_home}/{agent}/{command} 日志写入项目运行态",
                      (Path(root) / "memory" / ".aidp" / "logs" / f"{command}.log").is_file())
        finally:
            shutil.rmtree(root, ignore_errors=True)
            shutil.rmtree(home, ignore_errors=True)


def _alerts(root):
    p = os.path.join(root, S.ALERTS_REL)
    return [json.loads(x) for x in open(p, encoding="utf-8").read().splitlines()] if os.path.isfile(p) else []


def _lock_free(path):
    import fcntl
    with open(path, "a") as fh:
        try:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return False
        fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
    return True


def test_agent_loop_timeout_and_lock():
    print("【agent_loop 超时记账 / 锁文件口径 / fd 9 不外泄】")
    home = tempfile.mkdtemp()
    root = _mkproj()
    try:
        env = {"HOME": home, "AIDP_AGENT": "claude", "AIDP_AGENT_EXEC": "sleep 5", "AIDP_TICK_MAX_SECONDS": "1"}
        r = _loop(root, ["--once", "sprint-autopilot"], env)
        recs = [x for x in _alerts(root) if x.get("kind") == "loop-tick-timeout"]
        check("超时 → rc=124", r.returncode == 124)
        check("★超时必落告警台账 kind=loop-tick-timeout（cron 丢 stderr 也要停得响）",
              len(recs) == 1 and recs[0]["command"] == "sprint-autopilot" and recs[0]["streak"] == 1)
        _loop(root, ["--once", "sprint-autopilot"], env)
        _loop(root, ["--once", "sprint-autopilot"], env)
        st = json.load(open(os.path.join(root, S.TICK_TIMEOUT_STATE_REL), encoding="utf-8"))
        check("连续超时计数累加到 3", st.get("sprint-autopilot", {}).get("streak") == 3)
        r = _loop(root, ["--once", "sprint-autopilot"], dict(env, AIDP_AGENT_EXEC="true"))
        st = json.load(open(os.path.join(root, S.TICK_TIMEOUT_STATE_REL), encoding="utf-8"))
        check("超时达阈后的退避轮不清计数", r.returncode == 0 and st["sprint-autopilot"]["streak"] == 3)
        r = _loop(root, ["--once", "sprint-autopilot"], dict(env, AIDP_AGENT_EXEC="true"))
        st = json.load(open(os.path.join(root, S.TICK_TIMEOUT_STATE_REL), encoding="utf-8"))
        check("成功执行清零连续计数", r.returncode == 0 and "sprint-autopilot" not in st)

        lock = os.path.join(root, "memory", ".aidp", "locks", "loop-sprint-autopilot.lock")
        body = json.load(open(lock, encoding="utf-8"))
        check("取得锁后写入本轮起点 started_at", body.get("owner") == "agent_loop"
              and abs(body.get("started_at", 0) - __import__("time").time()) < 120)
        import fcntl
        with open(lock, "a") as lk:
            fcntl.flock(lk.fileno(), fcntl.LOCK_EX)
            with open(lock, "w") as fh:
                fh.write('{"owner":"agent_loop","started_at":123}\n')
            r = _loop(root, ["--once", "sprint-autopilot"], dict(env, AIDP_AGENT_EXEC="true"))
            check("★「跳过」不截断锁文件（起点不被刷新）", r.returncode == 0
                  and json.load(open(lock, encoding="utf-8")).get("started_at") == 123)

        r = _loop(root, ["--once", "sprint-autopilot"],
                  dict(env, AIDP_TICK_MAX_SECONDS="60",
                       AIDP_AGENT_EXEC="sleep 30 >/dev/null 2>&1 & printf '%s' $! > bg.pid"))
        check("★后台常驻进程不继承 fd 9：tick 结束即释放锁", r.returncode == 0 and _lock_free(lock))
        with open(os.path.join(root, "bg.pid")) as fh:
            bg_pid = int(fh.read())
        try:
            os.kill(bg_pid, 15)   # 仅清理本用例明确创建的进程，禁止按进程名扫杀。
        except ProcessLookupError:
            pass

        # macOS 形态：PATH 里没有 flock / timeout → python3 回退
        fake = tempfile.mkdtemp()
        for tool in ("bash", "sh", "python3", "dirname", "basename", "sed", "mkdir", "date", "sleep", "true", "cat", "git", "tr", "uname", "grep"):
            src = shutil.which(tool)
            if src:
                os.symlink(src, os.path.join(fake, tool))
        envm = dict(env, PATH=fake)
        r = _loop(root, ["--once", "sprint-autopilot"], envm)
        log = open(os.path.join(root, "memory", ".aidp", "logs", "sprint-autopilot.log"), encoding="utf-8").read()
        check("无 flock/timeout：python3 回退仍硬超时（rc=124）", r.returncode == 124 and "上限，已终止" in log)
        with open(lock, "a") as lk:
            fcntl.flock(lk.fileno(), fcntl.LOCK_EX)
            r = _loop(root, ["--once", "sprint-autopilot"], dict(envm, AIDP_AGENT_EXEC="exit 9"))
            check("★无 flock：锁竞争仍判「跳过」而非把 127 当被占", r.returncode == 0
                  and "上一轮仍在运行，跳过" in open(os.path.join(root, "memory", ".aidp", "logs",
                                                         "sprint-autopilot.log"), encoding="utf-8").read())
        r = _loop(root, ["--once", "sprint-autopilot"], dict(envm, AIDP_AGENT_EXEC="exit 9"))
        check("无 flock：取得锁后照常执行并透传 rc", r.returncode == 9)
        shutil.rmtree(fake, ignore_errors=True)
    finally:
        shutil.rmtree(root, ignore_errors=True)
        shutil.rmtree(home, ignore_errors=True)


def test_tick_result_and_lock_age():
    print("【tick-result 连续超时 / 持锁时长取锁内容】")
    root = _mkproj()
    try:
        A = lambda rc: type("A", (), {"command": "sprint-aiauto-test", "rc": rc, "tick_max": "60", "log": ""})()
        rcs = [S.do_tick_result(root, A(124), send_notify=False) for _ in range(3)]
        check("前两次超时 rc=0、第 3 次达阈 rc=3 且 notified", [x[0] for x in rcs] == [0, 0, 3]
              and rcs[2][1]["notified"] and not rcs[1][1]["notified"])
        check("每次超时都写告警台账", len([x for x in _alerts(root) if x["kind"] == "loop-tick-timeout"]) == 3)
        rc, res = S.do_tick_result(root, A(0), send_notify=False)
        check("成功轮清零", rc == 0 and res["streak"] == 0
              and S.do_tick_result(root, A(137), send_notify=False)[1]["streak"] == 1)

        import fcntl
        import time as _t
        lockd = os.path.join(root, "memory", ".aidp", "locks")
        os.makedirs(lockd, exist_ok=True)
        lp = os.path.join(lockd, "loop-sprint-aiauto-test.lock")
        with open(lp, "w") as lk:
            lk.write(json.dumps({"owner": "agent_loop", "started_at": int(_t.time()) - 99999}) + "\n")
            lk.flush()
            fcntl.flock(lk.fileno(), fcntl.LOCK_EX)
            os.utime(lp, None)                   # mtime 刷到「刚才」—— 旧口径会判持锁很短
            age = S.lock_hold_age(root, "sprint-aiauto-test")
            check("★持锁时长优先取锁内容 started_at（不被 mtime 刷新骗过）", age is not None and age >= 99990)
    finally:
        shutil.rmtree(root, ignore_errors=True)


def test_install_preflight():
    print("【install 预检】")
    root = _mkproj()
    home = tempfile.mkdtemp()
    try:
        r = _sched(["install", "--platform", "cron", "--dry-run", "--json", "--agent", "dsh"], root, home)
        res = json.loads(r.stdout or "{}")
        check("★dsh 未配 exec → install rc=2（不装注定失败的任务）", r.returncode == 2
              and "scheduler.exec.dsh" in (res.get("error") or ""))
        bare = _mkproj(choose_branch_policy=False)
        try:
            r = _sched(["install", "--platform", "cron", "--dry-run", "--json", "--agent", "claude"], bare, home)
            res = json.loads(r.stdout or "{}")
            check("★P1-4 Git 项目未选分支偏好 → install 拒绝并给出一次性设置命令（不拖到首个 tick）", r.returncode == 2
                  and "branch_policy" in (res.get("error") or "") and "aidp_config.py set" in (res.get("error") or ""))
            check("技术选型缺失 → install WARN（D3 门提前暴露）", any("技术选型" in w for w in res.get("warnings") or []))
        finally:
            shutil.rmtree(bare, ignore_errors=True)
        r = _sched(["install", "--platform", "cron", "--dry-run", "--json", "--agent", "claude"], root, home)
        res = json.loads(r.stdout or "{}")
        check("claude 未放行 Bash/Agent → WARN 但照装", r.returncode == 0
              and any("Bash/Agent" in w for w in res.get("warnings") or []))
        os.makedirs(os.path.join(root, ".claude"))
        with open(os.path.join(root, ".claude", "settings.json"), "w", encoding="utf-8") as fh:
            json.dump({"permissions": {"allow": ["Bash", "Agent", "Skill"]}}, fh)
        r = _sched(["install", "--platform", "cron", "--dry-run", "--json", "--agent", "claude"], root, home)
        res = json.loads(r.stdout or "{}")
        check("permissions.allow 覆盖后不再 WARN", r.returncode == 0
              and not any("permissions.allow" in w for w in res.get("warnings") or []))
        check("★B-05 通知渠道未就绪 → install 显著 WARN（冻结/挂死告警只落本地台账）", any(
            "通知渠道未就绪" in w for w in res.get("warnings") or []))
        r = _sched(["status", "--platform", "cron", "--json"], root, home)
        st = json.loads(r.stdout or "{}")
        check("status 展示通知就绪度与预算容量说明", st.get("notify", {}).get("ready") is False
              and "有限硬顶" in (st.get("budget_note") or ""))
    finally:
        shutil.rmtree(root, ignore_errors=True)
        shutil.rmtree(home, ignore_errors=True)


def test_tick_flags_loop_evidence_and_mutex():
    print("【tick_flags：LOOP_EVIDENCE 自适应 / tick 级互斥】")
    import autopilot_tick_flags as TF
    now = 100000.0
    check("固定 40 分钟内两次 → 成立", TF.loop_evidence([now - 1200, now - 600], now, 2400))
    check("★1h 长 tick 节奏（间隔 70 分钟）在 tick_max=7200 下成立",
          TF.loop_evidence([now - 8400, now - 4200], now, 7200))
    check("同节奏在旧固定 2400s 口径下不成立（回归对照）",
          not TF.loop_evidence([now - 8400, now - 4200], now, 2400))
    check("只有 1 次历史 → 不成立（手工连跑两遍不升级）", not TF.loop_evidence([now - 60], now, 7200))
    check("链中有一段超限 → 不成立", not TF.loop_evidence([now - 20000, now - 600], now, 7200))

    root = _mkproj()
    try:
        with open(os.path.join(root, S.BASELINE_REL), "w", encoding="utf-8") as fh:
            json.dump({}, fh)
        script = os.path.join(root, ".aidp", "scripts", "autopilot_tick_flags.py")
        lock = os.path.join(root, "memory", ".aidp", "locks", "loop-sprint-autopilot.lock")
        env = dict(os.environ)
        env.pop("AIDP_TICK_COMMAND", None)

        def parse(extra_env=None, token=""):
            args = [sys.executable, script, "parse", "--command", "autopilot", "--arguments=--unattended"]
            if token:
                args += ["--lock-token", token]
            return subprocess.run(args, cwd=root, capture_output=True, text=True,
                                  env=dict(env, **(extra_env or {})), timeout=60)

        def finish(token):
            return subprocess.run([sys.executable, script, "finish", "--command", "autopilot",
                                   "--lock-token", token], cwd=root, capture_output=True, text=True)

        r = parse()
        body = json.load(open(lock, encoding="utf-8"))
        token = body.get("token", "")
        check("会话 tick 在 parse 退出后保留持久占位", r.returncode == 0 and body.get("owner") == "session"
              and token and S.lock_held(root, "sprint-autopilot"))
        check("另一 parse 不得猜测同会话而接管", parse().returncode == 4)
        check("本轮显式沿用 token 才允许重新解析", parse(token=token).returncode == 0)
        check("错误 token 不释放别人占位", finish("wrong").returncode == 1
              and S.lock_held(root, "sprint-autopilot"))
        check("本轮 finish 释放占位", finish(token).returncode == 0 and not S.lock_held(root, "sprint-autopilot"))
        import fcntl
        with open(lock, "a") as lk:
            fcntl.flock(lk.fileno(), fcntl.LOCK_EX)
            with open(lock, "w") as fh:
                fh.write('{"owner":"agent_loop","token":"wrapper-token","started_at":1}\n')
            r = parse()
            check("★另一 tick（OS 调度）持锁 → rc=4 退本 tick", r.returncode == 4)
            check("★并发冲突落告警台账 kind=tick-concurrent",
                  any(x.get("kind") == "tick-concurrent" for x in _alerts(root)))
            check("仅设置命令环境变量不构成复用锁证据",
                  parse({"AIDP_TICK_COMMAND": "sprint-autopilot"}).returncode == 4)
            r = parse({"AIDP_TICK_COMMAND": "sprint-autopilot", "AIDP_TICK_TOKEN": "wrapper-token"})
            check("★agent_loop 拉起的 tick 不自锁（整轮 shell 仍持有锁）", r.returncode == 0)
    finally:
        shutil.rmtree(root, ignore_errors=True)


def test_session_reservation_lifecycle():
    print("【直接 tick 持久占位生命周期】")
    root, home = _mkproj(), tempfile.mkdtemp()
    try:
        lock = os.path.join(root, "memory", ".aidp", "locks", "loop-sprint-autopilot.lock")
        os.makedirs(os.path.dirname(lock), exist_ok=True)
        with open(lock, "w") as fh:
            json.dump({"owner": "session", "token": "live-tick", "started_at": 1}, fh)
        # 模拟跨工具调用：没有短命 Python 持有 flock，但占位仍必须挡住 OS tick。
        r = _loop(root, ["--once", "sprint-autopilot"],
                  {"HOME": home, "AIDP_AGENT": "claude", "AIDP_AGENT_EXEC": "touch ran"})
        check("直接 tick 占位持续挡住 OS tick", r.returncode == 0
              and not os.path.exists(os.path.join(root, "ran")))
        check("★B-09 超 30 分钟的遗留占位跳过时写一条本地告警",
              sum(1 for x in _alerts(root) if x.get("kind") == "loop-session-placeholder") == 1)
        _loop(root, ["--once", "sprint-autopilot"], {"HOME": home, "AIDP_AGENT": "claude", "AIDP_AGENT_EXEC": "touch ran"})
        check("占位告警每小时至多一条（去重）",
              sum(1 for x in _alerts(root) if x.get("kind") == "loop-session-placeholder") == 1)
        with open(lock, "w") as fh:
            json.dump({"owner": "session", "token": "live-tick", "started_at": 1}, fh)
        ns = type("A", (), {"scheduled": True})()
        rc, res = S.do_watchdog(root, ns, send_notify=False)
        check("没有首次心跳的陈旧占位也判 hung", rc == 3 and res["chains"]["dev"]["state"] == "hung")
    finally:
        shutil.rmtree(root, ignore_errors=True)
        shutil.rmtree(home, ignore_errors=True)


def test_fallback_lock_lifetime():
    print("【无 flock 时的真实并发互斥】")
    root, home, fake = _mkproj(), tempfile.mkdtemp(), tempfile.mkdtemp()
    proc = None
    try:
        for tool in ("bash", "sh", "python3", "dirname", "basename", "sed", "mkdir", "date", "sleep", "git", "tr", "uname", "grep"):
            src = shutil.which(tool)
            if src:
                os.symlink(src, os.path.join(fake, tool))
        env = dict(os.environ, HOME=home, PATH=fake, AIDP_AGENT="claude",
                   AIDP_AGENT_EXEC="touch started; sleep 3", AIDP_TICK_MAX_SECONDS="10")
        # touch 用 bash 内建替代，避免依赖裁剪后的 PATH。
        env["AIDP_AGENT_EXEC"] = "printf started > started; sleep 3"
        proc = subprocess.Popen(["bash", os.path.join(root, ".aidp", "scripts", "agent_loop.sh"),
                                 "--once", "sprint-autopilot"], cwd=root, env=env,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        import time
        deadline = time.monotonic() + 10
        while not os.path.isfile(os.path.join(root, "started")) and time.monotonic() < deadline:
            time.sleep(0.05)
        lock = os.path.join(root, "memory", ".aidp", "locks", "loop-sprint-autopilot.lock")
        check("fallback 加锁子进程退出后，执行中的 shell 仍持锁", os.path.exists(lock) and not _lock_free(lock))
        second = _loop(root, ["--once", "sprint-autopilot"], dict(env, AIDP_AGENT_EXEC="exit 19"))
        check("fallback 第二个真实 tick 被跳过", second.returncode == 0)
        proc.communicate(timeout=15)
        check("fallback 整轮结束即释放锁", proc.returncode == 0 and _lock_free(lock))
    finally:
        if proc is not None and proc.poll() is None:
            proc.terminate()
            proc.communicate(timeout=15)
        for p in (root, home, fake):
            shutil.rmtree(p, ignore_errors=True)


def test_cicd_retry_priority_and_poll():
    print("【PRD 重试上限真实消费】")
    from pathlib import Path
    import autopilot_tick_flags as TF
    root = _mkproj("cicd:\n  max_retries: 8\n")
    old_cwd = os.getcwd()
    try:
        os.chdir(root)
        prd = Path("docs/requirements/V1.0.0/产品提供/PRD.md")
        prd.parent.mkdir(parents=True)
        prd.write_text("autopilot_decisions:\n  deployment:\n    cicd_max_retries: 0\n", encoding="utf-8")
        check("PRD 的 0 次重试覆盖配置 8", TF._cicd_max_retries({"TARGET_VERSION": "V1.0.0"}) == "0")
        data = {"autopilot": {"target_version": "V1.0.0"}, "versions": {"V1.0.0": {
            "current_build": "V1.0.0_build1001", "builds": [{"build": "V1.0.0_build1001", "push_commit": "abc"}],
            "cicd_run": {"run_id": "123", "pipeline": "deploy"}}}}
        Path(S.BASELINE_REL).write_text(json.dumps(data), encoding="utf-8")
        # 用替身拦截 CICD 平台边界；真实执行 flow、tick flags 与 baseline 读取。
        Path(".aidp/scripts/cicd_watch.py").write_text(
            'import sys,json\nfrom pathlib import Path\n'
            'if sys.argv[sys.argv.index("--mode")+1] == "consume":\n'
            ' Path("memory/.aidp/consume-code").write_text(sys.argv[sys.argv.index("--result-code")+1])\n'
            ' print(json.dumps({"next_action":"abort"})); sys.exit(3)\n'
            'n=sys.argv[sys.argv.index("--max-retries")+1] if "--max-retries" in sys.argv else "missing"\n'
            'print(json.dumps({"verdict":"failed","received_max_retries":n}))\nsys.exit(2)\n', encoding="utf-8")
        flow = Path(SCRIPTS).parent / "flows/sprint-autopilot/phase-3-6b.md"
        code = flow.read_text(encoding="utf-8").split("```bash\n", 1)[1].split("```", 1)[0]
        result = subprocess.run(["bash", "-c", code.replace("{{AIDP_HOME}}", ".aidp")],
                                capture_output=True, text=True, timeout=30)
        rec = json.loads(Path("memory/.aidp/cicd-poll.json").read_text())
        check("实际 poll 调用收到 PRD max-retries=0", rec.get("received_max_retries") == "0")
        check("原始失败 rc 交给 consume 且冻结出口终止围栏",
              result.returncode == 3 and Path("memory/.aidp/consume-code").read_text() == "2")
        prd.write_text("autopilot_decisions:\n  deployment:\n    cicd_max_retries: invalid\n", encoding="utf-8")
        check("非法 PRD 值回落项目配置", TF._cicd_max_retries({"TARGET_VERSION": "V1.0.0"}) == "8")
        Path("memory/aidp-config.yaml").unlink()
        # aidp_config 按路径缓存，清缓存后验证缺省。
        import aidp_config
        if hasattr(aidp_config, "load") and hasattr(aidp_config.load, "cache_clear"):
            aidp_config.load.cache_clear()
        # 默认路径用独立进程，避免测试配置缓存掩盖真实结果。
        r = subprocess.run([sys.executable, ".aidp/scripts/autopilot_tick_flags.py", "--command", "autopilot", "--shell"],
                           capture_output=True, text=True, timeout=30)
        check("项目配置缺失回落默认3", "CICD_MAX_RETRIES=3" in r.stdout)
    finally:
        os.chdir(old_cwd)
        shutil.rmtree(root, ignore_errors=True)


def _baseline(root):
    with open(os.path.join(root, S.BASELINE_REL), encoding="utf-8") as fh:
        return json.load(fh)


def test_delegation_gap_signals():
    print("【待测版本无可信委派：告警 + 心跳 + 去重 + 真因分流】")
    home = tempfile.mkdtemp()
    root = _mkproj()
    try:
        started = os.path.join(root, "started.txt")
        env = {"HOME": home, "AIDP_AGENT": "claude", "AIDP_AGENT_EXEC": "touch " + started}
        _deploy_pending_test_target(root)
        rcs = [_loop(root, ["--once", "sprint-aiauto-test"], env).returncode for _ in range(4)]
        log = open(os.path.join(root, "memory", ".aidp", "logs", "sprint-aiauto-test.log"), encoding="utf-8").read()
        check("无委派的待测 tick 不启动 Agent 且 wrapper 正常退出", not os.path.exists(started) and rcs == [0, 0, 0, 0])
        check("日志写明真因 test-delegation-unverified，不再称“失败退避”",
              "test-delegation-unverified" in log and "失败退避" not in log)
        hb = _baseline(root).get("aiauto_test_heartbeat_at")
        check("无委派时测试链路心跳被刷新（链路存活，诊断交给告警）", bool(hb) and S._parse_ts(hb) is not None
              and S.heartbeat_report(root)["test"]["state"] == "fresh")
        gap = [x for x in _alerts(root) if x.get("kind") == "test-delegation-unverified"]
        check("连续 4 轮仅按 version+build 告警一次", len(gap) == 1 and gap[0]["version"] == "V1.0.0"
              and gap[0]["build"] == "V1.0.0_build1001")
        check("告警写清“待测版本无可信委派/清单缺失”", gap and "无可信委派/清单缺失" in gap[0]["message"])
        check("达阈后顶层标 manifest-missing@V（开发链路据此分流 reason）",
              _baseline(root).get("aiauto_blocked_reason") == "manifest-missing@V1.0.0")
        # 版本已内部发布 → 不再是待测目标：tick-check 确定性空闲门跳过（不拉起 Agent），阻塞标记与去重状态被清除。
        bl = _baseline(root)
        bl["versions"]["V1.0.0"]["internal_released_at"] = "2026-01-02T00:00:00Z"
        with open(os.path.join(root, S.BASELINE_REL), "w", encoding="utf-8") as fh:
            json.dump(bl, fh)
        r = _loop(root, ["--once", "sprint-aiauto-test"], env)
        check("目标消失后空闲门跳过且不启动 Agent", r.returncode == 0 and not os.path.exists(started))
        check("目标消失后清除 manifest-missing 标记", "aiauto_blocked_reason" not in _baseline(root))
        check("wrapper 不再有第二套委派核验分支（单一判据在 tick-check）",
              "test_handoff_context" not in open(LOOP, encoding="utf-8").read()
              and "_has_pending_test_target" not in open(LOOP, encoding="utf-8").read())
    finally:
        shutil.rmtree(root, ignore_errors=True)
        shutil.rmtree(home, ignore_errors=True)


def test_headless_autopilot_authorization():
    print("【无头 autopilot tick 的授权来源：确定性生产者 / 缺失即停并告警】")
    home = tempfile.mkdtemp()
    root = _mkproj(authorized=False)
    try:
        started = os.path.join(root, "started.txt")
        env = {"HOME": home, "AIDP_AGENT": "claude", "AIDP_AGENT_EXEC": "touch " + started}
        rcs = [_loop(root, ["--once", "sprint-autopilot"], env).returncode for _ in range(2)]
        auth = [x for x in _alerts(root) if x.get("kind") == "loop-no-authorization"]
        check("无用户持续指令：不启动 Agent、不让执行 LLM 自编来源", not os.path.exists(started) and rcs == [0, 0])
        check("缺失授权以 UNVERIFIED 告警且去重", len(auth) == 1 and "UNVERIFIED" in auth[0]["message"]
              and "--authorization-text" in auth[0]["message"])
        check("缺失授权时刷新开发链路心跳（具体告警而非“无心跳”）",
              bool(_baseline(root).get("autopilot_loop_heartbeat_at")))
        log = open(os.path.join(root, "memory", ".aidp", "logs", "sprint-autopilot.log"), encoding="utf-8").read()
        check("日志写明 authorization-unverified", "authorization-unverified" in log)
        check("模板默认配置不构成授权", not S.authorization_available(root, "sprint-autopilot"))

        # 用户经 install 记录持续指令后：每轮生成确定性来源（request_id = 本轮令牌）。
        text = "请 7x24 持续运行 /sprint-autopilot 完成全部版本"
        S.record_authorization(root, text)
        envf, tokf = os.path.join(root, "env.txt"), os.path.join(root, "tok.txt")
        tpl = ("printf '%s' \"$AUTHORIZATION_SOURCE_JSON\" > " + envf + " && printf '%s' \"$AIDP_TICK_TOKEN\" > " + tokf)
        r = _loop(root, ["--once", "sprint-autopilot", "--skip-aiauto-test"], dict(env, AIDP_AGENT_EXEC=tpl))
        check("记录指令后 tick 启动", r.returncode == 0 and os.path.isfile(envf))
        src = json.loads(open(envf, encoding="utf-8").read())
        import execution_policy as policy
        check("来源 = explicit-command、persistent、取自 install 记录的用户原话、request_id=本轮令牌",
              src["kind"] == "explicit-command" and src["persistent"] is True and src["text"] == text
              and src["command"] == "/sprint-autopilot" and src["request_id"] == open(tokf).read())
        check("来源保留真实选项（--skip-aiauto-test 会据此减权）",
              "--skip-aiauto-test" in src["options"] and "--unattended" in src["options"]
              and "live-tests" not in policy.command_grants(src))
        check("来源通过授权校验", policy.validate_source(src)["request_id"] == src["request_id"])

        # 用户在配置里明确选择的 project-policy 同样是真实来源：无需供给，也不告警。
        root2 = _mkproj(authorized=False, config=(
            "execution_policy:\n  authorization_source:\n    kind: project-policy\n    user_selected: true\n"
            "    command: /sprint-autopilot\n    request_id: chosen-1\n    text: 用户选择持续运行 autopilot\n"))
        try:
            r = _loop(root2, ["--once", "sprint-autopilot"], env)
            check("用户已选 project-policy：直接启动，不供给也不告警",
                  os.path.exists(started) and not [x for x in _alerts(root2) if x.get("kind") == "loop-no-authorization"])
        finally:
            shutil.rmtree(root2, ignore_errors=True)
    finally:
        shutil.rmtree(root, ignore_errors=True)
        shutil.rmtree(home, ignore_errors=True)


def test_install_records_user_instruction():
    print("【install 记录用户持续指令 / 缺失提示 / uninstall 撤销】")
    from types import SimpleNamespace
    from unittest.mock import patch
    home = tempfile.mkdtemp()
    root = _mkproj(authorized=False)
    try:
        auth = os.path.join(root, S.AUTHORIZATION_STATE_REL)
        r = _sched(["install", "--platform", "schtasks", "--json"], root, home)
        res = json.loads(r.stdout)
        check("未给用户指令的 install 提示将告警停止，且不落盘伪造来源",
              r.returncode == 0 and any("未记录用户持续执行指令" in w for w in res["warnings"]) and not os.path.exists(auth))
        r = _sched(["install", "--platform", "schtasks", "--authorization-text", "<用户原话>"], root, home)
        check("占位文本不被当作授权", r.returncode == 2 and not os.path.exists(auth))
        r = _sched(["install", "--platform", "schtasks", "--dry-run", "--authorization-text", "请持续运行 autopilot"], root, home)
        check("dry-run 不落盘", r.returncode == 0 and not os.path.exists(auth))
        r = _sched(["install", "--platform", "schtasks", "--authorization-text", "请持续运行 autopilot",
                    "--authorization-request-id", "req-42", "--json"], root, home)
        rec = S.load_authorization(root)
        check("给出用户原话的 install 落盘 persistent 指令", r.returncode == 0 and rec
              and rec["text"] == "请持续运行 autopilot" and rec["install_request_id"] == "req-42")
        r = _sched(["install", "--platform", "schtasks", "--json"], root, home)
        check("已有记录后不再提示缺失", not any("未记录用户持续执行指令" in w for w in json.loads(r.stdout)["warnings"]))
        with patch.object(S, "_read_crontab", return_value=[]), patch.object(S, "_write_crontab", return_value=(0, "")):
            rc, _ = S.do_uninstall(root, SimpleNamespace(platform="cron", dry_run=False))
        check("uninstall 撤销 install 时的持续指令", rc == 0 and not os.path.exists(auth))
    finally:
        shutil.rmtree(root, ignore_errors=True)
        shutil.rmtree(home, ignore_errors=True)


def test_install_auto_renew_authorization():
    print("【自动续额授权校验 / 各平台持久化 / 重装幂等】")
    from types import SimpleNamespace
    from unittest.mock import patch
    for platform in ("cron", "systemd", "launchd", "schtasks"):
        root = _mkproj(authorized=False)
        home = tempfile.mkdtemp()
        try:
            args = SimpleNamespace(agent="codex", platform=platform, dev_interval=None,
                test_interval=None, dry_run=False, authorization_text="请持续运行，预算不足时自动续额两次",
                authorization_request_id="install-renew-1", auto_renew_budget=2)
            with patch.dict(os.environ, HOME=home), patch.object(S, "install_preflight", return_value=([], [])), \
                    patch.object(S, "_run", return_value=(0, "")), \
                    patch.object(S, "_read_crontab", return_value=[]), \
                    patch.object(S, "_write_crontab", return_value=(0, "")) as cron_write:
                args.dry_run = True
                rc, _ = S.do_install(root, args)
                check(platform + " dry-run 不写授权", rc == 0 and not os.path.exists(os.path.join(root, S.AUTHORIZATION_STATE_REL)))
                args.dry_run = False
                args.auto_renew_budget, args.authorization_request_id = 0, "install-renew-zero"
                rc, _ = S.do_install(root, args)
                check(platform + " N=0 持久保存禁用自动续额", rc == 0
                      and S.load_authorization(root).get("auto_renew", {}).get("max") == 0)
                args.auto_renew_budget, args.authorization_request_id = 2, "install-renew-1"
                rc, _ = S.do_install(root, args)
                rec = S.load_authorization(root)
                check(platform + " 持久保存 N", rc == 0 and rec.get("auto_renew", {}).get("max") == 2)
                # 构造已消费次数与 pending：同来源重装不得抹掉恢复凭据。
                rec["auto_renew"] = {"max": 2, "used": 1, "history": [{"version": "V1.0.0"}],
                                     "pending": {"version": "V1.0.0", "new_limits": {"retries": 24}}}
                S._write_json(os.path.join(root, S.AUTHORIZATION_STATE_REL), rec)
                rc, _ = S.do_install(root, args)
                check(platform + " 同请求重装保留次数和 pending", rc == 0 and S.load_authorization(root) == rec)
                for field, value in (("auto_renew_budget", 3), ("authorization_text", "改成无限制持续运行")):
                    before = cron_write.call_count
                    old = getattr(args, field)
                    setattr(args, field, value)
                    try:
                        rc, _ = S.do_install(root, args)
                    except ValueError:
                        rc = 2
                    setattr(args, field, old)
                    check(platform + " 同 request 冲突拒绝 " + field,
                          rc == 2 and S.load_authorization(root) == rec and cron_write.call_count == before)
                for amount, text in ((-1, args.authorization_text), (1.5, args.authorization_text),
                                     (True, args.authorization_text), (1, ""), (1, "<用户原话>")):
                    args.auto_renew_budget, args.authorization_text = amount, text
                    try:
                        rc, _ = S.do_install(root, args)
                    except ValueError:
                        rc = 2
                    check(platform + " 拒绝无效 N/缺本次真实原话 " + repr((amount, text)),
                          rc == 2 and S.load_authorization(root) == rec)
            for invalid in (-1, 1.5, True, "2"):
                try:
                    S.record_authorization(root, "请持续运行", "invalid-install", auto_renew=invalid)
                    rejected = False
                except ValueError:
                    rejected = True
                check(platform + " record 拒绝非法 N " + repr(invalid), rejected)
        finally:
            shutil.rmtree(root, ignore_errors=True)
            shutil.rmtree(home, ignore_errors=True)


def test_install_records_authorization_before_enabling_and_rolls_back():
    print("【install：先落授权再启用定时器；启用失败回退授权；deny 整体禁用必需工具时拒绝】")
    from types import SimpleNamespace
    from unittest.mock import patch

    def make_args(text, request_id, platform="systemd"):
        return SimpleNamespace(agent="codex", platform=platform, dev_interval=None, test_interval=None,
                               dry_run=False, authorization_text=text, authorization_request_id=request_id,
                               auto_renew_budget=0)

    # ① 顺序：启用命令执行时授权已在盘上
    root, home = _mkproj(authorized=False), tempfile.mkdtemp()
    try:
        seen = []

        def fake_run(argv):
            if "enable" in argv:
                seen.append(S.load_authorization(root))
            return 0, ""

        with patch.dict(os.environ, HOME=home), patch.object(S, "install_preflight", return_value=([], [])), \
                patch.object(S, "_run", side_effect=fake_run):
            rc, res = S.do_install(root, make_args("请持续运行 autopilot", "order-1"))
        check("① 启用定时器时授权已落盘（先授权、后启用）", rc == 0 and seen and all(x is not None for x in seen))
        check("① 成功后授权回显在结果里", bool(res.get("authorization")))
    finally:
        shutil.rmtree(root, ignore_errors=True)
        shutil.rmtree(home, ignore_errors=True)

    # ② 授权写不进去 → 根本不启用
    root, home = _mkproj(authorized=False), tempfile.mkdtemp()
    try:
        with patch.dict(os.environ, HOME=home), patch.object(S, "install_preflight", return_value=([], [])), \
                patch.object(S, "_run", return_value=(0, "")) as run, \
                patch.object(S, "record_authorization", side_effect=OSError("disk full")):
            rc, res = S.do_install(root, make_args("请持续运行 autopilot", "fail-1"))
        check("② 授权记录失败 → rc=2 且一条启用命令都没执行", rc == 2 and "disk full" in res.get("error", "")
              and run.call_count == 0)
    finally:
        shutil.rmtree(root, ignore_errors=True)
        shutil.rmtree(home, ignore_errors=True)

    # ③ 启用失败：新装 → 授权文件不留；重装 → 授权回到旧值
    root, home = _mkproj(authorized=False), tempfile.mkdtemp()
    try:
        with patch.dict(os.environ, HOME=home), patch.object(S, "install_preflight", return_value=([], [])):
            with patch.object(S, "_run", return_value=(1, "boom")):
                rc, res = S.do_install(root, make_args("请持续运行 autopilot", "new-1"))
            check("③ 新装启用失败 → rc=2，授权不残留", rc == 2 and S.load_authorization(root) is None
                  and "authorization" not in res)
            with patch.object(S, "_run", return_value=(0, "")):
                rc, _ = S.do_install(root, make_args("请持续运行 autopilot", "old-1"))
            old = S.load_authorization(root)
            check("③ 之后成功安装 → 记录旧授权", rc == 0 and old and old["install_request_id"] == "old-1")
            with patch.object(S, "_run", return_value=(1, "boom")):
                rc, res = S.do_install(root, make_args("改成另一句持续运行原话", "new-2"))
            check("③ 重装启用失败 → rc=2，授权回到安装前的旧值", rc == 2 and S.load_authorization(root) == old)
    finally:
        shutil.rmtree(root, ignore_errors=True)
        shutil.rmtree(home, ignore_errors=True)

    # ④ deny 整体禁用必需工具 → 拒绝；仅缺 allow → 仍 WARN 照装（不能证明必然卡住）
    root, home = _mkproj(), tempfile.mkdtemp()
    try:
        os.makedirs(os.path.join(root, ".claude"), exist_ok=True)
        settings = os.path.join(root, ".claude", "settings.json")
        for deny, expect_refuse in ((["Bash"], True), (["Skill(*)"], True), (["Bash(rm:*)"], False), ([], False)):
            with open(settings, "w", encoding="utf-8") as fh:
                json.dump({"permissions": {"allow": ["Bash", "Agent", "Skill"], "deny": deny}}, fh)
            r = _sched(["install", "--platform", "cron", "--dry-run", "--json", "--agent", "claude"], root, home)
            res = json.loads(r.stdout or "{}")
            check(f"④ deny={deny} → {'拒绝' if expect_refuse else '不拒绝'}",
                  (r.returncode == 2 and "permissions.deny" in (res.get("error") or "")) if expect_refuse
                  else "permissions.deny" not in (res.get("error") or ""))
        os.remove(settings)
        r = _sched(["install", "--platform", "cron", "--dry-run", "--json", "--agent", "claude"], root, home)
        res = json.loads(r.stdout or "{}")
        check("④ 只是没配 allow → 仍只 WARN（可能由更宽权限模式或托管策略补上）", r.returncode == 0
              and any("permissions.allow" in w for w in res.get("warnings") or []))
    finally:
        shutil.rmtree(root, ignore_errors=True)
        shutil.rmtree(home, ignore_errors=True)


def test_authorization_not_needed_with_existing_persistent_root():
    print("【已有根带持续来源时不再供给来源（避免每 tick 修订授权）】")
    import entry_context as E
    root = _mkproj()
    try:
        for args in (("config", "user.name", "t"), ("config", "user.email", "t@example.invalid")):
            subprocess.run(["git", "-C", root, *args], check=True)
        open(os.path.join(root, "a.txt"), "w").write("x")
        subprocess.run(["git", "-C", root, "add", "-A"], check=True)
        subprocess.run(["git", "-C", root, "commit", "-qm", "base"], check=True, capture_output=True)
        text = "请 7x24 持续运行 autopilot"
        status, source, _ = S.tick_authorization(root, "sprint-autopilot", "tok-1", "--unattended --no-loop")
        check("尚无根：供给确定性来源", status == "supplied" and source["request_id"] == "tok-1")
        res = E.resolve_autopilot_root(root, "V1.0.0", authorization_source=source)
        os.makedirs(os.path.join(root, "memory"), exist_ok=True)
        with open(os.path.join(root, S.BASELINE_REL), "w", encoding="utf-8") as fh:
            json.dump({"autopilot": {"execution_context": res["execution_context"]}, "versions": {}}, fh)
        status, source, _ = S.tick_authorization(root, "sprint-autopilot", "tok-2", "--unattended --no-loop")
        check("根已带持续来源：not-needed，不再供给", status == "not-needed" and source is None)
        check("非 autopilot 链路不供给来源", S.tick_authorization(root, "sprint-aiauto-test", "t", "")[0] == "not-needed")
        os.remove(os.path.join(root, S.AUTHORIZATION_STATE_REL))
        # 历史一次性（非持续）来源建立的根不能代表持续授权：缺用户指令时必须判 missing。
        once = E.resolve_autopilot_root(root, "V2.0.0", authorization_source={
            "kind": "explicit-command", "request_id": "once-1", "command": "/sprint-autopilot"})
        with open(os.path.join(root, S.BASELINE_REL), "w", encoding="utf-8") as fh:
            json.dump({"autopilot": {"execution_context": once["execution_context"]}, "versions": {}}, fh)
        check("非持续的历史来源 + 无用户指令：missing", S.tick_authorization(
            root, "sprint-autopilot", "tok-3", "")[0] == "missing")
    finally:
        shutil.rmtree(root, ignore_errors=True)


def test_authorization_take():
    print("【强推授权原子消费】")
    root = _mkproj()
    try:
        be = os.path.join(root, ".aidp", "scripts", "baseline_edit.py")
        base = [sys.executable, be, "--version", "V1.0.0"]
        subprocess.run(base + ["set", "release_force_authorized", "1"], cwd=root, capture_output=True, check=True)
        procs = [subprocess.Popen(base + ["take", "release_force_authorized", "--default", "0"],
                                  cwd=root, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) for _ in range(2)]
        vals = [p.communicate(timeout=10)[0].strip() for p in procs]
        check("并发消费仅一方取到授权，另一方默认拒绝", sorted(vals) == ["0", "1"])
    finally:
        shutil.rmtree(root, ignore_errors=True)


def test_tick_check_headless_permission_deny():
    print("【tick-check 每轮复查 headless 权限 deny 缺口（不只安装期）】")
    root = _mkproj()
    home = tempfile.mkdtemp()
    try:
        os.makedirs(os.path.join(root, ".claude"), exist_ok=True)
        settings = os.path.join(root, ".claude", "settings.json")
        # deny 整体禁用 Bash：无头 tick 一调用即被拒、整轮零进展，但进程 rc=0 —— tick-check 须拦截并记台账。
        with open(settings, "w", encoding="utf-8") as fh:
            json.dump({"permissions": {"allow": ["Bash", "Agent", "Skill"], "deny": ["Bash"]}}, fh)
        r = _sched(["tick-check", "--command", "sprint-autopilot", "--json"], root, home)
        res = json.loads(r.stdout or "{}")
        check("★ deny 整体禁用 Bash → tick-check skip 且 reason=headless-permission-denied",
              r.returncode == 5 and res.get("reason") == "headless-permission-denied"
              and "permissions.deny" in (res.get("error") or ""))
        alerts = os.path.join(root, "memory", ".aidp", "alerts.jsonl")
        ledger = open(alerts, encoding="utf-8").read() if os.path.isfile(alerts) else ""
        check("★ 缺口写本地告警台账（停得响，没被 rc=0 吞掉）", "loop-headless-permission" in ledger)
        # 只缺 allow（不整体 deny）→ 不触发本拦（那是不可证明的 WARN 面，不反复告警）
        with open(settings, "w", encoding="utf-8") as fh:
            json.dump({"permissions": {"allow": ["Agent"]}}, fh)
        r2 = _sched(["tick-check", "--command", "sprint-autopilot", "--json"], root, home)
        res2 = json.loads(r2.stdout or "{}")
        check("★ 只缺 allow → tick-check 不按权限缺口拦截", res2.get("reason") != "headless-permission-denied")
    finally:
        shutil.rmtree(root, ignore_errors=True)
        shutil.rmtree(home, ignore_errors=True)


def test_baseline_epoch():
    print("【baseline_edit epoch】")
    be = os.path.join(SCRIPTS, "baseline_edit.py")
    run = lambda v: subprocess.run([sys.executable, be, "epoch", v], capture_output=True, text=True)
    a, b, bad = run("2026-10-26T10:00:00+08:00"), run("2026-10-26T02:00:00Z"), run("garbage")
    check("+08:00 与 Z 同一时刻 → 同一 epoch", a.returncode == 0 and a.stdout.strip() == b.stdout.strip() != "")
    check("不可解析 → 无输出、rc=1（调用方自定兜底）", bad.returncode == 1 and bad.stdout.strip() == "")


def test_scheduler_defaults_single_source():
    print("【E-06 调度默认值单一信源】")
    import aidp_config
    fb = dict(S._SCHEDULER_FALLBACK, exec={})
    check("aidp_scheduler 兜底默认值与 aidp_config.SCHEDULER_DEFAULTS 一致", fb == aidp_config.SCHEDULER_DEFAULTS)
    src = open(SCHED, encoding="utf-8").read()
    check("aidp_scheduler 头注枚举含 tick_max_seconds", "`stale_cycles` / `tick_max_seconds` / `exec`" in src)


def test_self_check():
    print("【--self-check】")
    r = subprocess.run([sys.executable, SCHED, "--self-check"], capture_output=True, text=True)
    check("aidp_scheduler.py --self-check 通过", r.returncode == 0)


def test_scheduler_docs():
    print("【独立 watchdog 安装说明】")
    repo = os.path.dirname(os.path.dirname(SCRIPTS))
    paths = ("README.md", "memory/aidp-config.yaml", ".aidp/commands/sprint-autopilot.md",
             ".aidp/commands/sprint-aiauto-test.md", ".aidp/flows/sprint-autopilot/usage-guard.md",
             "skills/aidp-code-engineer/sources/root/README.md.tpl", ".aidp/scripts/README.md")
    for relative in paths:
        with open(os.path.join(repo, relative), encoding="utf-8") as fh:
            text = fh.read()
        check(f"{relative} 说明第三条独立 watchdog 调度任务",
              "独立 watchdog" in text or "独立心跳巡检" in text)
    scripts_readme = open(os.path.join(repo, ".aidp/scripts/README.md"), encoding="utf-8").read()
    check("agent_sync README 不再宣称默认生成符号链接",
          "入口默认是相对符号链接" not in scripts_readme and "managed-copy" in scripts_readme)


def test_all_failures_and_backoff():
    print("【所有失败归因、分键告警与退避】")
    from pathlib import Path
    from types import SimpleNamespace
    from unittest.mock import patch
    root = _mkproj()
    try:
        log = Path(root) / "tick.log"
        cmd = "sprint-autopilot"
        def result(rc, text="", offset=0):
            log.write_text(text, encoding="utf-8")
            return S.do_tick_result(root, SimpleNamespace(command=cmd, rc=rc, tick_max="60",
                                    log=str(log), log_offset=offset), send_notify=False)
        with patch.object(S, "TICK_TIMEOUT_ALERT_AFTER", 3):
            vals = [result(17) for _ in range(6)]
            check("普通 rc17 连续累计，达阈只通知一次", [v[1]["streak"] for v in vals] == list(range(1, 7))
                  and [v[1]["notified"] for v in vals] == [False, False, True, False, False, False])
            check("达阈后的退避轮数指数增长", [v[1].get("skip_remaining") for v in vals] == [0, 0, 1, 2, 4, 8])
            check("非零失败不会写业务心跳", not Path(root, S.BASELINE_REL).exists())
            changed = result(1, "insufficient_quota: credit balance is too low")[1]
            check("切换原因保留总连续失败，但使用新告警键", changed["streak"] == 7
                  and changed.get("kind") == "loop-agent-quota" and changed["notified"])
            result(0)
            check("成功删除整个失败及退避状态", cmd not in json.loads(Path(root, S.TICK_TIMEOUT_STATE_REL).read_text()))
            cases = [(1, "insufficient_quota", "loop-agent-quota"),
                     (1, "额度不足", "loop-agent-quota"),
                     (1, "HTTP 429 Too Many Requests", "loop-agent-rate-limit"),
                     (1, "invalid_api_key: authentication failed", "loop-agent-auth"),
                     (1, "HTTP 401 Unauthorized", "loop-agent-auth"),
                     (127, "bash: missing_cli: command not found", "loop-agent-cli-missing"),
                     (126, "Permission denied", "loop-agent-failed"),
                     (124, "", "loop-tick-timeout"), (137, "", "loop-tick-timeout")]
            for rc, text, kind in cases:
                result(0)
                check(f"rc={rc} / {text or 'timeout'} 正确归因", result(rc, text)[1].get("kind") == kind)
            result(0)
            old = "HTTP 429 Too Many Requests\n"
            check("当前轮 offset 排除旧日志额度错误", result(17, old + "ordinary failure", len(old))[1].get("kind")
                  == "loop-agent-failed")
            result(0)
            vals = [result(code)[1] for code in (17, 18, 17, 18)]
            check("交替退出码仍累计总失败并按码去重", vals[2]["streak"] == 3 and vals[2]["notified"]
                  and vals[3]["notified"])
    finally:
        shutil.rmtree(root, ignore_errors=True)


def test_real_failure_backoff():
    print("【真实 wrapper 失败、跳轮与恢复】")
    from pathlib import Path
    root, home = _mkproj(), tempfile.mkdtemp()
    try:
        env = {"HOME": home, "AIDP_AGENT": "claude", "AIDP_TICK_TIMEOUT_ALERT_AFTER": "2",
               "AIDP_AGENT_EXEC": "printf x >> attempts; printf 'HTTP 429 Too Many Requests\\n'; exit 1"}
        vals = [_loop(root, ["--once", "sprint-autopilot"], env) for _ in range(3)]
        state = json.loads(Path(root, S.TICK_TIMEOUT_STATE_REL).read_text()).get("sprint-autopilot", {})
        check("两次失败后第三轮跳过且不计失败", [v.returncode for v in vals] == [1, 1, 0]
              and Path(root, "attempts").read_text() == "xx" and state.get("streak") == 2)
        check("429 正确进入持久告警", any(x.get("kind") == "loop-agent-rate-limit" for x in _alerts(root)))
        r = _loop(root, ["--once", "sprint-autopilot"], dict(env, AIDP_AGENT_EXEC="true"))
        check("退避结束成功清状态，不伪造心跳", r.returncode == 0
              and "sprint-autopilot" not in json.loads(Path(root, S.TICK_TIMEOUT_STATE_REL).read_text())
              and not Path(root, S.BASELINE_REL).exists())
        r = _loop(root, ["--once", "sprint-autopilot"], dict(env, AIDP_AGENT_EXEC="aidp_nonexistent_cli_987"))
        check("CLI 不存在的真实 rc127 进入归因", r.returncode == 127
              and any(x.get("kind") == "loop-agent-cli-missing" for x in _alerts(root)))
    finally:
        shutil.rmtree(root, ignore_errors=True)
        shutil.rmtree(home, ignore_errors=True)


def test_repeated_timeout_freezes_version():
    print("【B-06 连续硬超时无进展 → 冻结 stuck-phase】")
    root, home = _mkproj(), tempfile.mkdtemp()
    try:
        bl = os.path.join(root, "memory", ".sprint-autopilot-baseline.json")
        os.makedirs(os.path.dirname(bl), exist_ok=True)
        with open(bl, "w", encoding="utf-8") as fh:
            json.dump({"autopilot": {"target_version": "V1.0.0"}, "versions": {"V1.0.0": {}}}, fh)
        env = dict(os.environ, HOME=home, AIDP_FEISHU_WEBHOOK="")
        outs = []
        for _ in range(S.TICK_TIMEOUT_FREEZE_AFTER):
            r = subprocess.run([sys.executable, SCHED, "tick-result", "--root", root, "--command", "sprint-autopilot",
                                "--rc", "124", "--tick-max", "7200", "--json"], cwd=root, env=env,
                               capture_output=True, text=True, timeout=120)
            outs.append(json.loads(r.stdout or "{}"))
        node = json.load(open(bl, encoding="utf-8"))["versions"]["V1.0.0"]
        check("未到阈值次数前不冻结", not any(o.get("frozen") for o in outs[:-1]))
        check("连续超时达阈 → needs_human + freeze_reason=stuck-phase",
              node.get("needs_human") and node.get("freeze_reason") == "stuck-phase" and outs[-1].get("frozen") == "V1.0.0")
        # 仅准发布稳态（target_version 为空）下同样熔断
        shutil.rmtree(os.path.join(root, "memory", ".aidp"), ignore_errors=True)
        with open(bl, "w", encoding="utf-8") as fh:
            json.dump({"autopilot": {"target_version": "", "pre_release_version": "V0.9.0"},
                       "versions": {"V0.9.0": {}}}, fh)
        last = {}
        for _ in range(S.TICK_TIMEOUT_FREEZE_AFTER):
            r = subprocess.run([sys.executable, SCHED, "tick-result", "--root", root, "--command", "sprint-autopilot",
                                "--rc", "124", "--tick-max", "7200", "--json"], cwd=root, env=env,
                               capture_output=True, text=True, timeout=120)
            last = json.loads(r.stdout or "{}")
        node = json.load(open(bl, encoding="utf-8"))["versions"]["V0.9.0"]
        check("★ TARGET 空、只有准发布版时连续超时同样冻结（原先返回空串永不熔断）",
              node.get("needs_human") and last.get("frozen") == "V0.9.0")
    finally:
        shutil.rmtree(root, ignore_errors=True)
        shutil.rmtree(home, ignore_errors=True)


def test_tick_state_concurrency_and_notification():
    print("【真实 tick-result 并发计数、通知锁外与 tick-check 原子消费】")
    from pathlib import Path
    root, home = _mkproj(), tempfile.mkdtemp()
    try:
        Path(root, ".aidp", "scripts", "notify.py").write_text(
            "import fcntl,os\nfrom baseline_edit import lock_path\n"
            f"p=lock_path({str(Path(root, S.TICK_TIMEOUT_STATE_REL))!r})\n"
            "with open(p,'a') as fh:\n"
            " try:\n  fcntl.flock(fh,fcntl.LOCK_EX|fcntl.LOCK_NB)\n  free=True\n"
            " except BlockingIOError:\n  free=False\n"
            "with open('tick-notify','a') as fh: fh.write(str(free)+'\\n')\n")
        env = dict(os.environ, HOME=home, AIDP_TICK_TIMEOUT_ALERT_AFTER="2")
        base = [sys.executable, SCHED, "tick-result", "--root", root, "--rc", "17", "--json"]
        procs = [subprocess.Popen(base + ["--command", command], env=env, cwd=root,
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
                 for command in ("sprint-autopilot", "sprint-aiauto-test") for _ in range(6)]
        for p in procs:
            p.communicate(timeout=20)
        state = json.loads(Path(root, S.TICK_TIMEOUT_STATE_REL).read_text())
        check("开发测试各六次并发失败计数不丢失", all(state[c]["streak"] == 6 for c in state) and len(state) == 2)
        lines = Path(root, "tick-notify").read_text().splitlines()
        # 并发写状态可能短暂持锁；另跑单独案例严格验证通知阶段的锁释放。
        check("每条链路只发一次阈值通知", len(lines) == 2)
        _sched(["tick-result", "--command", "sprint-autopilot", "--rc", "0"], root, home)
        for _ in range(2):
            subprocess.run(base + ["--command", "sprint-autopilot"], cwd=root, env=env,
                           capture_output=True, text=True, timeout=20)
        check("单轮通知发送时状态锁已释放", Path(root, "tick-notify").read_text().splitlines()[-1] == "True")
        base = [sys.executable, SCHED, "tick-check", "--root", root, "--command", "sprint-autopilot", "--json"]
        procs = [subprocess.Popen(base, env=env, cwd=root, stdout=subprocess.PIPE,
                                 stderr=subprocess.PIPE, text=True) for _ in range(2)]
        vals = [json.loads(p.communicate(timeout=20)[0]) for p in procs]
        check("只有一个并发 tick-check 消费剩余退避轮", sorted(p.returncode for p in procs) == [0, 4]
              and sum(v["skip"] for v in vals) == 1 and all(v["streak"] == 2 for v in vals))
    finally:
        shutil.rmtree(root, ignore_errors=True)
        shutil.rmtree(home, ignore_errors=True)


def test_watchdog_env_concurrency_and_grace():
    print("【独立 watchdog 凭据、并发去重与超时宽限】")
    from pathlib import Path
    from types import SimpleNamespace
    from unittest.mock import patch
    root, home = _mkproj("scheduler:\n  tick_max_seconds: 7200\n"), tempfile.mkdtemp()
    try:
        now = datetime.now(timezone.utc)
        Path(root, S.BASELINE_REL).write_text(json.dumps({"aiauto_test_heartbeat_at": "2000-01-01T00:00:00Z"}))
        envfile = Path(home, ".config", "aidp", "env")
        envfile.parent.mkdir(parents=True)
        envfile.write_text("AIDP_TEST_SECRET='offline token'\nAIDP_TICK_MAX_SECONDS=10000\n"
                           f"MALICIOUS=$(touch {root}/executed)\ntouch {root}/executed\n")
        # 并发轮只证明去重与凭据；锁外发送另用独立轮验证，避免误把其它进程持锁当本进程持锁。
        Path(root, ".aidp", "scripts", "notify.py").write_text(
            "import os,fcntl,time\nfrom baseline_edit import lock_path\n"
            f"p=lock_path({str(Path(root, S.WATCHDOG_STATE_REL))!r})\n"
            "os.makedirs(os.path.dirname(p),exist_ok=True)\nwith open(p,'a') as fh:\n"
            " try:\n  fcntl.flock(fh,fcntl.LOCK_EX|fcntl.LOCK_NB)\n  free=True\n"
            " except BlockingIOError:\n  free=False\n"
            "with open('notify-proof','a') as fh:\n"
            " fh.write(str(os.environ.get('AIDP_TEST_SECRET')=='offline token')+' '+str(free)+'\\n')\n"
            "time.sleep(0.3)\n")
        env = dict(os.environ, HOME=home)
        procs = [subprocess.Popen([sys.executable, SCHED, "watchdog", "--root", root, "--json"],
                                 cwd=root, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
                 for _ in range(6)]
        outputs = [p.communicate(timeout=20) for p in procs]
        recs = [r for r in _alerts(root) if r.get("kind") == "loop-heartbeat-stale"]
        proof = Path(root, "notify-proof").read_text().splitlines()
        check("六个真实 watchdog 并发只写一次告警并只通知一次", len(recs) == 1 and len(proof) == 1
              and all(p.returncode == 3 for p in procs))
        check("并发轮通知获得 env 凭据", len(proof) == 1 and proof[0].split()[0] == "True")
        # 六个竞争者都已退出；此时若仍取不到锁，只可能是通知调用方没有释放。
        Path(root, S.WATCHDOG_STATE_REL).unlink()
        Path(root, "notify-proof").unlink()
        single = _sched(["watchdog", "--json"], root, home)
        check("独立通知获得 env 凭据，状态锁已释放", single.returncode == 3
              and Path(root, "notify-proof").read_text().splitlines() == ["True True"])
        check("env 内容从未执行，秘密不进输出", not Path(root, "executed").exists()
              and all("offline token" not in out + err for out, err in outputs))
        lock = Path(root, "memory", ".aidp", "locks", "loop-sprint-autopilot.lock")
        lock.parent.mkdir(parents=True, exist_ok=True)
        with patch.dict(os.environ, {"HOME": home, "AIDP_TICK_MAX_SECONDS": "9000"}):
            for age, expected in ((10001, "running"), (10180, "running"), (10181, "hung")):
                lock.write_text(json.dumps({"owner": "session", "started_at": now.timestamp() - age}))
                rep = S.heartbeat_report(root, now=now)["dev"]
                check(f"env 文件优先且 +180s 宽限：{age}s → {expected}", rep["state"] == expected
                      and rep["lock_hung_threshold_seconds"] == 10180)
        # 通知失败仍可见；不把失败伪装为发送成功。
        Path(root, S.WATCHDOG_STATE_REL).unlink()
        Path(root, ".aidp", "scripts", "notify.py").write_text("import sys\nsys.exit(9)\n")
        r = _sched(["watchdog", "--json"], root, home)
        check("通知失败持久留痕且 watchdog 仍报故障", r.returncode == 3
              and any(x.get("kind") == "loop-notify-failed" for x in _alerts(root)))
        # 本地台账写失败不能标记为已告警，下一轮应能重试。
        Path(root, S.WATCHDOG_STATE_REL).unlink()
        with patch.object(S, "_append_alert", return_value=None):
            S.do_watchdog(root, SimpleNamespace(scheduled=False), send_notify=False)
        _, res = S.do_watchdog(root, SimpleNamespace(scheduled=False), send_notify=False)
        check("台账失败不消费去重标记", "test" in res["alerted"])
        # wrapper 与 watchdog 同样安全加载，值按文本导出。
        lock.unlink()
        r = _loop(root, ["--once", "sprint-autopilot"],
                  {"HOME": home, "AIDP_AGENT": "claude", "AIDP_AGENT_EXEC": "test \"$AIDP_TEST_SECRET\" = 'offline token'"})
        check("wrapper 安全加载凭据但不执行 env 文件", r.returncode == 0 and not Path(root, "executed").exists())
    finally:
        shutil.rmtree(root, ignore_errors=True)
        shutil.rmtree(home, ignore_errors=True)


if __name__ == "__main__":
    test_installed_intervals()
    test_interval_precision_and_cron_limits()
    test_installation_state_edges()
    test_all_failures_and_backoff()
    test_real_failure_backoff()
    test_watchdog_env_concurrency_and_grace()
    test_tick_state_concurrency_and_notification()
    test_repeated_timeout_freezes_version()
    test_render()
    test_watchdog()
    test_watchdog_never_started()
    test_watchdog_manual_without_install()
    test_agent_loop()
    test_agent_loop_python_only_device()
    test_agent_loop_installed_layouts()
    test_agent_loop_timeout_and_lock()
    test_tick_result_and_lock_age()
    test_install_preflight()
    test_tick_flags_loop_evidence_and_mutex()
    test_session_reservation_lifecycle()
    test_fallback_lock_lifetime()
    test_cicd_retry_priority_and_poll()
    test_delegation_gap_signals()
    test_headless_autopilot_authorization()
    test_install_records_user_instruction()
    test_install_auto_renew_authorization()
    test_install_records_authorization_before_enabling_and_rolls_back()
    test_authorization_not_needed_with_existing_persistent_root()
    test_authorization_take()
    test_tick_check_headless_permission_deny()
    test_baseline_epoch()
    test_scheduler_defaults_single_source()
    test_self_check()
    test_scheduler_docs()
    print(f"\n{_passed} passed, {_failed} failed")
    sys.exit(1 if _failed else 0)
