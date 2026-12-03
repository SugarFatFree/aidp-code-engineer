#!/usr/bin/env python3
"""request-id-inject.py — UserPromptSubmit hook：为每条用户消息签发消息级 request_id。

背景：执行策略（`execution_policy.py::validate_source`）要求授权来源带「本轮用户请求标识」
`request_id`。宿主不把消息 ID 暴露给 Agent，Agent 只能拿会话 ID 充数——同一会话里后续消息再授权
就撞上「同 request_id 重放内容不一致」。本 hook 在用户每次提交消息时：

  1. 生成新的 request_id（`req-<UTC 时间>-<会话前 8 位>-<随机 6 位>`，每条消息一个）；
  2. 按会话落盘 `memory/.aidp/requests/<会话>.json`（本地、不入库；消费方 `execution_policy.current_request_id`
     仅读取与宿主注入的 `CLAUDE_CODE_SESSION_ID` 相符的那一份；取不到绑定则不读、不取别的会话，
     `entry_context.py` 的 `--authorization-source` 缺 request_id 时据此补齐——kind / text / command 一律不代填）；
  3. 向 stdout 输出一行上下文（Claude Code / Codex 的 UserPromptSubmit 把 stdout 作为附加上下文交给模型），
     让 Agent 在需要手写授权来源时直接引用，同一条消息内追加授权沿用同值。

宿主能力差异（如实标注）：
  · Claude Code：官方支持 UserPromptSubmit；hook 无法给 Bash 工具子进程设环境变量，所以 `AIDP_REQUEST_ID`
    环境变量不会自动出现在工具环境里——靠「落盘文件 + 上下文提示」两路传递；
  · Codex：UserPromptSubmit 随 hooks 特性提供，处理同上（需项目被信任才加载）；以所用版本官方文档为准；
  · DeepSeek Harness：UserPromptSubmit 契约未证实，不装配；该端须由调用方显式给出 request_id，
    取不到时授权仍按 UNAUTHORIZED 拒绝（本 hook 不放宽任何授权语义）。

永不阻断：任何异常都静默 exit 0，不影响用户提交；不读取、不记录 prompt 正文。
"""
import json
import os
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path

STATE_DIR_REL = ("memory", ".aidp", "requests")  # 每会话一份，消费方按宿主注入的本会话 id 读取


def _project_root(data):
    for key in ("CLAUDE_PROJECT_DIR", "CODEX_PROJECT_DIR", "DSH_PROJECT_DIR"):
        val = os.environ.get(key)
        if val and os.path.isdir(val):
            return Path(val).resolve()
    cwd = data.get("cwd") if isinstance(data, dict) else None
    base = cwd if isinstance(cwd, str) and os.path.isdir(cwd) else os.getcwd()
    try:
        result = subprocess.run(["git", "-C", base, "rev-parse", "--show-toplevel"],
                                capture_output=True, text=True, timeout=5)
        if result.returncode == 0 and result.stdout.strip():
            return Path(result.stdout.strip()).resolve()
    except Exception:
        pass
    return Path(base).resolve()


def make_request_id(session_id=""):
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    short = "".join(ch for ch in str(session_id) if ch.isalnum())[:8] or "nosess"
    return f"req-{stamp}-{short}-{uuid.uuid4().hex[:6]}"


def _write_state(root, record):
    """原子写：同目录临时文件 + rename；memory/ 不存在（非 AIDP 项目）则不建目录。
    按会话分文件（requests/<会话>.json）：没有会话 id 则无法绑定，不落盘。"""
    if not (root / "memory").is_dir():
        return False
    safe = "".join(ch for ch in record.get("session_id", "") if ch.isalnum() or ch in "-_")[:128]
    if not safe:
        return False
    target = root.joinpath(*STATE_DIR_REL, safe + ".json")
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(target.parent), prefix=".request-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(record, handle, ensure_ascii=False)
            handle.write("\n")
        os.replace(tmp, target)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    return True


def main():
    try:
        raw = sys.stdin.read()
        data = json.loads(raw) if raw.strip() else {}
        if not isinstance(data, dict):
            data = {}
        agent = "codex" if "--agent" in sys.argv and "codex" in sys.argv else "claude"
        session_id = str(data.get("session_id") or "")
        request_id = make_request_id(session_id)
        root = _project_root(data)
        record = {"request_id": request_id, "session_id": session_id, "agent": agent,
                  "issued_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
        if data.get("turn_id"):
            record["turn_id"] = str(data["turn_id"])
        if _write_state(root, record):
            sys.stdout.write(
                f"[AIDP] 本轮用户请求标识 AIDP_REQUEST_ID={request_id}；手写授权来源（--authorization-source）时 "
                "request_id 取此值，同一条用户消息内追加授权沿用同值（不要用会话 ID 代替）。\n")
    except Exception:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
