#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""test_only_deploy_gate.py — `--skip-dev`（test-only）的部署前置门。

test-only 授权不含 deploy（execution_policy COMMAND_OPTION_REMOVALS），因此它**只能复用已有部署**，
绝不新部署。判据 = baseline `versions.{V}.last_deployed_at` 非空。

退出码：
  0 = 有已有部署，test-only 可复用（输出 deploy_reuse_of）
  3 = 无已有部署：**明确阻塞**，本 tick 不推进测试、不新部署；等待恢复路径：
      ① 用全流程（去掉 --skip-dev）完成一次部署后，下一 tick 自动复用；或
      ② 用户另行明确授权部署。
  2 = 脚本故障（baseline 不可读等），按故障处理，不当作阻塞放行。

用法：test_only_deploy_gate.py --version V [--baseline memory/.sprint-autopilot-baseline.json]
"""
import argparse
import json
import os
import sys


def check(baseline_path, version):
    try:
        with open(baseline_path, encoding="utf-8") as handle:
            data = json.load(handle)
    except FileNotFoundError:
        return 3, {"status": "BLOCKED", "reason": "baseline 不存在：从未部署过", "deploy_reuse_of": None,
                   "recovery": "用全流程（去掉 --skip-dev）完成一次部署后，下一 tick 自动复用；或用户另行明确授权部署"}
    except (OSError, ValueError) as exc:
        return 2, {"status": "ERROR", "reason": f"baseline 不可读：{exc}"}
    if not isinstance(data, dict):
        return 2, {"status": "ERROR", "reason": "baseline 结构非法"}
    versions = data.get("versions", {})
    if not isinstance(versions, dict):
        return 2, {"status": "ERROR", "reason": "baseline versions 结构非法"}
    node = versions.get(version, {})
    if not isinstance(node, dict):
        return 2, {"status": "ERROR", "reason": "baseline 版本条目结构非法"}
    deployed = node.get("last_deployed_at")
    if isinstance(deployed, str) and deployed:
        return 0, {"status": "REUSE", "deploy_reuse_of": deployed}
    return 3, {"status": "BLOCKED", "deploy_reuse_of": None,
               "reason": f"{version} 无已有部署（last_deployed_at 为空）：test-only 不新部署",
               "recovery": "用全流程（去掉 --skip-dev）完成一次部署后，下一 tick 自动复用；或用户另行明确授权部署"}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--version", required=True)
    ap.add_argument("--baseline", default="memory/.sprint-autopilot-baseline.json")
    args = ap.parse_args(argv)
    rc, out = check(args.baseline, args.version)
    print(json.dumps(out, ensure_ascii=False))
    return rc


if __name__ == "__main__":
    sys.exit(main())
