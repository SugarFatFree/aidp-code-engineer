#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""清理测试遗留的 /tmp 临时目录（只删无进程占用的测试残留）。

回归测试大量使用 `tempfile.mkdtemp()` / `H.TempRepo()`；被中断、超时或断言失败时
`__exit__` 不会执行，目录就留在 /tmp。本仓单次全量回归可留下上万个目录、数 GB 空间，
长期累积会拖慢 `mkdtemp`/`rmtree` 并吃满磁盘。

判据（缺一不可）：
  1. 只处理**测试前缀**：`/tmp/tmp*`（`mkdtemp` 默认）与 `/tmp/aidp-*`（本仓测试自建）。
  2. **任何仍被进程占用**（cwd 或打开的文件落在该目录下）一律跳过——绝不动正在用的目录。
  3. 处理只读文件产生的 permission-denied：先改属主可写再删。

用法（仓库根）：python3 .aidp/scripts/cleanup_tmp_test_leftovers.py [--dry-run] [--json]
  默认直接删除；`--dry-run` 只报告；`--json` 机器可读。
退出码：0 成功（无论是否删到东西）/ 2 用法错。
"""
from __future__ import annotations

import glob
import json
import os
import shutil
import stat
import sys

PREFIXES = ("/tmp/tmp", "/tmp/aidp-")


def _busy_paths() -> set[str]:
    """所有进程的 cwd 与打开的文件路径（尽力而为；读不到的跳过）。"""
    busy: set[str] = set()
    try:
        pids = [p for p in os.listdir("/proc") if p.isdigit()]
    except OSError:
        return busy
    for pid in pids:
        try:
            busy.add(os.readlink(f"/proc/{pid}/cwd"))
        except OSError:
            pass
        try:
            for fd in os.listdir(f"/proc/{pid}/fd"):
                try:
                    busy.add(os.readlink(f"/proc/{pid}/fd/{fd}"))
                except OSError:
                    pass
        except OSError:
            pass
    return busy


def _is_busy(path: str, busy: set[str]) -> bool:
    return any(item == path or item.startswith(path + "/") for item in busy)


def _force_rmtree(path: str) -> None:
    """先放开权限再删（测试可能留下 0o400 的只读 SKILL.md）。"""
    for root, dirs, files in os.walk(path):
        for name in dirs + files:
            target = os.path.join(root, name)
            try:
                os.chmod(target, 0o700 if name in dirs else 0o600)
            except OSError:
                pass
    def _onerror(func, target, _exc):
        try:
            os.chmod(target, stat.S_IWUSR | stat.S_IRUSR | stat.S_IXUSR)
            func(target)
        except OSError:
            pass
    shutil.rmtree(path, onerror=_onerror)


def scan(prefixes=PREFIXES) -> dict:
    busy = _busy_paths()
    candidates: list[str] = []
    for prefix in prefixes:
        candidates.extend(glob.glob(prefix + "*"))
    removable, busy_dirs = [], []
    for path in sorted(set(candidates)):
        if not os.path.isdir(path) or os.path.islink(path):
            continue
        (busy_dirs if _is_busy(path, busy) else removable).append(path)
    return {"removable": removable, "busy": busy_dirs}


def clean(prefixes=PREFIXES) -> dict:
    result = scan(prefixes)
    removed, failed = [], []
    for path in result["removable"]:
        try:
            _force_rmtree(path)
            removed.append(path)
        except OSError as exc:
            failed.append({"path": path, "error": str(exc)})
    return {"removed": removed, "failed": failed, "busy": result["busy"]}


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if "--help" in argv or "-h" in argv:
        print(__doc__)
        return 0
    dry_run = "--dry-run" in argv
    as_json = "--json" in argv
    unknown = [a for a in argv if a not in ("--dry-run", "--json")]
    if unknown:
        print(f"未知参数: {' '.join(unknown)}", file=sys.stderr)
        return 2

    if dry_run:
        result = scan()
        result["mode"] = "dry-run"
    else:
        result = clean()
        result["mode"] = "clean"

    if as_json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    verb = "可清理" if dry_run else "已清理"
    print(f"{verb} {len(result.get('removed', result.get('removable', [])))} 个测试临时目录"
          f"；仍被进程占用跳过 {len(result['busy'])} 个")
    for item in result.get("failed", [])[:5]:
        print(f"  清理失败: {item['path']}（{item['error']}）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
