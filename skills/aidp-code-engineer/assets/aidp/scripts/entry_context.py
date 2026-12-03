#!/usr/bin/env python3
"""冻结日常任务/正式 Sprint 入口身份，给命令编排提供可执行路由门。

resolve 创建或继承上下文；route 只读给出阶段动作，--action 可作单动作门。
revise 显式扩展写集并提升 revision，使旧 scope/运行/审查证据失效。
check/complete 仅核验本任务已授权的静态/测试/审查证据，机器报告仅落运行目录。
普通入口默认 light；显式 Sprint 或 version/full/batch/autopilot 才是 formal。
此模块从不分配 Sprint、建分支或改 activeContext/progress/baseline。
校验和用于本地数据完整性，不是防恶意伪造签名。
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager, nullcontext
import fcntl
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import subprocess
import stat
from functools import lru_cache
import sys
import tempfile
import time
import uuid

_script_dir = str(Path(__file__).resolve().parent)
if _script_dir not in sys.path:
    sys.path.insert(0, _script_dir)
from aidp_paths import baseline, ensure_runtime_dir, runtime_dir
import execution_policy as policy

SCHEMA = 1
FORMAL_ENTRIES = frozenset(("version", "sprint-full", "sprint-batch", "sprint-autopilot"))
ENTRIES = frozenset(("sprint-dev", "start", "test", "bugfix", "close", "sprint-aiauto-test", "sprint-requirements",
                     "sprint-design", "sprint-plan", "sprint-selftest")) | FORMAL_ENTRIES
ALIASES = {"sprint-start": "start", "sprint-test": "test", "sprint-bugfix": "bugfix",
           "sprint-close": "close", "sprint-version": "version"}
LIGHT_ACTIONS = {
    "route": ("read-context",),
    "prepare": ("read-context",),
    "dev": ("read-context", "implement", "related-test"),
    "test": ("read-context", "related-test", "family-ledger"),
    "repair": ("read-context", "implement", "related-test", "review", "family-ledger"),
    "close": ("read-context", "related-test", "review", "family-ledger", "task-summary"),
}
LIGHT_FORBIDDEN = ("allocate-sprint", "create-contract", "start-sprint", "close-sprint",
                   "archive", "reset-active", "cascade")
FORMAL_ACTIONS = {
    "route": ("read-context", "formal-gates"),
    "prepare": ("read-context", "formal-gates", "create-contract", "start-sprint"),
    "dev": ("read-context", "formal-gates", "implement", "related-test"),
    "test": ("read-context", "formal-gates", "sprint-test", "family-ledger"),
    "repair": ("read-context", "formal-gates", "implement", "sprint-test", "review", "family-ledger"),
    "close": ("read-context", "formal-gates", "sprint-test", "review", "family-ledger",
              "close-sprint", "archive", "reset-active"),
}
IDENTITY_FIELDS = ("schema", "root", "mode", "task_id", "version", "since", "git_status",
                   "entry", "revision", "scope_revision", "authorization_revision", "write_set", "acceptance", "preexisting_dirty") + policy.POLICY_FIELDS


class ContextError(ValueError):
    """身份、路径或证据冲突；调用方必须停止当前动作。"""


def _digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"),
                                     ensure_ascii=True).encode("utf-8")).hexdigest()


def context_identity(ctx):
    """scope/run/review 共用的稳定全身份；生命周期字段不参与摘要。"""
    identity = {name: ctx[name] for name in IDENTITY_FIELDS}
    identity["initial_files_hash"] = _digest(ctx["initial_files"])
    identity["initial_gitlinks_hash"] = _digest(ctx.get("initial_gitlinks", {}))
    if ctx.get("initial_git_files"):
        identity["initial_git_files_hash"] = _digest(ctx["initial_git_files"])
    if "verification_inputs" in ctx:
        identity["verification_inputs"] = ctx["verification_inputs"]
    if "authorization_scope" in ctx:
        identity['authorization_scope'] = ctx['authorization_scope']
        identity['scope_history_hash'] = _digest(ctx.get('scope_history', []))
    if "build_id" in ctx:
        identity["build_id"] = ctx["build_id"]
    if "test_manifest" in ctx:
        identity["test_manifest"] = ctx["test_manifest"]
    if ctx["mode"] == "formal":
        identity["sprint"] = ctx["sprint"]
    if "parent_task_id" in ctx:
        identity["parent_task_id"] = ctx["parent_task_id"]
        identity["parent_identity_hash"] = ctx["parent_identity_hash"]
        if "inherit_action_limit" in ctx:
            identity["inherit_action_limit"] = ctx["inherit_action_limit"]
        if "parent_revision" in ctx:
            identity["parent_revision"] = ctx["parent_revision"]
            identity["child_key"] = ctx["child_key"]
    return identity


def evidence_identity(ctx):
    """实质任务范围身份；授权修订不等于代码变化，动作类型由证据自身和完成门验真。"""
    identity = context_identity(ctx)
    identity["revision"] = ctx["scope_revision"]
    for field in ("authorization_revision", "authorization_source", "execution_budget",
                  "allowed_actions", "verification_level", "parent_identity_hash", "inherit_action_limit",
                  "authorization_scope", "scope_history_hash"):
        identity.pop(field, None)
    return identity


def identity_hash(ctx):
    return _digest(context_identity(ctx))


def initial_file_hash(path):
    """与测试账本一致的内容/权限/链接摘要；初始已删除文件为 None。"""
    from test_ledger import file_hash
    path = Path(path)
    if not path.exists() and not path.is_symlink():
        return None
    return file_hash(path)


@lru_cache(maxsize=4096)
def _committed_file_hash(root, repo, revision, relative, mode):
    result = _git(Path(root) / repo, "show", revision + ":" + relative)
    if result.returncode:
        raise ContextError("UNVERIFIED：任务起点文件内容不可读取：" + relative)
    return _digest({"sha256": hashlib.sha256(result.stdout).hexdigest(), "mode": mode, "link": None})


def initial_hash(root, ctx, relative):
    """只在实际验证候选文件时读取冻结 Git 内容，干净全仓不在 resolve 时 hash。"""
    lazy = ctx.get("initial_git_files", {}).get(relative)
    if lazy is None:
        return ctx["initial_files"].get(relative)
    return _committed_file_hash(str(Path(root).resolve()), lazy["repo"], lazy["revision"], lazy["path"], lazy["mode"])


def _root(value):
    root = Path(value).resolve()
    if not root.is_dir():
        raise ContextError("root 必须是现存目录")
    return root


def _safe_inside(root, path):
    """拒绝词法逃逸及符号链接；运行状态不能借链接写到另一项目。"""
    try:
        rel = path.relative_to(root)
    except ValueError as exc:
        raise ContextError("路径必须位于当前 root 内") from exc
    if ".." in rel.parts:
        raise ContextError("路径不能包含 ..")
    cursor = root
    for part in rel.parts:
        cursor = cursor / part
        if cursor.is_symlink():
            raise ContextError(f"上下文/写集路径不能经过符号链接：{cursor}")
    return path


def _context_base(root):
    return _safe_inside(root, Path(runtime_dir(root)) / "entry-contexts")


def _context_path(root, task_id):
    return _safe_inside(root, _context_base(root) / task_id / "context.json")


def _relative_path(root, value):
    if not isinstance(value, str) or not value or "\\" in value:
        raise ContextError("写集必须是非空项目相对路径")
    path = PurePosixPath(value)
    if path.is_absolute() or ".." in path.parts or path.as_posix() == "." or ".git" in path.parts:
        raise ContextError(f"非法项目相对路径：{value}")
    normalized = path.as_posix()
    target = _safe_inside(root, root / normalized)
    runtime = Path(runtime_dir(root))
    if target == runtime or runtime in target.parents:
        raise ContextError("写集不能包含运行时状态目录")
    return normalized


def _write_set(root, paths):
    return sorted({_relative_path(root, path) for path in (paths or ())})


def _paths_subset(paths, allowed):
    return all(any(path == base or path.startswith(base + '/') for base in allowed) for path in paths)


def _write_set_advice(root, ctx):
    """仅使用目录元数据/已有快照提示范围成本，不扫描正文、不更改授权。"""
    advice = []
    for path in ctx['write_set']:
        count = sum(name.startswith(path + '/') for name in ctx['initial_files'])
        if (root / path).is_dir() or count or path in ('code', 'src', 'tests', 'docs'):
            advice.append({'path': path, 'reason': f'目录写集覆盖子树（初始快照内 {count} 个文件）',
                'suggestion': '建议在用户需求内声明具体文件或最小模块；可先保留目录定位，再由主流程细化。此提示不拒绝也不改变授权。'})
    return advice


def _acceptance(values):
    if not isinstance(values, (list, tuple)) or any(not isinstance(v, str) or not v.strip() for v in values):
        raise ContextError("acceptance 必须是非空文本数组（可以无条目）")
    return list(dict.fromkeys(v.strip() for v in values))


def _entry(value):
    value = ALIASES.get(value, value)
    if value not in ENTRIES:
        raise ContextError(f"未知入口：{value}")
    return value


def _validate(root, ctx):
    if not isinstance(ctx, dict) or ctx.get("schema") != SCHEMA:
        raise ContextError("上下文 schema 无效")
    if ctx.get("root") != str(root) or ctx.get("mode") not in ("light", "formal"):
        raise ContextError("上下文 root/mode 与当前请求不符")
    try:
        if str(uuid.UUID(ctx["task_id"])) != ctx["task_id"]:
            raise ValueError("noncanonical UUID")
    except (KeyError, ValueError, TypeError, AttributeError) as exc:
        raise ContextError("上下文 task_id 必须为规范 UUID") from exc
    if not re.fullmatch(r"V[0-9][A-Za-z0-9._-]*", str(ctx.get("version", ""))):
        raise ContextError("上下文 version 必须以 V 和数字开头")
    if ctx["mode"] == "light" and "sprint" in ctx:
        raise ContextError("light 上下文不能带 Sprint 身份")
    if ctx["mode"] == "formal" and ("sprint" not in ctx or
            (ctx["sprint"] is not None and not re.fullmatch(r"[0-9]{3,}", str(ctx["sprint"])) )):
        raise ContextError("formal sprint 必须为 NNN 或 null（尚未由原流程分配）")
    if ctx.get("git_status") not in ("supported", "unsupported"):
        raise ContextError("缺少明确的 Git 支持状态")
    if ctx["git_status"] == "supported":
        if not isinstance(ctx.get("since"), str) or not re.fullmatch(r"(?:[0-9a-f]{40}|[0-9a-f]{64})", ctx["since"]):
            raise ContextError("since 必须为任务起点完整 commit SHA")
    elif ctx.get("since") is not None:
        raise ContextError("无 Git 起点时 since 必须为 null")
    if any(type(ctx.get(key)) is not int or ctx[key] < 1 for key in ("revision", "scope_revision", "authorization_revision")):
        raise ContextError("revision 必须为正整数")
    if _entry(ctx.get("entry")) != ctx["entry"]:
        raise ContextError("上下文入口必须规范化")
    if ctx["mode"] == "light" and ctx["entry"] in FORMAL_ENTRIES:
        raise ContextError("正式入口不能伪装为轻量上下文")
    if not isinstance(ctx.get("write_set"), list) or _write_set(root, ctx["write_set"]) != ctx["write_set"]:
        raise ContextError("上下文 write_set 非规范路径列表")
    if 'authorization_scope' in ctx:
        authorized = ctx['authorization_scope']
        if (not isinstance(authorized, list) or _write_set(root, authorized) != authorized
                or not isinstance(ctx.get('scope_history', []), list)):
            raise ContextError('授权范围/细化历史格式无效')
    if "verification_inputs" in ctx:
        selected = ctx["verification_inputs"]
        if (not isinstance(selected, list) or not selected or _write_set(root, selected) != selected
                or not all(any(path == allowed or path.startswith(allowed + "/")
                               for allowed in ctx["write_set"]) for path in selected)):
            raise ContextError("verification_inputs 必须是授权 write_set 内的非空规范路径列表")
    if _acceptance(ctx.get("acceptance")) != ctx["acceptance"]:
        raise ContextError("上下文 acceptance 非规范文本列表")
    files = ctx.get("initial_files")
    dirty = ctx.get("preexisting_dirty")
    if not isinstance(files, dict) or not isinstance(dirty, list) or any(not isinstance(p, str) for p in dirty):
        raise ContextError("上下文缺少初始工作树快照")
    # 初始快照只是已冻结的历史路径，不重新要求文件存在或链接仍维持原状。
    for path, digest in files.items():
        rel = PurePosixPath(path)
        if (not path or rel.is_absolute() or ".." in rel.parts or ".git" in rel.parts
                or (digest is not None and not re.fullmatch(r"[0-9a-f]{64}", str(digest)))):
            raise ContextError("初始工作树快照包含非法路径或摘要")
    if dirty != sorted(set(dirty)) or any(p not in files for p in dirty):
        raise ContextError("preexisting_dirty 必须是初始快照中的规范路径列表")
    lazy = ctx.get("initial_git_files", {})
    if not isinstance(lazy, dict):
        raise ContextError("延迟 Git 基线必须为映射")
    for path, item in lazy.items():
        if (path not in files or files[path] is not None or not isinstance(item, dict) or
                set(item) not in ({"repo", "revision", "path", "mode"}, {"repo", "revision", "path", "mode", "token"}) or
                not isinstance(item["mode"], int) or not 0 <= item["mode"] <= 0o7777 or
                not re.fullmatch(r"(?:[0-9a-f]{40}|[0-9a-f]{64})", str(item["revision"]))):
            raise ContextError("延迟 Git 基线格式无效")
        for name in (item["repo"], item["path"]):
            if not isinstance(name, str) or PurePosixPath(name).is_absolute() or ".." in PurePosixPath(name).parts or ".git" in PurePosixPath(name).parts:
                raise ContextError("延迟 Git 基线路径非法")
    gitlinks = ctx.get("initial_gitlinks", {})
    if not isinstance(gitlinks, dict):
        raise ContextError("initial_gitlinks 必须为子模块 pin 字典")
    for path, pins in gitlinks.items():
        rel = PurePosixPath(path)
        if (not path or rel.is_absolute() or ".." in rel.parts or ".git" in rel.parts
                or not isinstance(pins, dict) or set(pins) != {"index", "committed", "head"}
                or pins["head"] is None or any(value is not None and not re.fullmatch(
                    r"(?:[0-9a-f]{40}|[0-9a-f]{64})", str(value)) for value in pins.values())):
            raise ContextError("子模块初始 pin 快照格式无效")
    if "parent_task_id" in ctx:
        try:
            valid_parent = str(uuid.UUID(ctx["parent_task_id"])) == ctx["parent_task_id"]
        except (TypeError, ValueError, AttributeError):
            valid_parent = False
        if (not valid_parent or ctx["parent_task_id"] == ctx["task_id"]
                or not re.fullmatch(r"[0-9a-f]{64}", str(ctx.get("parent_identity_hash", "")))):
            raise ContextError("子任务的父身份无效")
        if ctx['mode'] == 'light' and (
                type(ctx.get('parent_revision')) is not int or ctx['parent_revision'] < 1
                or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._-]{0,127}', str(ctx.get('child_key', '')))
                or not ctx['write_set'] or 'authorization_scope' in ctx
                or not set(ctx.get('allowed_actions', [])) <= {'implement', 'static', 'related-test'}):
            raise ContextError('light 子任务必须保留父 revision、受限写集与动作')
    elif "parent_identity_hash" in ctx:
        raise ContextError("parent_identity_hash 缺少 parent_task_id")
    if ctx.get("status") not in ("active", "completed"):
        raise ContextError("未知任务生命周期状态")
    if any(field not in ctx for field in policy.POLICY_FIELDS):
        raise ContextError("旧上下文缺少执行策略；不能从旧 template/formal 自动恢复重型授权")
    policy.validate_policy(ctx)
    if "parent_task_id" not in ctx:
        for source in ctx["authorization_source"]:
            _check_source_version(source, ctx["version"])
    if ctx.get("identity_hash") != identity_hash(ctx):
        raise ContextError("冻结身份已变化；写集扩展必须显式 revise")
    if ctx.get("checksum") != _digest({k: v for k, v in ctx.items() if k != "checksum"}):
        raise ContextError("上下文 checksum 不匹配")
    return ctx


def _migrate_legacy_context(root, source, ctx):
    """验旧签名后原位降权迁移，保留 task_id/起点/原 Sprint，不重放旧模板动作。"""
    if not isinstance(ctx, dict) or "scope_revision" in ctx:
        return ctx
    try:
        task_id = str(uuid.UUID(ctx["task_id"]))
    except (KeyError, ValueError, TypeError) as exc:
        raise ContextError("旧上下文 task_id 无效") from exc
    if ctx.get("root") != str(root) or source != _context_path(root, task_id):
        raise ContextError("旧上下文不在当前任务唯一位置")
    lock = _safe_inside(root, source.with_name("context.lock"))
    with lock.open("a+b") as stream:
        fcntl.flock(stream.fileno(), fcntl.LOCK_EX)
        try:
            ctx = json.loads(source.read_text(encoding="utf-8"))
            if "scope_revision" in ctx:
                return ctx
            if ctx.get("checksum") != _digest({key: value for key, value in ctx.items() if key != "checksum"}):
                raise ContextError("旧上下文 checksum 不匹配")
            legacy_fields = [name for name in IDENTITY_FIELDS
                             if name not in (*policy.POLICY_FIELDS, "scope_revision", "authorization_revision")]
            old_identity = {name: ctx[name] for name in legacy_fields}
            old_identity["initial_files_hash"] = _digest(ctx["initial_files"])
            old_identity["initial_gitlinks_hash"] = _digest(ctx.get("initial_gitlinks", {}))
            if ctx["mode"] == "formal":
                old_identity["sprint"] = ctx["sprint"]
            if "parent_task_id" in ctx:
                old_identity.update(parent_task_id=ctx["parent_task_id"], parent_identity_hash=ctx["parent_identity_hash"])
            if all(field in ctx for field in policy.POLICY_FIELDS):
                old_identity.update({field: ctx[field] for field in policy.POLICY_FIELDS})
            if ctx.get("identity_hash") != _digest(old_identity):
                raise ContextError("旧上下文冻结身份不匹配")
            if not all(field in ctx for field in policy.POLICY_FIELDS):
                ctx.update(task_scope={"kind": "development", "paths": list(ctx["write_set"]),
                                       "acceptance": list(ctx["acceptance"])},
                           allowed_actions=sorted(policy.BASE_ACTIONS), verification_level="static",
                           authorization_source=[], execution_budget=dict(policy.DEFAULT_BUDGET))
                ctx["legacy_policy_migration"] = "旧模板无用户授权来源；仅保留实现与静态检查，重型项 NOT_REQUESTED"
            ctx["scope_revision"] = ctx["revision"]
            ctx["authorization_revision"] = 1
            ctx["revision"] += 1
            ctx["status"] = "active"
            ctx.pop("completed_at", None)
            _save(root, ctx)
            return ctx
        finally:
            fcntl.flock(stream.fileno(), fcntl.LOCK_UN)


def load_context(root, path, *, migrate=True):
    """读取并校验唯一位置的上下文；不从 activeContext/计划推断身份。"""
    root = _root(root)
    source = Path(path)
    if not source.is_absolute():
        source = root / source
    _safe_inside(root, source)
    try:
        ctx = json.loads(source.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ContextError(f"无法读取 execution-context：{exc}") from exc
    if migrate:
        ctx = _migrate_legacy_context(root, source, ctx)
    _validate(root, ctx)
    if source != _context_path(root, ctx["task_id"]):
        raise ContextError("execution-context 必须位于本任务运行目录的 context.json")
    if ctx['mode'] == 'light' and 'parent_task_id' in ctx:
        parent_path = _context_path(root, ctx['parent_task_id'])
        _safe_inside(root, parent_path)
        try:
            parent = json.loads(parent_path.read_text(encoding='utf-8'))
        except (OSError, ValueError) as exc:
            raise ContextError('light 子任务缺少有效父上下文') from exc
        _validate(root, parent)
        if (parent['task_id'] != ctx['parent_task_id'] or parent['mode'] != 'light'
                or 'parent_task_id' in parent or parent['status'] != 'active'
                or parent['revision'] != ctx['parent_revision']
                or identity_hash(parent) != ctx['parent_identity_hash']
                or not _paths_subset(ctx['write_set'], parent['write_set'])
                or not set(ctx['allowed_actions']) <= set(parent['allowed_actions'])
                or ctx['execution_budget'] != parent['execution_budget']):
            raise ContextError('light 子任务的父 revision/授权/写集已失效；由主流程重新判定派发')
    return ctx


def validate_context(root, ctx):
    """Python API 同样验真，并拒绝被 revise 替换的旧内存身份。"""
    root = _root(root)
    _validate(root, ctx)
    current = load_context(root, _context_path(root, ctx["task_id"]))
    if context_identity(current) != context_identity(ctx):
        raise ContextError("内存 execution-context 已过期，请读取当前 revision")
    return current


def _atomic_json(root, path, data):
    _safe_inside(root, path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                         prefix=".entry-", delete=False) as stream:
            temporary = Path(stream.name)
            json.dump(data, stream, ensure_ascii=False, sort_keys=True, indent=2)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if temporary and temporary.exists():
            temporary.unlink()


def _save(root, ctx):
    ctx["identity_hash"] = identity_hash(ctx)
    ctx["checksum"] = _digest({k: v for k, v in ctx.items() if k != "checksum"})
    _validate(root, ctx)
    _atomic_json(root, _context_path(root, ctx["task_id"]), ctx)


@contextmanager
def _task_lock(root, path):
    ctx = load_context(root, path)
    lock_path = _context_path(root, ctx["task_id"]).with_name("context.lock")
    _safe_inside(root, lock_path)
    with lock_path.open("a+b") as stream:
        fcntl.flock(stream.fileno(), fcntl.LOCK_EX)
        try:
            yield load_context(root, path)
        finally:
            fcntl.flock(stream.fileno(), fcntl.LOCK_UN)


def _git(root, *args):
    return subprocess.run(["git", "-C", str(root), *args], capture_output=True, timeout=30)


def git_worktree_inventory(root, max_files=None):
    """统一发现主仓/递归子模块，保留既有入口快照返回形状。"""
    from project_inventory import git_worktree_inventory as inventory, InventoryError
    try:
        return inventory(_root(root), max_files=max_files)
    except InventoryError as exc:
        if getattr(exc, "status", None) == "BUDGET_EXCEEDED":
            raise policy.PolicyError("BUDGET_EXCEEDED", str(exc)) from exc
        raise ContextError(str(exc)) from exc


def snapshot_worktree(root, max_files=None):
    """当前 Git 工作树的逐文件指纹，供入口及轻量范围共用（递归子模块）。"""
    root = _root(root)
    inventory = git_worktree_inventory(root, max_files=max_files)
    return {"files": {rel: initial_file_hash(root / rel) for rel in inventory["files"]},
            "gitlinks": inventory["gitlinks"], "dirty": inventory["preexisting_dirty"]}


def _initial_snapshot(root, since, max_files=None, write_set=()):
    from project_inventory import generated_excluded, installed_skill_package
    def excluded(relative):
        return generated_excluded(relative) and not any(relative == declared or
            (generated_excluded(declared) and relative.startswith(declared + '/')) for declared in write_set)
    try:
        probe = _git(root, "rev-parse", "--show-toplevel")
    except FileNotFoundError:
        probe = None
    git = probe is not None and probe.returncode == 0
    if not git and os.path.lexists(root / ".git"):
        raise ContextError("存在 .git 但不能读取；拒绝当作无 Git")
    if git and Path(os.fsdecode(probe.stdout).strip()).resolve() != root:
        raise ContextError("root 必须是 Git 工作树根目录")
    names, dirty = set(), set()
    start = None
    if git:
        head = _git(root, "rev-parse", "--verify", "HEAD^{commit}")
        if head.returncode == 0:
            start = head.stdout.decode().strip()
        if since is not None:
            if not re.fullmatch(r"(?:[0-9a-f]{40}|[0-9a-f]{64})", since):
                raise ContextError("--since 必须是完整 commit SHA，不接受 HEAD 或短引用")
            checked = _git(root, "rev-parse", "--verify", since + "^{commit}")
            if checked.returncode or checked.stdout.decode().strip() != since:
                raise ContextError("--since 不是当前仓库可读取的 commit")
            start = since
        inventory = git_worktree_inventory(root)  # 元数据枚举不等同于内容扫描。
        files, lazy = {}, {}
        dirty = set(inventory["preexisting_dirty"])
        repositories = sorted(inventory["repositories"], key=len, reverse=True)
        frozen_head = head.stdout.decode().strip() if head.returncode == 0 else None
        materialized = 0
        from project_inventory import fingerprint_token, fingerprint_metadata
        metadata = fingerprint_metadata() or {}
        for relative in inventory["files"]:
            if excluded(relative):
                dirty.discard(relative)
                continue
            path = root / relative
            selected = any(relative == value or relative.startswith(value.rstrip("/") + "/") for value in write_set)
            package = installed_skill_package(root, relative)
            if package and not any(value == package or value.startswith(package + '/') for value in write_set):
                selected = False  # 宽授权不物化未改安装包，Git历史仍保留删除/显式激活基线。
            if selected or relative in dirty or path.is_symlink() or not path.exists() or frozen_head is None:
                materialized += 1
                if max_files is not None and materialized > max_files:
                    raise policy.PolicyError("BUDGET_EXCEEDED", "任务写集/既有脏文件超过内容扫描预算")
                files[relative] = initial_file_hash(path)
                continue
            repo = next((name for name in repositories if name != "." and relative.startswith(name + "/")), ".")
            revision = inventory["gitlinks"][repo]["head"] if repo != "." else frozen_head
            local = relative[len(repo) + 1:] if repo != "." else relative
            lazy[relative] = {"repo": repo, "revision": revision, "path": local,
                              "mode": stat.S_IMODE(path.stat().st_mode)}
            if package:
                lazy[relative]['token'] = fingerprint_token(path, metadata=metadata)
            files[relative] = None
        return start, "supported" if start else "unsupported", files, sorted(dirty), inventory["gitlinks"], lazy
    else:
        if since is not None:
            raise ContextError("无 Git 仓库不能声明 --since")
        def onerror(exc):
            raise exc
        for parent, dirs, files in os.walk(root, followlinks=False, onerror=onerror):
            base = Path(parent)
            dirs[:] = [d for d in dirs if d != ".git" and base / d != Path(runtime_dir(root))
                       and (not excluded((base / d).relative_to(root).as_posix()) or
                            any(p.startswith((base / d).relative_to(root).as_posix() + "/") for p in write_set))]
            for name in [*files, *(d for d in dirs if (base / d).is_symlink())]:
                relative = (base / name).relative_to(root).as_posix()
                if excluded(relative):
                    continue
                names.add(relative)
                if max_files is not None and len(names) > max_files:
                    raise policy.PolicyError("BUDGET_EXCEEDED", "初始文件清单超过扫描预算")
        dirty.update(names)
    runtime = Path(runtime_dir(root))
    snapshot = {}
    for name in sorted(names):
        path = root / name
        if path == runtime or runtime in path.parents or ".git" in PurePosixPath(name).parts:
            continue
        snapshot[name] = initial_file_hash(path)
    return start, "unsupported", snapshot, sorted(dirty & snapshot.keys()), {}, {}


def _result(root, ctx):
    return {"execution_context": str(_context_path(root, ctx["task_id"])),
            "mode": ctx["mode"], "route": ctx["mode"], "task_id": ctx["task_id"],
            "identity_hash": identity_hash(ctx), "revision": ctx["revision"],
            "since": ctx["since"], "identity": evidence_identity(ctx),
            "authorization_identity": context_identity(ctx),
            **{field: ctx[field] for field in policy.POLICY_FIELDS},
            "budget_policy": policy.budget_summary(ctx),
            "write_set_advice": _write_set_advice(root, ctx),
            "snapshot_cost": {"metadata_files": len(ctx["initial_files"]),
                              "hashed_files": len(ctx["initial_files"]) - len(ctx.get("initial_git_files", {}))}}


def _inherit(ctx, entry, version=None, sprint=None, since=None, write_set=None, acceptance=None):
    if ctx["mode"] == "light" and (entry in FORMAL_ENTRIES or sprint is not None):
        raise ContextError("继承 light 与正式入口/Sprint 冲突；不能自动升级或另分配身份")
    for key, requested in (("version", version), ("sprint", sprint), ("since", since)):
        if requested is not None and requested != ctx.get(key):
            raise ContextError(f"续跑不得改写冻结 {key}")
    root = Path(ctx["root"])
    if write_set is not None and _write_set(root, write_set) != ctx["write_set"]:
        raise ContextError("续跑扩展 write_set 必须显式 revise")
    if acceptance is not None and _acceptance(acceptance) != ctx["acceptance"]:
        raise ContextError("续跑不得替换验收目标")


def resolve_context(root, entry, version=None, sprint=None, execution_context=None,
                    since=None, write_set=None, acceptance=None, *, additional_grants=None,
                    authorization_source=None, execution_budget=None, task_scope=None, _task_id=None):
    root, entry = _root(root), _entry(entry)
    if execution_context:
        if additional_grants or authorization_source or execution_budget is not None or task_scope is not None:
            raise ContextError("子入口只能继承；后续用户授权必须显式 revise，不能借切换入口升权")
        ctx = load_context(root, execution_context)
        _inherit(ctx, entry, version, sprint, since, write_set, acceptance)
    else:
        if not version or not re.fullmatch(r"V[0-9][A-Za-z0-9._-]*", version):
            raise ContextError("新任务必须提供 --version V...")
        if sprint is not None and not re.fullmatch(r"[0-9]{3,}", sprint):
            raise ContextError("--sprint 必须是 NNN 格式")
        task_id = str(uuid.UUID(_task_id)) if _task_id is not None else str(uuid.uuid4())
        if _context_path(root, task_id).exists():
            raise ContextError("任务位置已存在；只能继承或显式 revise，不能覆盖重置预算")
        if authorization_source:
            _check_source_version(authorization_source, version)
        paths, criteria = _write_set(root, write_set), _acceptance(acceptance or [])
        _context_base(root)  # 在任何目录创建之前检查运行目录没有链接逃逸。
        execution = policy.policy_fields(root, paths, criteria, additional_grants=additional_grants,
            authorization_source=authorization_source, execution_budget=execution_budget, task_scope=task_scope, entry_name=entry)
        if authorization_source and authorization_source.get("kind") in ("explicit-command", "project-policy") and authorization_source.get("command"):
            if _entry(authorization_source["command"].lstrip("/")) != entry:
                raise ContextError("显式命令来源与入口不一致")
        # 初始化快照只在 scanned_files 是硬限（用户显式写入/autopilot）时设上限；软限只预警，不能在建任务时就中止。
        init_cap = (execution["execution_budget"]["scanned_files"]
                    if "scanned_files" in policy.hard_resources(execution) else None)
        start, support, files, dirty, gitlinks, lazy = _initial_snapshot(
            root, since, max_files=init_cap, write_set=paths)
        explicit_aiauto = bool(authorization_source and authorization_source.get("kind") in ("explicit-command", "project-policy")
                               and authorization_source.get("command", "").lstrip("/") == "sprint-aiauto-test")
        ctx = {"schema": SCHEMA, "root": str(root), "entry": entry,
               "mode": "formal" if entry in FORMAL_ENTRIES or sprint is not None or explicit_aiauto else "light",
               "task_id": task_id, "version": version, "since": start, "git_status": support,
               "revision": 1, "scope_revision": 1, "authorization_revision": 1,
               "write_set": paths, "acceptance": criteria,
               "initial_files": files, "preexisting_dirty": dirty, "initial_gitlinks": gitlinks,
               "initial_git_files": lazy,
               "created_at": time.time(), "status": "active", **execution}
        if ctx["mode"] == "formal":
            ctx["sprint"] = sprint
        ensure_runtime_dir(root)
        _save(root, ctx)
        policy.reserve_budget(root, ctx, "scanned_files", len(files) - len(lazy))
    return dict(_result(root, ctx), context=ctx)


def _check_source_version(source, version):
    """公开 --target 两种写法都是权限范围，不能把固定目标复制成另一版本授权。"""
    if source.get("command", "").lstrip("/") not in ("sprint-autopilot", "sprint-aiauto-test"):
        return
    options = source.get("options", [])
    if not isinstance(options, list) or any(not isinstance(option, str) for option in options):
        raise policy.PolicyError("UNAUTHORIZED", "命令 options 必须是原始选项数组")
    targets = []
    for index, option in enumerate(options):
        if option == "--target":
            if index + 1 >= len(options) or options[index + 1].startswith("--"):
                raise policy.PolicyError("UNAUTHORIZED", "来源 --target 缺少真实目标版本")
            targets.append(options[index + 1])
        elif option.startswith("--target="):
            targets.append(option.split("=", 1)[1])
    if targets and (len(set(targets)) != 1 or targets[0] != version):
        raise policy.PolicyError("UNAUTHORIZED", "来源明确限定的 --target 与目标版本不一致")


def _pipeline_source(ctx, entry, persistent=False):
    if ctx["mode"] != "formal" or ctx["entry"] != entry or "parent_task_id" in ctx:
        raise policy.PolicyError("UNAUTHORIZED", "持续执行必须来自对应命令的真实 formal 根")
    for source in reversed(ctx["authorization_source"]):
        if source.get("command", "").lstrip("/") != entry:
            continue
        if source["kind"] not in ("explicit-command", "project-policy"):
            continue
        policy.validate_source(source)
        _check_source_version(source, ctx["version"])
        if persistent and source["kind"] == "explicit-command" and source.get("persistent") is not True:
            continue
        return json.loads(json.dumps(source))
    raise policy.PolicyError("UNAUTHORIZED", "没有可持续执行的真实命令/明确已选策略来源；旧模板不能授权")


def _resolve_pipeline_root(root, version, entry, execution_context=None, authorization_source=None, existing_only=False):
    """沿用既有版本指针及确定性 context 位置；只在真实新版本边界建立新根。"""
    from aidp_config import read_execution_policy
    root = _root(root)
    if not re.fullmatch(r"V[0-9][A-Za-z0-9._-]*", str(version)):
        raise ContextError("持续执行根必须指定真实版本 V...")
    if existing_only and authorization_source is not None:
        raise policy.PolicyError("UNAUTHORIZED", "existing-only 不接受新来源或授权修订")
    source = policy.validate_source(authorization_source) if authorization_source is not None else None
    if source is not None and (source["kind"] not in ("explicit-command", "project-policy") or
                               source.get("command", "").lstrip("/") != entry):
        raise policy.PolicyError("UNAUTHORIZED", "当前来源没有请求对应持续命令")
    if source:
        _check_source_version(source, version)
    incoming = load_context(root, execution_context, migrate=not existing_only) if execution_context else None
    if incoming and (incoming["mode"] != "formal" or incoming["entry"] != entry or "parent_task_id" in incoming):
        raise policy.PolicyError("UNAUTHORIZED", "传入的外层上下文不是对应命令根，不能丢弃它改借宽缓存授权")
    root_id = str(uuid.uuid5(uuid.NAMESPACE_URL, str(root) + ":" + entry + ":" + version))
    canonical = _context_path(root, root_id)
    base = _context_base(root)
    if not existing_only:
        ensure_runtime_dir(root)
        base.mkdir(parents=True, exist_ok=True)
    lock_path = _safe_inside(root, base / "pipeline-roots.lock")
    with (nullcontext(None) if existing_only else lock_path.open("a+b")) as stream:
        if stream is not None:
            fcntl.flock(stream.fileno(), fcntl.LOCK_EX)
        try:
            candidates = []
            if incoming and incoming["version"] == version:
                candidates.append((_context_path(root, incoming["task_id"]), True))
            baseline = root / "memory/.sprint-autopilot-baseline.json"
            record = {}
            if baseline.exists():
                _safe_inside(root, baseline)
                data = json.loads(baseline.read_text(encoding="utf-8"))
                record = data.get("versions", {}).get(version, {})
                if not isinstance(record, dict):
                    raise ContextError("版本根索引必须是映射")
                key = "autopilot_root_context" if entry == "sprint-autopilot" else "aiauto_execution_context"
                if record.get(key):
                    candidates.append((record[key], True))
            if canonical.exists():
                candidates.append((canonical, True))
            if entry == "sprint-autopilot" and record.get("execution_context"):
                candidates.append((record["execution_context"], False))
            seen = set()
            for candidate, strict in candidates:
                path = str(candidate)
                if path in seen:
                    continue
                seen.add(path)
                current = load_context(root, path, migrate=not existing_only)
                if (current["version"] != version or current["entry"] != entry or
                        current["mode"] != "formal" or "parent_task_id" in current):
                    if strict:
                        raise policy.PolicyError("UNAUTHORIZED", "指定根指针范围不符，不能退回旧宽根")
                    continue  # 兼容旧 planning 指针，但绝不把它当作授权。
                if source:
                    grants = []
                    configured = read_execution_policy(root)
                    if source["kind"] == "project-policy" and configured:
                        grants = configured.get("allowed_actions", [])
                    revised = revise_context(root, path, additional_grants=grants, authorization_source=source)
                    current = revised["context"]
                _pipeline_source(current, entry, persistent=False)
                return dict(_result(root, current), context=current, created=False)
            if existing_only:
                raise policy.PolicyError("UNAUTHORIZED", "没有已有可信版本根；只读选择不会新建任务或预算")
            configured = read_execution_policy(root)
            chosen = configured.get("authorization_source") if configured else None
            if chosen and chosen.get("command", "").lstrip("/") != entry:
                chosen = None
            if source is None and chosen:
                source = policy.validate_source(chosen)
            if source is None and incoming:
                source = _pipeline_source(incoming, entry, persistent=True)
                if source["kind"] == "project-policy":
                    raise policy.PolicyError("UNAUTHORIZED", "新版本需要当前仍有效的已选项目策略，不能从历史配置快照补 grant")
                def order(value):
                    parsed = re.match(r"V([0-9]+)(?:\.([0-9]+))?(?:\.([0-9]+))?", value)
                    return tuple(int(part or 0) for part in parsed.groups())
                if order(version) <= order(incoming["version"]):
                    raise ContextError("历史版本没有可信根指针；只能沿原根 fork-version 收口，不能新建根清零预算")
            if source is None:
                raise policy.PolicyError("UNAUTHORIZED", "新版本根缺少当前真实命令或明确选择的持续执行来源")
            _check_source_version(source, version)
            extra = configured.get("allowed_actions", []) if chosen and source["kind"] == "project-policy" else []
            budget = configured.get("execution_budget") if chosen and source["kind"] == "project-policy" else None
            if source["kind"] == "project-policy" and budget is None:
                budget = policy.COMMAND_BUDGETS.get(entry)
            result = resolve_context(root, entry, version=version, additional_grants=extra,
                                     authorization_source=source, execution_budget=budget, _task_id=root_id)
            return dict(result, created=True)
        finally:
            if stream is not None:
                fcntl.flock(stream.fileno(), fcntl.LOCK_UN)


def resolve_autopilot_root(root, version, execution_context=None, authorization_source=None, *, existing_only=False):
    return _resolve_pipeline_root(root, version, "sprint-autopilot", execution_context, authorization_source, existing_only)


def resolve_test_root(root, version, execution_context=None, authorization_source=None, *, existing_only=False):
    return _resolve_pipeline_root(root, version, "sprint-aiauto-test", execution_context, authorization_source, existing_only)


def route_context(root, execution_context, phase="route", entry=None, action=None):
    root = _root(root)
    ctx = load_context(root, execution_context)
    _inherit(ctx, _entry(entry or ctx["entry"]))
    if phase not in LIGHT_ACTIONS:
        raise ContextError(f"未知阶段：{phase}")
    candidates = LIGHT_ACTIONS[phase] if ctx["mode"] == "light" else FORMAL_ACTIONS[phase]
    actions = []
    for candidate in candidates:
        candidate = "related-test" if candidate == "sprint-test" else candidate
        if candidate == "formal-gates":
            continue  # formal 保留编号/归档身份，不以泛称门禁暗授重型检查。
        if candidate not in policy.ACTIONS or candidate in ctx["allowed_actions"]:
            actions.append(candidate)
    if phase in ("dev", "test", "repair", "close"):
        actions.extend(a for a in ctx["allowed_actions"] if a not in actions)
    if _entry(entry or ctx["entry"]) == "test":
        actions = [candidate for candidate in actions if candidate != "full-regression"]
    if ctx["mode"] == "formal" and ctx["sprint"] is None and phase == "prepare":
        actions.append("allocate-sprint")
    not_requested = sorted(policy.OPTIONAL_ACTIONS - set(ctx["allowed_actions"]))
    forbidden = list(LIGHT_FORBIDDEN if ctx["mode"] == "light" else ("cascade",))
    cascade_requested = "document" in ctx["allowed_actions"] and any(
        source["kind"] == "explicit-command" and "--cascade-now" in source.get("options", [])
        for source in ctx["authorization_source"])
    if cascade_requested and phase in ("dev", "repair", "close"):
        actions.append("cascade")
        forbidden.remove("cascade")
    if action and policy.canonical_action(action) not in actions:
        raise policy.PolicyError("UNAUTHORIZED", f"{ctx['mode']}/{phase} 不允许动作 {action}")
    return dict(_result(root, ctx), phase=phase, actions=actions,
                authorized_actions=list(ctx["allowed_actions"]), not_requested_actions=not_requested,
                execution_budget=ctx["execution_budget"], verification_level=ctx["verification_level"],
                forbidden_actions=forbidden, preserve_formal_gates=ctx["mode"] == "formal",
                completion_requires="authorized-task-evidence", optional_status="NOT_REQUESTED")


def verify_report_handoff(root, execution_context, version, run_id, *, record=None, soft=False):
    """report-handoff 授权的唯一校验入口；命令入口与 R-1 铸号共用，拒绝分支只此一处维护。

    record 缺省读 baseline 的版本节点；R-1 在 LockedBaseline 内传入锁内节点，使校验与写入同事务。
    soft=True 时 run 不匹配返回 report_handoff=False（普通入口放行）；否则一律按 UNVERIFIED 拒绝。
    """
    root = _root(root)
    parent = load_context(root, execution_context, migrate=False)
    if record is None:
        path = Path(baseline(root))
        data = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
        record = data.get("versions", {}).get(version, {})
    if record.get("aiauto_handoff_run_id") != run_id:
        if soft:
            return {"report_handoff": False}
        raise policy.PolicyError("UNVERIFIED", "report handoff run变化")
    canonical = _context_path(root, parent["task_id"])
    if parent["mode"] != "formal" or parent.get("parent_task_id") or parent["entry"] != "sprint-autopilot":
        raise policy.PolicyError("UNAUTHORIZED", "report handoff需要原正式授权根")
    recorded = record.get("aiauto_handoff_root_context")
    if not isinstance(recorded, str) or Path(recorded).resolve() != Path(canonical).resolve() \
            or Path(execution_context).resolve() != Path(canonical).resolve():
        raise policy.PolicyError("UNAUTHORIZED", "report handoff原根不匹配")
    old = load_context(root, record.get("aiauto_handoff_from_context", ""), migrate=False)
    before = record.get("aiauto_handoff_from_build")
    target_only = record.get("aiauto_handoff_target_only") is True
    if target_only:
        if old["version"] != version or not old["task_scope"].get("acceptance") \
                or set(old["allowed_actions"]) - {"static", "live-tests"}:
            raise policy.PolicyError("UNAUTHORIZED", "report handoff目标/权限不符")
        policy.require_action(old, "live-tests")
    elif not before or (old.get("parent_task_id"), old["version"], old.get("build_id")) != (parent["task_id"], version, before):
        raise policy.PolicyError("UNAUTHORIZED", "report handoff固定来源不匹配")
    permitted = {before}
    if record.get("aiauto_handoff_to_build"):
        permitted.add(record["aiauto_handoff_to_build"])
    if record.get("current_build") not in permitted:
        raise policy.PolicyError("BUILD_CHANGED", "report handoff不能认领任意漂移")
    policy.require_action(parent, "live-tests")
    if not target_only:
        policy.require_delegable(parent, "full-regression")
    return {"report_handoff": True, "handoff_version": version, "handoff_run_id": run_id,
            "from_build": before, "to_build": record.get("aiauto_handoff_to_build") or "",
            "target_only": target_only, "root_task_id": parent["task_id"],
            "entry": parent["entry"], "root_context": str(canonical)}


def revise_context(root, execution_context, write_set=None, *, additional_grants=None,
                   authorization_source=None, execution_budget=None, verification_inputs=None,
                   replace_write_set=False):
    root = _root(root)
    current = load_context(root, execution_context)
    if current['mode'] == 'light' and 'parent_task_id' in current:
        raise ContextError('light 子任务不得 revise；范围或授权调整交回主流程')
    observed, changed = None, set()
    if replace_write_set:
        if write_set is None:
            raise ContextError('替换写集必须明确提供 write_set')
        observed = load_context(root, execution_context)
        session = _FingerprintSession(root, observed)
        try:
            changed = _scope_changes(root, observed, session) | _pending_static_inputs(root, observed)
        finally:
            session.save()
    with _task_lock(root, execution_context) as ctx:
        if observed is not None and identity_hash(observed) != identity_hash(ctx):
            raise ContextError('细化期间任务身份已变化，请重新读取当前上下文')
        before = identity_hash(ctx)
        old_paths = list(ctx['write_set'])
        old_verification = ctx.get('verification_inputs')
        requested = _write_set(root, write_set)
        expanded = sorted(set(requested) | changed) if replace_write_set else sorted(set(old_paths) | set(requested))
        if replace_write_set or 'authorization_scope' in ctx:
            ctx['authorization_scope'] = sorted(set(ctx.get('authorization_scope', old_paths)) | set(requested))
        if replace_write_set:
            ctx.pop('verification_inputs', None)
        if verification_inputs is not None:
            ctx['verification_inputs'] = _write_set(root, verification_inputs)
        verification_changed = old_verification != ctx.get('verification_inputs')
        if expanded != old_paths or verification_changed:
            ctx.setdefault('scope_history', []).append({'revision': ctx['revision'], 'write_set': old_paths,
                'requested': requested, 'replace': bool(replace_write_set), 'retained_changes': sorted(changed)})
        if "parent_task_id" in ctx and (additional_grants or authorization_source or execution_budget is not None):
            raise ContextError("子任务不得修订父任务授权或扩大预算；必须由根任务接收新用户请求")
        if additional_grants or authorization_source or execution_budget is not None:
            source = policy.validate_source(authorization_source)
            _check_source_version(source, ctx["version"])
            grants = policy._actions(additional_grants or [])
            policy.reject_direct_full(grants, source)
            if source["kind"] == "explicit-command":
                public = policy.command_grants(source)
                if grants - public:
                    raise policy.PolicyError("UNAUTHORIZED", "额外 grant 超出显式命令公开职责")
                grants.update(public)
            default_budget = dict(ctx["execution_budget"])
            if source["kind"] == "explicit-command":
                preset = policy.COMMAND_BUDGETS.get(source["command"].lstrip("/"), {})
                default_budget = {key: max(value, preset.get(key, value)) for key, value in default_budget.items()}
            budget = policy.normalize_budget(execution_budget, default_budget)
            removed = policy.source_removals(source)
            next_actions = (set(ctx["allowed_actions"]) | grants) - removed
            record = dict(source, actions=sorted(grants))
            record["budget_keys"] = sorted(execution_budget) if execution_budget is not None else []
            if execution_budget is not None:
                record["execution_budget"] = budget
            prior = next((s for s in ctx["authorization_source"] if s["request_id"] == source["request_id"]), None)
            if prior is not None:
                # 同一 request_id（同一条用户消息）追加授权：身份字段（kind/text/command/限制等）必须一致，
                # 只允许追加 grant 与预算键，按 source_revision 合并进原记录；身份字段不同仍拒绝，授权不放宽。
                merge_keys = ("actions", "budget_keys", "execution_budget", "source_revision")
                if ({k: v for k, v in prior.items() if k not in merge_keys}
                        != {k: v for k, v in record.items() if k not in merge_keys}):
                    raise ContextError("同一 request_id 的授权重放内容不一致：kind/text/command/限制等身份字段必须相同，"
                                       "同一条用户消息只允许追加 grant 或预算（按 revision 合并）；不同请求请换新的 request_id")
                merged_actions = sorted(set(prior.get("actions", [])) | set(record["actions"]))
                merged_keys = sorted(set(prior.get("budget_keys", [])) | set(record["budget_keys"]))
                new_budget = record.get("execution_budget", prior.get("execution_budget"))
                if (merged_actions != prior.get("actions", []) or merged_keys != prior.get("budget_keys", [])
                        or new_budget != prior.get("execution_budget")):
                    prior["actions"] = merged_actions
                    prior["budget_keys"] = merged_keys
                    if new_budget is not None:
                        prior["execution_budget"] = new_budget
                    prior["source_revision"] = prior.get("source_revision", 1) + 1
                    ctx["allowed_actions"] = sorted(next_actions)
                    ctx["execution_budget"] = budget
                    ctx["verification_level"] = policy.verification_level(ctx["allowed_actions"])
            elif (next_actions != set(ctx["allowed_actions"]) or budget != ctx["execution_budget"]
                  or source["kind"] in ("explicit-command", "project-policy") or removed):
                ctx["authorization_source"].append(record)
                ctx["allowed_actions"] = sorted(next_actions)
                ctx["execution_budget"] = budget
                ctx["verification_level"] = policy.verification_level(ctx["allowed_actions"])
        if expanded != ctx["write_set"] or verification_changed:
            ctx["scope_revision"] += 1
        elif identity_hash(ctx) != before:
            ctx["authorization_revision"] += 1
        ctx["write_set"] = expanded
        ctx["task_scope"]["paths"] = expanded
        if identity_hash(ctx) != before:
            ctx["revision"] += 1
            ctx["status"] = "active"
            ctx.pop("completed_at", None)
            _save(root, ctx)
        return dict(_result(root, ctx), context=ctx)


def bind_sprint(root, execution_context, sprint, since=None):
    """绑定原正式流程已分配的号；不取号，同号重试不重新读取 HEAD。"""
    root = _root(root)
    if not re.fullmatch(r"[0-9]{3,}", sprint):
        raise ContextError("--sprint 必须是 NNN 格式")
    with _task_lock(root, execution_context) as ctx:
        if ctx["mode"] != "formal":
            raise ContextError("light 不能绑定 Sprint 或升级正式身份")
        if ctx["sprint"] is not None:
            if ctx["sprint"] != sprint or (since is not None and since != ctx["since"]):
                raise ContextError("已绑定的 Sprint/起点不能重新分配")
            return dict(_result(root, ctx), context=ctx)
        if since is not None:
            start, support, files, dirty, gitlinks, lazy = _initial_snapshot(root, since)
            ctx.update(since=start, git_status=support, initial_files=files, preexisting_dirty=dirty,
                       initial_gitlinks=gitlinks, initial_git_files=lazy)
        ctx["sprint"] = sprint
        ctx["scope_revision"] += 1
        ctx["revision"] += 1
        _save(root, ctx)
        return dict(_result(root, ctx), context=ctx)


def _refresh_child(root, parent, child, action_limit, inherit_scope=False):
    """在父锁及子锁内显式刷新继承；预算余额和起点始终留在原任务。"""
    before = identity_hash(child)
    old_scope = (list(child["write_set"]), list(child["acceptance"]))
    actions = set(parent["allowed_actions"])
    if action_limit is not None:
        actions.intersection_update(action_limit)
    child.update(parent_identity_hash=identity_hash(parent), inherit_action_limit=action_limit,
                 allowed_actions=sorted(actions), verification_level=policy.verification_level(actions),
                 authorization_source=json.loads(json.dumps(parent["authorization_source"])),
                 execution_budget=dict(parent["execution_budget"]))
    if inherit_scope:
        child["write_set"] = sorted(set(child["write_set"]) | set(parent["write_set"]))
        child["acceptance"] = list(dict.fromkeys([*child["acceptance"], *parent["acceptance"]]))
        child["task_scope"].update(paths=child["write_set"], acceptance=child["acceptance"])
    if identity_hash(child) != before:
        if old_scope != (child["write_set"], child["acceptance"]):
            child["scope_revision"] += 1
        child["authorization_revision"] += 1
        child["revision"] += 1
        child["status"] = "active"
        child.pop("completed_at", None)
        _save(root, child)
    return child


def _fork_light(root, execution_context, child_key, write_set, allowed_actions):
    """主流程冻结 light 子集；沿用父基线与根预算，子状态落独立任务目录。"""
    if not isinstance(child_key, str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._-]{0,127}', child_key):
        raise ContextError('child-key 必须是 1–128 位字母数字、点、下划线或横线标识')
    with _task_lock(root, execution_context) as parent:
        if parent['mode'] != 'light' or 'parent_task_id' in parent or parent['status'] != 'active':
            raise ContextError('仅 active light 根任务可派发受限子任务')
        paths = _write_set(root, write_set)
        if not paths or not _paths_subset(paths, parent['write_set']):
            raise ContextError('light 子任务 write_set 必须是父当前写集的非空子集')
        permitted = set(parent['allowed_actions']) & {'implement', 'static', 'related-test'}
        actions = permitted if allowed_actions is None else policy._actions(allowed_actions)
        if not actions or not actions <= permitted:
            raise policy.PolicyError('UNAUTHORIZED', 'light 子任务动作必须是父 implement/static/related-test 的非空子集')
        child_id = str(uuid.uuid5(uuid.UUID(parent['task_id']), 'light:' + child_key))
        candidate = _context_path(root, child_id)
        if candidate.exists():
            child = load_context(root, candidate)
            if (child.get('parent_task_id') != parent['task_id'] or child.get('child_key') != child_key
                    or child['write_set'] != paths or child['allowed_actions'] != sorted(actions)):
                raise ContextError('既有子任务范围不可改写；主流程重新判定并使用新的 child-key')
            return dict(_result(root, child), context=child)
        child = json.loads(json.dumps(parent))
        for field in ('authorization_scope', 'scope_history', 'verification_inputs', 'completed_at'):
            child.pop(field, None)
        child.update(task_id=child_id, parent_task_id=parent['task_id'],
                     parent_identity_hash=identity_hash(parent), parent_revision=parent['revision'],
                     child_key=child_key, revision=1, scope_revision=1, write_set=paths,
                     allowed_actions=sorted(actions), inherit_action_limit=sorted(actions),
                     verification_level=policy.verification_level(actions), created_at=time.time(), status='active')
        child['task_scope']['paths'] = paths
        _save(root, child)
        return dict(_result(root, child), context=child)


def fork_context(root, execution_context, sprint=None, since=None, *, allowed_actions=None,
                 child_key=None, write_set=None):
    """正式 Sprint fork 保持原协议；child-key 分支派发受限 light 子任务。"""
    root = _root(root)
    if child_key is not None:
        if sprint is not None or since is not None:
            raise ContextError('light fork 继承父起点，不能指定 sprint/since')
        return _fork_light(root, execution_context, child_key, write_set, allowed_actions)
    if write_set is not None:
        raise ContextError('formal fork 不接受 light 子写集参数')
    if not isinstance(sprint, str) or not re.fullmatch(r"[0-9]{3,}", sprint):
        raise ContextError("--sprint 必须是已有分配的 NNN")
    with _task_lock(root, execution_context) as parent:
        if parent["mode"] != "formal":
            raise ContextError("light 不能 fork 正式 Sprint")
        narrowed = set(parent["allowed_actions"]) if allowed_actions is None else policy._actions(allowed_actions)
        if not narrowed <= set(parent["allowed_actions"]):
            raise policy.PolicyError("UNAUTHORIZED", "子任务 allowed_actions 必须是父任务子集")
        # 父 UUID + Sprint 确定子位置，不遍历/依赖其他任务；只锁本父任务派发。
        child_id = str(uuid.uuid5(uuid.UUID(parent["task_id"]), "sprint:" + sprint))
        candidate = _context_path(root, child_id)
        if candidate.exists():
            with _task_lock(root, candidate) as child:
                if child.get("parent_task_id") != parent["task_id"] or child.get("sprint") != sprint:
                    raise ContextError("正式子任务冻结的父身份或 Sprint 不一致")
                if since is not None and since != child["since"]:
                    raise ContextError("本 Sprint 子任务已存在，续跑不得更改起点")
                # 老子任务未记录限权选择时保守保留既有权限；可显式传父权限内的新名单。
                limit = (sorted(narrowed) if allowed_actions is not None else
                         child.get("inherit_action_limit", list(child["allowed_actions"])))
                child = _refresh_child(root, parent, child, limit, inherit_scope=True)
                return dict(_result(root, child), context=child)
        start, support, files, dirty, gitlinks, lazy = _initial_snapshot(root, since)
        child = {"schema": SCHEMA, "root": str(root), "mode": "formal", "entry": "sprint-full",
                 "task_id": child_id, "parent_task_id": parent["task_id"],
                 "parent_identity_hash": identity_hash(parent), "version": parent["version"],
                 "sprint": sprint, "since": start, "git_status": support, "revision": 1,
                 "scope_revision": 1, "authorization_revision": parent["authorization_revision"],
                 "write_set": list(parent["write_set"]), "acceptance": list(parent["acceptance"]),
                 "initial_files": files, "preexisting_dirty": dirty, "initial_gitlinks": gitlinks,
               "initial_git_files": lazy,
                 "created_at": time.time(), "status": "active",
                 **{key: json.loads(json.dumps(parent[key])) for key in policy.POLICY_FIELDS}}
        child["inherit_action_limit"] = sorted(narrowed) if allowed_actions is not None else None
        child["allowed_actions"] = sorted(narrowed)
        child["verification_level"] = policy.verification_level(narrowed)
        _save(root, child)
        return dict(_result(root, child), context=child)


def fork_version(root, execution_context, version):
    """显式 autopilot 的上版文档/准发布子任务，继承根预算及来源，不扩大业务权限。"""
    root = _root(root)
    if not re.fullmatch(r"V[0-9][A-Za-z0-9._-]*", str(version)):
        raise ContextError("前版版本号必须以 V 和数字开头")
    def order(value):
        numbers = re.match(r"V([0-9]+)(?:\.([0-9]+))?(?:\.([0-9]+))?", value)
        return tuple(int(part or 0) for part in numbers.groups())
    with _task_lock(root, execution_context) as parent:
        _pipeline_source(parent, "sprint-autopilot")
        explicit = True
        if (parent["mode"] != "formal" or parent["entry"] != "sprint-autopilot" or
                "parent_task_id" in parent or not explicit or "document" not in parent["allowed_actions"]):
            raise policy.PolicyError("UNAUTHORIZED", "仅真实显式 autopilot 根任务可继承上版收口")
        if order(version) > order(parent["version"]):
            raise ContextError("fork-version 不能继承晚于当前目标的版本收口")
        child_id = str(uuid.uuid5(uuid.UUID(parent["task_id"]), "pre-release:" + version))
        candidate = _context_path(root, child_id)
        if candidate.exists():
            with _task_lock(root, candidate) as child:
                if child.get("parent_task_id") != parent["task_id"] or child["version"] != version:
                    raise ContextError("前版子任务归属不一致")
                child = _refresh_child(root, parent, child, ["commit", "docs-audit", "document", "push", "static"])
                return dict(_result(root, child), context=child)
        child = json.loads(json.dumps(parent))
        actions = sorted(set(parent["allowed_actions"]) & {"document", "static", "docs-audit", "commit", "push"})
        child.update(task_id=child_id, parent_task_id=parent["task_id"], parent_identity_hash=identity_hash(parent),
                     entry="version", version=version, sprint=None, revision=1, scope_revision=1,
                     authorization_revision=parent["authorization_revision"], write_set=[], acceptance=[],
                     task_scope={"kind": "release", "paths": [], "acceptance": []},
                     allowed_actions=actions, verification_level=policy.verification_level(actions),
                     inherit_action_limit=["commit", "docs-audit", "document", "push", "static"],
                     created_at=time.time(), status="active")
        child.pop("completed_at", None)
        _save(root, child)
        return dict(_result(root, child), context=child)


def fork_test_build(root, execution_context, version, build_id, *, manifest=None):
    """真实部署 build 的受限测试身份；选择/部署证明仍由原 build 消费者核验。"""
    root = _root(root)
    if not re.fullmatch(r"V[0-9][A-Za-z0-9._-]*", str(version)):
        raise ContextError("测试版本号必须以 V 和数字开头")
    if not isinstance(build_id, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}", build_id):
        raise ContextError("build-id 必须是已选真实 build 的非空标识")
    binding, _ = policy.test_manifest_binding(root, version, build_id, manifest)
    with _task_lock(root, execution_context) as parent:
        _pipeline_source(parent, "sprint-autopilot")
        if parent["mode"] != "formal" or "parent_task_id" in parent:
            raise policy.PolicyError("UNAUTHORIZED", "测试 build 必须继承已有真实 autopilot 根任务")
        if not {"live-tests", "full-regression"} <= set(parent["allowed_actions"]):
            raise policy.PolicyError("UNAUTHORIZED", "父任务未授权双路测试；baseline 不能生成授权")
        if version != parent["version"]:
            raise ContextError("测试 build 只能绑定 autopilot 根的当前版本")
        limit = ["full-regression", "live-tests", "static"]
        child_id = str(uuid.uuid5(uuid.UUID(parent["task_id"]), "test-build:" + version + ":" + build_id))
        candidate = _context_path(root, child_id)
        if candidate.exists():
            with _task_lock(root, candidate) as child:
                if (child.get("parent_task_id") != parent["task_id"] or child["version"] != version
                        or child.get("build_id") != build_id or child.get("test_manifest") != binding):
                    raise ContextError("测试 build 子任务归属或冻结 manifest 不一致")
                child = _refresh_child(root, parent, child, limit)
                return dict(_result(root, child), context=child)
        child = json.loads(json.dumps(parent))
        actions = sorted(set(parent["allowed_actions"]) & set(limit))
        child.update(task_id=child_id, parent_task_id=parent["task_id"], parent_identity_hash=identity_hash(parent),
                     entry="sprint-aiauto-test", version=version, build_id=build_id, test_manifest=binding, sprint=None,
                     revision=1, scope_revision=1, authorization_revision=parent["authorization_revision"],
                     write_set=[], acceptance=[], task_scope={"kind": "test", "paths": [], "acceptance": []},
                     allowed_actions=actions, verification_level=policy.verification_level(actions),
                     inherit_action_limit=limit, created_at=time.time(), status="active")
        child.pop("completed_at", None)
        _save(root, child)
        return dict(_result(root, child), context=child)


def completion_obligations(root, execution_context):
    """只读取本任务版本四个固定族路径；不把历史全局欠账带入新任务。"""
    from commit_gate import cascade_ledger_paths, _parse_cascade_entries, _has_archived_mark, debt_items
    root = _root(root)
    ctx = load_context(root, execution_context)
    current = {"files": [], "families": {}, "total": 0, "stale": 0,
               "cascaded_not_cleaned": 0, "unparsed": [], "archived_not_deleted": [],
               "destructive_unregistered": []}
    diagnostics = []
    for family, filename in cascade_ledger_paths(str(root), ctx["version"]):
        path = Path(filename)
        rel = path.relative_to(root).as_posix()
        if not path.exists():
            continue
        _safe_inside(root, path)
        digest = initial_file_hash(path)
        if initial_hash(root, ctx, rel) == digest:
            diagnostics.append({"file": rel, "status": "PREEXISTING_UNCHANGED"})
            continue
        if rel in ctx["preexisting_dirty"]:
            diagnostics.append({"file": rel, "status": "UNVERIFIED",
                                "reason": "任务前已脏，缺少原文不能把历史问题归给本任务"})
            continue
        text = path.read_text(encoding="utf-8")
        if len(text) > 400000:
            diagnostics.append({"file": rel, "status": "UNVERIFIED", "reason": "族册超过轻量读取上限"})
            continue
        attributed = any(rel == value or rel.startswith(value.rstrip("/") + "/") for value in ctx["write_set"])
        if not attributed and ctx["task_id"] not in text:
            diagnostics.append({"file": rel, "status": "UNATTRIBUTED_CHANGE",
                                "reason": "同版本变动不自动归属本任务；不扩大审计或补历史清理"})
            continue
        old_text = ""
        if rel in ctx["initial_files"] and ctx["since"]:
            before = _git(root, "show", ctx["since"] + ":" + rel)
            if before.returncode:
                diagnostics.append({"file": rel, "status": "UNVERIFIED", "reason": "任务起点原文不可读取"})
                continue
            old_text = before.stdout.decode("utf-8", errors="replace")
        today = time.strftime("%m-%d")
        count, stale, done, unregistered, unparsed = _parse_cascade_entries(text, today)
        _, _, old_done, old_unregistered, old_unparsed = _parse_cascade_entries(old_text, today)
        current["files"].append(rel)
        current["families"][family] = {"file": rel, "total": count, "stale": stale}
        current["total"] += count
        current["stale"] += stale
        current["cascaded_not_cleaned"] += max(0, done - old_done)
        if unparsed and not old_unparsed:
            current["unparsed"].append(rel)
        if _has_archived_mark(text) and not _has_archived_mark(old_text):
            current["archived_not_deleted"].append(rel)
        current["destructive_unregistered"].extend({"file": rel, "id": item}
            for item in unregistered if item not in old_unregistered)
    blocking = debt_items({"pending_cascade": current})
    return {"obligations": blocking, "blocking_obligations": blocking,
            "external_obligations": [], "diagnostics": diagnostics,
            "version_obligations": {"version": ctx["version"], "cascade": current}}


class _FingerprintSession:
    """任务现有运行目录中的内容缓存；只有可信 token 命中才免实际读取/计费。"""
    def __init__(self, root, ctx, *, charge=True, action=None):
        self.root, self.ctx, self.charge, self.action = root, ctx, charge, action
        from project_inventory import fingerprint_metadata
        self.mount_metadata = fingerprint_metadata() or {}
        self.path = Path(runtime_dir(root)) / 'content-fingerprints.json'
        _safe_inside(root, self.path)
        self.cache = {}
        try:
            data = json.loads(self.path.read_text())
            if (isinstance(data, dict) and isinstance(data.get('files'), dict)
                    and data.get('checksum') == _digest(data['files'])):
                self.cache = data['files']
        except (OSError, ValueError, TypeError):
            pass
        self.reads = self.hits = self.metadata = 0
        self.text_requests = self.text_bytes = 0
        self.text_cache = {}  # 正文仅留在当前会话；持久缓存只有摘要和token。
        self.observed = set()

    def get(self, path):
        from project_inventory import fingerprint_file
        key = str(path.absolute())
        self.metadata += 1
        def reader(target):
            if self.charge:
                policy.reserve_budget(self.root, self.ctx, 'scanned_files', 1, action=self.action)
            self.reads += 1  # 读取失败仍是真实消耗。
            return initial_file_hash(target)
        record = fingerprint_file(path, self.cache.get(key), reader=reader, metadata=self.mount_metadata)
        self.cache[key] = record
        if record['hash'] is not None:
            self.observed.add(key)
        self.hits += int(not record['read'] and record['hash'] is not None)
        return record

    def read_text(self, path):
        from project_inventory import fingerprint_file, fingerprint_token
        path = Path(path).absolute()
        key = str(path)
        self.text_requests += 1
        token = fingerprint_token(path, metadata=self.mount_metadata)
        if token is not None and key in self.text_cache and self.text_cache[key][0] == token:
            self.hits += 1
            return self.text_cache[key][1]
        content = []
        def reader(target):
            if self.charge:
                policy.reserve_budget(self.root, self.ctx, 'scanned_files', 1, action=self.action)
            self.reads += 1
            data = target.read_bytes()
            self.text_bytes += len(data)
            content.append(data)
            mode = target.stat().st_mode
            if not stat.S_ISREG(mode):
                raise ContextError('选择输入不是普通文件：' + str(target))
            return _digest({'sha256': hashlib.sha256(data).hexdigest(), 'mode': stat.S_IMODE(mode),
                            'link': os.readlink(target) if target.is_symlink() else None})
        record = fingerprint_file(path, reader=reader, metadata=self.mount_metadata)
        if not content:
            raise ContextError('选择输入不存在：' + str(path))
        text = content[0].decode('utf-8')
        self.cache[key] = record
        self.text_cache[key] = (record['token'], text)
        self.observed.add(key)
        self.metadata += 1
        return text

    def initial(self, relative):
        lazy = self.ctx.get('initial_git_files', {}).get(relative)
        if lazy is None:
            return self.ctx['initial_files'].get(relative)
        identity = {name: lazy[name] for name in ('repo', 'revision', 'path', 'mode')}
        key = 'git:' + _digest([str(self.root), identity])
        prior = self.cache.get(key)
        if isinstance(prior, dict) and prior.get('token') == identity and prior.get('hash'):
            self.hits += 1
            return prior['hash']
        if self.charge:
            policy.reserve_budget(self.root, self.ctx, 'scanned_files', 1, action=self.action)
        self.reads += 1
        self.observed.add(str(self.root / relative))
        # 历史Git对象由完整SHA寻址；持久复用不依赖工作树mtime，也不重复计进程内LRU命中。
        value = _committed_file_hash.__wrapped__(str(self.root), lazy['repo'], lazy['revision'], lazy['path'], lazy['mode'])
        self.cache[key] = {'hash': value, 'token': identity, 'read': True}
        return value

    def save(self):
        _atomic_json(self.root, self.path, {'files': self.cache, 'checksum': _digest(self.cache)})


def _expand_inputs(root, ctx, inputs):
    """默认排除缓存/产物；明确点名文件或工具目录才覆盖默认排除。"""
    from project_inventory import generated_excluded, runtime_excluded, installed_skill_package
    declared = _write_set(root, inputs)
    explicit_packages = {installed_skill_package(root, name) for name in declared}
    active_packages = None
    def package_active(package):
        nonlocal active_packages
        if package in explicit_packages or ctx['git_status'] != 'supported':
            return True
        if active_packages is None:
            inventory = git_worktree_inventory(root)
            changed = set(inventory['preexisting_dirty']) | set(ctx['preexisting_dirty'])
            delta = _git(root, 'diff', '--name-only', '--no-renames', '-z', ctx['since'], '--')
            if delta.returncode:
                raise ContextError('无法确认安装包真实改动，停止范围细化')
            changed.update(os.fsdecode(path) for path in delta.stdout.split(b'\0') if path)
            # Git不报告的链接目标/非常规权限不据此省略，留给真实内容指纹核验。
            changed.update(path for path in inventory['files'] if (root / path).is_symlink() or
                ((root / path).exists() and (stat.S_IMODE((root / path).stat().st_mode) not in (0o644, 0o664, 0o755, 0o775)
                  or path in ctx.get('initial_git_files', {}) and
                     stat.S_IMODE((root / path).stat().st_mode) != ctx['initial_git_files'][path]['mode'])))
            from project_inventory import fingerprint_token, fingerprint_metadata
            metadata = fingerprint_metadata() or {}
            for name, baseline in ctx.get('initial_git_files', {}).items():
                if installed_skill_package(root, name) is not None:
                    token = baseline.get('token')
                    if token is None or fingerprint_token(root / name, metadata=metadata) != token:
                        changed.add(name)
            active_packages = {installed_skill_package(root, name) for name in changed if not generated_excluded(name)}
        return package in active_packages
    found = set()
    for relative in declared:
        target = _safe_inside(root, root / relative)
        explicit_generated = generated_excluded(relative)
        def included(name):
            package = installed_skill_package(root, name)
            return (not runtime_excluded(name) and (explicit_generated or not generated_excluded(name))
                    and (package is None or package_active(package)))
        previous = {name for name in ctx['initial_files'] if name.startswith(relative + '/') and included(name)}
        directory = target.is_dir() or bool(previous)
        found.update(previous)
        if target.is_dir():
            def onerror(exc):
                raise exc
            for parent, dirs, files in os.walk(target, followlinks=False, onerror=onerror):
                base = Path(parent)
                dirs[:] = [name for name in dirs if included((base / name).relative_to(root).as_posix())]
                for name in dirs:
                    _safe_inside(root, base / name)
                for name in files:
                    path = (base / name).relative_to(root).as_posix()
                    if included(path):
                        found.add(_relative_path(root, path))
        elif target.exists() or not directory:
            found.add(relative)
        if directory and not any(path.startswith(relative + '/') for path in found):
            raise ContextError(f'目录写集没有可核验的真实文件：{relative}')
    return found


def _scope_changes(root, ctx, session):
    """授权历史内的实际内容变化独立计算，细化不会丢失删除、改名或已改文件。"""
    authorized = ctx.get('authorization_scope', ctx['write_set'])
    if authorized:
        paths = _expand_inputs(root, ctx, authorized)
    elif ctx['git_status'] == 'supported':
        from project_inventory import generated_excluded
        inventory = git_worktree_inventory(root)
        paths = set(inventory['preexisting_dirty']) | set(ctx['preexisting_dirty'])
        delta = _git(root, 'diff', '--name-only', '--no-renames', '-z', ctx['since'], '--')
        if delta.returncode:
            raise ContextError('细化时无法读取任务实际变化')
        paths.update(os.fsdecode(path) for path in delta.stdout.split(b'\0') if path)
        paths = {path for path in paths if not generated_excluded(path)}
    else:
        paths = set(ctx['initial_files'])
    changed = set()
    for relative in sorted(paths):
        current = session.get(root / relative)['hash']
        if current != session.initial(relative):
            changed.add(relative)
    return changed


def _pending_static_failures(root, ctx):
    latest = {}
    for _, row in _static_rows(root, ctx):
        latest[_digest(row.get('argv'))] = row
    return [row for row in latest.values() if row.get('status') != 'PASS' or row.get('policy_notice')]


def _pending_static_inputs(root, ctx):
    """同一检查的后续成功才能解决失败，换成AST不能掩盖原工具失败。"""
    return {path for row in _pending_static_failures(root, ctx) for path in row.get('inputs', {})}


def _input_paths(root, ctx, inputs, session):
    declared = _write_set(root, inputs)
    if not declared:
        raise ContextError('证据 inputs 必须非空')
    paths = _expand_inputs(root, ctx, declared)
    required = _expand_inputs(root, ctx, ctx.get('verification_inputs', ctx['write_set']))
    if 'verification_inputs' in ctx or 'authorization_scope' in ctx:
        required.update(_scope_changes(root, ctx, session))
    required.update(_pending_static_inputs(root, ctx))
    if not paths or not required <= paths:
        raise ContextError('证据 inputs 必须覆盖当前验证范围、实际改动及尚未覆盖的失败项：' + ', '.join(sorted(required - paths)))
    for relative in paths:
        _safe_inside(root, root / relative)
        if not (root / relative).exists() and relative not in ctx['initial_files']:
            raise ContextError(f'输入不存在且没有冻结删除基线：{relative}；它在任务开始时也不存在——从证据 --input 中移除该路径，或先创建该文件后重试')
    return sorted(paths)


def _input_snapshot(root, ctx, inputs, session):
    paths = _input_paths(root, ctx, inputs, session)
    records = {relative: session.get(root / relative) for relative in paths}
    return {'files': {name: record['hash'] for name, record in records.items()},
            'tokens': {name: {'token': record['token'], 'observation': record.get('observation')}
                       for name, record in records.items()}}


def _input_files(root, ctx, inputs):
    session = _FingerprintSession(root, ctx)
    try:
        return _input_snapshot(root, ctx, inputs, session)['files']
    finally:
        session.save()


def _validate_static_command(root, argv, ctx=None, inputs=(), read_text=None):
    """只读分类来自共享工具模块，不以 static 标签放行测试或未知包装脚本。"""
    from verification_tools import inspect_command
    inspected = inspect_command(root, argv, allowed_actions=(ctx or {}).get('allowed_actions', ['static']),
                                scope_paths=inputs, read_text=read_text)
    if inspected['status'] not in ('READY', 'ENV_UNAVAILABLE'):
        raise policy.PolicyError(inspected['status'], inspected['reason'], inspection=inspected)
    if (inspected.get('required_action') != 'static' or inspected['status'] == 'READY'
            and inspected.get('category') not in ('syntax', 'lint', 'typecheck', 'compile')):
        raise policy.PolicyError('UNAUTHORIZED', '测试必须使用对应真实测试执行器，不能以 static 登记')
    return inspected


def _environment_paths(root, argv, inspection=None):
    import shutil
    import verification_tools
    import project_inventory
    executable = shutil.which(argv[0])
    if executable is None and (root / argv[0]).is_file():
        executable = str(root / argv[0])
    paths = {Path(executable).absolute()} if executable else set()
    paths.update((Path(__file__).resolve(), Path(verification_tools.__file__).resolve(),
                  Path(project_inventory.__file__).resolve()))
    for path in (inspection or {}).get('environment', {}).get('dependency_files', []):
        paths.add(Path(path).absolute())
    return sorted(paths)


def _configuration_paths(root, inputs, inspection=None):
    from verification_tools import CONFIG_NAMES
    names = set(CONFIG_NAMES) | {'requirements.txt', 'requirements-dev.txt', 'uv.lock', 'poetry.lock',
        'Pipfile', 'Pipfile.lock', 'package-lock.json', 'pnpm-lock.yaml', 'yarn.lock', '.python-version'}
    directories = {root}
    for relative in inputs:
        path = root / relative
        directory = path if path.is_dir() else path.parent
        directories.update(parent for parent in (directory, *directory.parents) if parent.is_relative_to(root))
    # 不存在的配置也绑定，执行后新增配置不能继续沿用旧结果。
    paths = {directory / name for directory in directories for name in names}
    paths.update(path for directory in directories for path in directory.glob('requirements*.txt') if path.is_file())
    paths.update(root / name for name in (inspection or {}).get('config_dependencies', []))
    return sorted(paths)


def _selection_membership(root, inspection):
    """不重读配置即可核对模块型工具的新增/删除成员；正文仍由既有指纹绑定。"""
    from project_inventory import generated_excluded, runtime_excluded
    suffixes = inspection.get('checked_suffixes')
    result = {}
    for relative in inspection.get('selection_roots', []):
        base = _safe_inside(root, root / relative)
        members = []
        def onerror(exc):
            raise exc
        for parent, dirs, names in os.walk(base, followlinks=False, onerror=onerror):
            directory = Path(parent)
            dirs[:] = [name for name in dirs if not runtime_excluded((directory / name).relative_to(root).as_posix())
                       and not generated_excluded((directory / name).relative_to(root).as_posix())]
            for name in dirs:
                _safe_inside(root, directory / name)
            for name in names:
                path = directory / name
                rel = path.relative_to(root).as_posix()
                if not runtime_excluded(rel) and not generated_excluded(rel) and (suffixes is None or path.suffix in suffixes):
                    members.append(rel)
        result[relative] = sorted(members)
    return result


def _static_environment(root, argv, session=None, inspection=None, inputs=()):
    from test_ledger import environment_hash
    paths = _environment_paths(root, argv, inspection)
    paths.extend(_configuration_paths(root, inputs, inspection))
    records = {str(path): (session.get(path) if session else {'hash': initial_file_hash(path), 'token': None})
               for path in sorted(set(paths))}
    membership = _selection_membership(root, inspection or {})
    if session is not None:
        session.metadata += sum(len(names) + 1 for names in membership.values())
    return {'environment_hash': environment_hash(), 'python': sys.version, 'selection_membership': membership,
            'files': {name: row['hash'] for name, row in records.items()},
            'tokens': {name: {'token': row['token'], 'observation': row.get('observation')}
                       for name, row in records.items()},
            'tool': (inspection or {}).get('environment', {})}


def plan_validation(root, execution_context, inputs=()):
    """只读候选规划：展示实际工具/必要输入/成本，不运行检查或补充授权。"""
    from verification_tools import discover_checks
    root = _root(root)
    ctx = load_context(root, execution_context, migrate=False)
    requested = _write_set(root, inputs or ctx.get('verification_inputs', ctx['write_set']))
    # 尚未创建（任务开始时也不存在）的路径不是失败：只读规划跳过并如实列出，不整体中止。
    def _absent(relative):
        target = root / relative
        known = relative in ctx['initial_files'] or relative in ctx.get('initial_git_files', {}) or any(
            name.startswith(relative.rstrip('/') + '/') for name in ctx['initial_files'])
        return not target.exists() and not target.is_symlink() and not known
    missing_inputs = [relative for relative in requested if _absent(relative)]
    selected = [relative for relative in requested if relative not in missing_inputs]
    all_missing = bool(requested) and not selected  # 全是尚未创建的路径：无可规划对象
    paths = _expand_inputs(root, ctx, selected) if not all_missing else set()
    selection_cost = {}
    session = _FingerprintSession(root, ctx)
    started = time.monotonic()
    limit = policy.step_timeout(root, ctx, 'selection', action=None)
    reservation = policy.reserve_budget(root, ctx, 'elapsed_seconds', limit)
    def reader(path):
        if time.monotonic() - started > limit:
            raise policy.PolicyError('BUDGET_EXCEEDED', '候选规划读取超过时间预算')
        return session.read_text(path)
    try:
        candidates = discover_checks(root, allowed_actions=ctx['allowed_actions'], scope_paths=selected,
                                     read_text=reader, read_cost=selection_cost) if not all_missing else []
    finally:
        session.save()
        policy.settle_elapsed(root, ctx, reservation, time.monotonic() - started)
    selection_cost.update(content_reads=session.reads, bytes_read=session.text_bytes,
                          physical_cost_owner='entry-context', elapsed_seconds=time.monotonic() - started)
    fields = ('argv', 'cwd', 'category', 'required_action', 'status', 'reason', 'checked_files',
              'checked_file_count', 'config_dependencies', 'expanded_scope_reason', 'syntax_only',
              'available', 'command_sources', 'side_effects')
    count = len(paths)
    warnings = []
    if missing_inputs:
        warnings.append('以下输入当前不存在（尚未创建）已跳过规划，创建后重新规划：' + ', '.join(missing_inputs))
    return {'task_id': ctx['task_id'], 'write_set': ctx['write_set'], 'inputs': selected,
            'missing_inputs': missing_inputs, 'warnings': warnings,
            'executed': False, 'unit_tests_executed': False,
            'fingerprint_input_count': count, 'selection_read_cost': selection_cost,
            'candidates': [{key: candidate.get(key) for key in fields} for candidate in candidates],
            'budget_estimate': {'pre_evidence': {'scanned_files': count},
                'command': {'processes': 1, 'elapsed_seconds': 30},
                'post_evidence': {'scanned_files': count}, 'cleanup': {'scanned_files': count}},
            'estimate_note': '目录元数据枚举；实际执行前按选中工具/配置/依赖重新预留闭环，缓存命中按真实读取结算'}


def _static_rows(root, ctx):
    rows = []
    for path in _context_path(root, ctx['task_id']).parent.glob('static-*.json'):
        row = json.loads(path.read_text())
        if row.get('checksum') != _digest({key: value for key, value in row.items() if key != 'checksum'}):
            raise ContextError('静态证据历史损坏')
        rows.append((path, row))
    return sorted(rows, key=lambda item: item[1].get('finished_at', 0))


def _static_result(row, path, *, reused=False):
    return {'status': row.get('policy_notice', {}).get('status', row['status']),
            'process_status': row.get('process_status', row['status']), 'evidence_file': str(path),
            'inputs_ref': {'evidence_file': str(path), 'checksum': row['checksum']},
            'input_hash': row['input_hash'], 'execution_context': row['execution_context'],
            'result': row['result'], 'executed': row.get('executed', True), 'reused': reused,
            'finalization_status': row.get('finalization_status', 'COMPLETE'),
            'elapsed_seconds': row.get('elapsed_seconds', 0),
            'checked_file_count': row.get('checked_file_count'), 'fingerprint_input_count': len(row['inputs']),
            'syntax_only': row.get('inspection', {}).get('syntax_only', False),
            'unit_tests_executed': False, 'verification_kind': row.get('inspection', {}).get('category'),
            'read_cost': row.get('read_cost', {}), 'selection_read_cost': row.get('selection_read_cost', {})}


def run_static(root, execution_context, argv, inputs=(), timeout=30):
    """先预留完整取证闭环，再执行；执行事实与取证/收尾状态分别保存。"""
    from project_inventory import fingerprint_token, fingerprint_metadata
    root = _root(root)
    ctx = policy.require_action(load_context(root, execution_context), 'static')
    if not isinstance(timeout, (int, float)) or timeout <= 0:
        raise ContextError('static timeout 必须为正数')
    if not isinstance(argv, (list, tuple)) or not argv or any(not isinstance(arg, str) or not arg for arg in argv):
        raise ContextError('static 必须提供实际命令 argv')
    # 已验证的同命令收尾先走只读取证，不为不存在的新进程预留/消耗额度。
    reuse_read_cost = {}
    prior = next(((path, row) for path, row in reversed(_static_rows(root, ctx))
                  if row.get('argv') == list(argv)), None)
    if (prior and prior[1].get('status') == 'PASS'
            and not prior[1].get('inspection', {}).get('environment_probe_results')):
        try:
            read_cost = reuse_read_cost
            _read_evidence(root, ctx, prior[0], 'static', read_cost=read_cost)
            requested = _expand_inputs(root, ctx, inputs)
            if requested <= set(prior[1]['inputs']):
                return dict(_static_result(prior[1], prior[0], reused=True), read_cost=read_cost,
                            selection_read_cost={'content_reads': 0, 'read_requests': 0, 'reused': True})
        except policy.PolicyError as exc:
            if exc.status == 'BUDGET_EXCEEDED':
                raise
        except (ValueError, OSError):
            pass
    session = _FingerprintSession(root, ctx, action='static')
    selection_started = time.monotonic()
    selection_limit = policy.step_timeout(root, ctx, 'selection', action='static')
    selection_reservation = policy.reserve_budget(root, ctx, 'elapsed_seconds', selection_limit, action='static')
    def selection_reader(path):
        if time.monotonic() - selection_started > selection_limit:
            raise policy.PolicyError('BUDGET_EXCEEDED', '工具选择读取超过时间预算')
        return session.read_text(path)
    try:
        inspection = _validate_static_command(root, argv, ctx, inputs, read_text=selection_reader)
    finally:
        session.save()
        policy.settle_elapsed(root, ctx, selection_reservation, time.monotonic() - selection_started)
    selection_reads = session.reads
    selection_cost = {**inspection.get('selection_read_cost', {}), 'content_reads': selection_reads,
                      'bytes_read': session.text_bytes, 'read_requests': session.text_requests,
                      'elapsed_seconds': time.monotonic() - selection_started, 'physical_cost_owner': 'entry-context'}
    inspection['selection_read_cost'] = selection_cost
    selection_files = {key: {name: session.cache[key].get(name) for name in ('hash', 'token', 'observation')}
                       for key in session.text_cache}
    declared = _write_set(root, inputs)
    # 实际对象和工具配置作为依赖输入，不伪称它们全部都是语法检查对象。
    declared = sorted(set(declared) | set(inspection.get('checked_files', [])) |
                      set(inspection.get('config_dependencies', [])) |
                      {Path(path).relative_to(root).as_posix() for path in selection_files if Path(path).is_relative_to(root)})
    input_candidates = _expand_inputs(root, ctx, declared)
    authorized_candidates = _expand_inputs(root, ctx, ctx.get('authorization_scope', ctx['write_set']))
    candidate_paths = input_candidates | authorized_candidates | _pending_static_inputs(root, ctx)
    environment_paths = _environment_paths(root, argv, inspection) + _configuration_paths(root, declared, inspection)
    all_paths = {root / name for name in candidate_paths} | set(environment_paths)
    # 缺失配置只统计元数据，不算内容读取。未知FS每段都按真实读取上限预留。
    scope_reads = authorized_candidates if 'verification_inputs' in ctx or 'authorization_scope' in ctx else set()
    # 不可靠FS不跨重复调用免读：按各读取点的多重集合上界预留，而非只数唯一文件。
    count = sum(path.exists() or path.is_symlink() for path in
                [*(root / name for name in input_candidates), *(root / name for name in scope_reads),
                 *set(environment_paths)])
    count += len(set(scope_reads) & set(ctx.get('initial_git_files', {}))) + len(selection_files)
    probes = inspection.get('environment_probes', [])
    mount_metadata = fingerprint_metadata() or {}
    request_hash = _digest({'task': evidence_identity(ctx), 'argv': list(argv),
        'environment': dict(os.environ), 'observations': {
            str(path): fingerprint_token(path, metadata=mount_metadata) for path in sorted(all_paths)}})
    stages = {'pre_evidence': {'scanned_files': count, 'processes': len(probes), 'elapsed_seconds': 10 + timeout * len(probes)},
              'command': {'processes': 1, 'elapsed_seconds': timeout},
              'post_evidence': {'scanned_files': count, 'elapsed_seconds': 10},
              'cleanup': {'scanned_files': count, 'elapsed_seconds': 10}}
    ticket = policy.reserve_validation(root, ctx, stages, request_hash, action='static', defer_input=True)
    session.charge = False
    session.mount_metadata = fingerprint_metadata() or {}
    actual = {}
    started = time.monotonic()
    phase_started, phase_reads = started, selection_reads
    probe_processes = 0
    def finish_phase(name, processes=0):
        nonlocal phase_started, phase_reads
        now = time.monotonic()
        actual[name] = {'scanned_files': session.reads - phase_reads,
                        'elapsed_seconds': now - phase_started, 'processes': processes}
        policy.record_validation_usage(root, ctx, ticket, actual)
        phase_started, phase_reads = now, session.reads
        from project_inventory import fingerprint_metadata
        session.mount_metadata = fingerprint_metadata() or {}
    def execute(command):
        try:
            proc = subprocess.run(command, cwd=root, capture_output=True, text=True, errors='replace', timeout=timeout)
            return {'returncode': proc.returncode, 'stdout': proc.stdout, 'stderr': proc.stderr, 'executed': True}
        except FileNotFoundError as exc:
            return {'returncode': None, 'stdout': '', 'stderr': str(exc), 'executed': False}
        except subprocess.TimeoutExpired as exc:
            def text(value):
                return value.decode(errors='replace') if isinstance(value, bytes) else value or ''
            return {'returncode': None, 'stdout': text(exc.stdout), 'stderr': text(exc.stderr) or str(exc), 'executed': True}
        except (OSError, subprocess.SubprocessError) as exc:
            return {'returncode': None, 'stdout': '', 'stderr': str(exc), 'executed': False}
    try:
        if probes:
            from verification_tools import bind_environment
            results = [dict(execute(probe['argv']), argv=probe['argv']) for probe in probes]
            probe_processes = sum(bool(result['executed']) for result in results)
            inspection = bind_environment(inspection, results)
        snapshot = _input_snapshot(root, ctx, declared, session)
        environment = _static_environment(root, argv, session, inspection, declared)
        for path, frozen in selection_files.items():
            current = session.get(Path(path))
            if {name: current.get(name) for name in frozen} != frozen:
                raise ContextError('工具选择读取后的配置/依赖已变化，拒绝启动基于旧配置分类的命令')
        binding = {'identity_hash': _digest(evidence_identity(ctx)), 'action': 'static', 'argv': list(argv),
                   'cwd': '.', 'inputs': snapshot['files'],
                   'environment': {key: value for key, value in environment.items() if key != 'tokens'}}
        input_hash = _digest(binding)
        finish_phase('pre_evidence', probe_processes)
        ticket = policy.bind_validation_input(root, ctx, ticket, input_hash)
        prior = next(((path, row) for path, row in reversed(_static_rows(root, ctx))
                      if row.get('argv') == list(argv)), None)
        if (prior and prior[1].get('status') == 'PASS' and not prior[1].get('policy_notice')
                and prior[1].get('input_hash') == input_hash and prior[1].get('input_tokens') == snapshot['tokens']
                and prior[1].get('environment_tokens') == environment['tokens']):
            policy.settle_validation(root, ctx, ticket, actual, status='PASS', evidence={'reused_evidence': str(prior[0])})
            session.save()
            result = _static_result(prior[1], prior[0], reused=True)
            result['read_cost'] = {'content_reads': session.reads + reuse_read_cost.get('content_reads', 0),
                                   'cache_hits': session.hits, 'metadata_entries': session.metadata}
            result['selection_read_cost'] = selection_cost
            return result
    except (ValueError, OSError) as exc:
        actual['pre_evidence'] = {'scanned_files': session.reads - selection_reads, 'elapsed_seconds': time.monotonic() - started,
                                  'processes': probe_processes}
        policy.cancel_validation(root, ctx, ticket, actual_stages=actual, root_cause=str(exc))
        session.save()
        raise
    row = {'schema': 1, 'kind': 'command-evidence', 'execution_context': evidence_identity(ctx),
           **binding, 'input_hash': input_hash, 'input_tokens': snapshot['tokens'],
           'environment_tokens': environment['tokens'], 'declared_inputs': declared,
           'inspection': inspection, 'selection_read_cost': selection_cost,
           'checked_file_count': inspection.get('checked_file_count'),
           'budget_reservation': ticket, 'started_at': time.time()}
    output = execute(inspection.get('execution_argv', list(argv))) if inspection['status'] == 'READY' else {
        'returncode': None, 'stdout': '', 'stderr': inspection.get('reason', ''), 'executed': False}
    process_status = 'PASS' if output['returncode'] == 0 else ('FAIL' if output['returncode'] is not None else
        'TOOL_ERROR' if output['executed'] else 'ENV_UNAVAILABLE')
    if inspection.get('environment', {}).get('container') and output['returncode'] in (125, 126, 127):
        process_status = 'ENV_UNAVAILABLE'
    row.update(status=process_status, process_status=process_status, result=output, executed=output['executed'],
               execution_argv=inspection.get('execution_argv', list(argv)), finalization_status='COMPLETE')
    phase = 'command'
    try:
        finish_phase('command', int(output['executed']))
        phase = 'post_evidence'
        after = _input_snapshot(root, ctx, declared, session)
        after_environment = _static_environment(root, argv, session, inspection, declared)
        if after != snapshot or after_environment != environment:
            raise ContextError('静态命令执行期间输入/环境变化（包括ABA），旧PASS不可复用')
        finish_phase('post_evidence')
        phase = 'cleanup'
        final = _input_snapshot(root, ctx, declared, session)
        if final != after or _static_environment(root, argv, session, inspection, declared) != after_environment:
            raise ContextError('静态取证收尾期间输入/环境变化')
        finish_phase('cleanup')
    except (ValueError, OSError) as exc:
        actual[phase] = {'scanned_files': session.reads - phase_reads, 'elapsed_seconds': time.monotonic() - phase_started,
                         'processes': int(phase == 'command' and output['executed'])}
        row.update(status='UNVERIFIED', finalization_status='UNVERIFIED', evidence_missing_reason=str(exc))
    row.update(finished_at=time.time(), elapsed_seconds=time.monotonic() - started,
               read_cost={'content_reads': session.reads + reuse_read_cost.get('content_reads', 0),
                          'cache_hits': session.hits, 'metadata_entries': session.metadata,
                          'unique_files': len(session.observed), 'external_tool_io': 'unknown'})
    try:
        session.save()
    except (ValueError, OSError) as exc:
        row.update(status='UNVERIFIED', finalization_status='UNVERIFIED', evidence_missing_reason=str(exc))
    try:
        policy.settle_validation(root, ctx, ticket, actual, status=row['status'],
            root_cause=row.get('evidence_missing_reason') or (output['stderr'] if process_status != 'PASS' else None),
            evidence={'result': output, 'executed': output['executed'], 'process_status': process_status,
                      'finalization_status': row['finalization_status'], 'external_tool_io': 'unknown'},
            observations={'unique_files': len(session.observed), 'metadata_entries': session.metadata,
                          'cache_hits': session.hits, 'tool_objects': inspection.get('checked_file_count') or 0})
    except (ValueError, OSError) as exc:
        row['policy_notice'] = {'status': getattr(exc, 'status', 'UNVERIFIED'), 'error': str(exc)}
        row['finalization_status'] = 'UNVERIFIED'
    row['checksum'] = _digest(row)
    path = _context_path(root, ctx['task_id']).with_name('static-' + str(uuid.uuid4()) + '.json')
    _atomic_json(root, path, row)
    return _static_result(row, path)


def _referenced_inputs(root, ctx, report):
    """动作回执引用已有静态输入事实；禁止递归引用、跨任务或缺少校验和。"""
    reference = report.get('inputs_ref')
    if reference is None:
        return report.get('inputs'), report.get('declared_inputs')
    if not isinstance(reference, dict) or set(reference) != {'evidence_file', 'checksum'}:
        raise ContextError('inputs_ref 必须给出 evidence_file/checksum')
    path = Path(reference['evidence_file'])
    path = path if path.is_absolute() else root / path
    _safe_inside(root, path)
    source = json.loads(path.read_text())
    checksum = _digest({key: value for key, value in source.items() if key != 'checksum'})
    if (source.get('checksum') != reference['checksum'] or source.get('checksum') != checksum
            or source.get('execution_context') != evidence_identity(ctx)
            or source.get('kind') != 'command-evidence' or not isinstance(source.get('inputs'), dict)):
        raise ContextError('inputs_ref 来源不是本任务可信的输入快照')
    if report.get('inputs') is not None and report['inputs'] != source['inputs']:
        raise ContextError('inputs_ref 与重复 inputs 不一致')
    return source['inputs'], source.get('declared_inputs', list(source['inputs']))


def _delivery_facts(root, ctx, supplied):
    """交付事实与当前取证是否完成分开；仅消费回执，不再次执行动作。"""
    facts = {}
    for action in ('commit', 'push', 'deploy'):
        if action not in supplied:
            continue
        try:
            path = Path(supplied[action])
            path = path if path.is_absolute() else root / path
            _safe_inside(root, path)
            report = json.loads(path.read_text())
            if (report.get('execution_context', {}).get('task_id') != ctx['task_id']
                    or report.get('action', action) != action or report.get('status') != 'PASS'):
                continue
            if report.get('checksum') and report['checksum'] != _digest({k: v for k, v in report.items() if k != 'checksum'}):
                continue
            result, receipt = report.get('result', {}), report.get('receipt', {})
            process_ok = (isinstance(report.get('argv'), list) and bool(report['argv']) and
                type(result.get('returncode')) is int and result['returncode'] == 0 and
                isinstance(result.get('stdout'), str) and isinstance(result.get('stderr'), str))
            provider_ok = (receipt.get('status') in ('success', 'successful', 'succeeded', 'passed', 'deployed', 'committed', 'pushed')
                and any(isinstance(receipt.get(key), str) and receipt[key].strip() for key in ('id', 'url', 'sha', 'run_id')))
            if process_ok or provider_ok:
                facts[action] = {'delivered': True, 'evidence_file': str(path), 'receipt': receipt,
                                 'returncode': result.get('returncode'), 'finalization_status': 'UNVERIFIED'}
        except (OSError, ValueError, TypeError):
            continue
    return facts


def _read_evidence(root, ctx, filename, action, allow_failure=False, read_cost=None):
    path = Path(filename)
    if not path.is_absolute():
        path = root / path
    _safe_inside(root, path)
    report = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(report, dict) or report.get("execution_context") != evidence_identity(ctx):
        raise ContextError(f"{action} 证据不属于当前任务 revision")
    if report.get("action", action) != action:
        raise ContextError("证据动作与授权检查不一致")
    inputs, declared_inputs = _referenced_inputs(root, ctx, report)
    if not isinstance(inputs, dict):
        raise ContextError(f'{action} 证据缺少真实 inputs')
    session = _FingerprintSession(root, ctx, action=action)
    try:
        current = _input_snapshot(root, ctx, declared_inputs or list(inputs), session)
        if current['files'] != inputs:
            raise ContextError(f'{action} 证据缺少真实 inputs 或代码已经变化')
        if action == 'static':
            if report.get('input_tokens') is not None and current['tokens'] != report['input_tokens']:
                raise ContextError('静态检查后文件身份已变化，旧PASS不可复用')
            actual_environment = _static_environment(root, report['argv'], session, report.get('inspection'),
                                                     report.get('declared_inputs', list(inputs)))
            if 'environment_tokens' in report:
                if report['environment_tokens'] != actual_environment['tokens']:
                    raise ContextError('静态检查后工具/配置文件身份已变化，旧PASS不可复用')
                actual_environment = {key: value for key, value in actual_environment.items() if key != 'tokens'}
            if report.get('environment') != actual_environment:
                raise ContextError('静态检查工具/环境/配置/依赖已变化，旧证据不可冒充当前执行')
    finally:
        session.save()
        if read_cost is not None:
            read_cost.update(content_reads=session.reads, cache_hits=session.hits,
                             metadata_entries=session.metadata, unique_files=len(session.observed))
    if action == "static":
        if (report.get("kind") != "command-evidence" or not report.get("argv") or
                report.get("checksum") != _digest({k: v for k, v in report.items() if k != "checksum"})):
            raise ContextError("static 需要实际命令结果，不能仅声明 PASS")
        if report.get("policy_notice"):
            raise policy.PolicyError(report["policy_notice"]["status"], "静态进程结果已保留，但策略/预算尚未核验", original_error=report)
        binding = {key: report.get(key) for key in ("identity_hash", "action", "argv", "cwd", "inputs", "environment")}
        latest = next((row for _, row in reversed(_static_rows(root, ctx)) if row.get('argv') == report['argv']), None)
        if latest and latest.get('input_hash') == report.get('input_hash') and latest.get('status') != report.get('status'):
            raise ContextError('同命令已有较新的失败，不能复用旧PASS')
        if report.get("input_hash") != _digest(binding) or report.get("identity_hash") != _digest(evidence_identity(ctx)):
            raise ContextError("静态证据实际命令/输入摘要不一致")
        result = report.get("result", {})
        if not isinstance(result.get("stdout"), str) or not isinstance(result.get("stderr"), str):
            raise ContextError("静态证据缺少真实命令输出")
        status, returncode = report.get("status"), result.get("returncode")
        successful = status == "PASS" and type(returncode) is int and returncode == 0
        failed = status == "FAIL" and type(returncode) is int and returncode != 0
        unavailable = status in ("TOOL_ERROR", "ENV_UNAVAILABLE") and (returncode is None or type(returncode) is int)
        if successful and _pending_static_failures(root, ctx):
            raise policy.PolicyError('UNVERIFIED', '仍有未解决的静态检查失败，不能以另一命令PASS隐藏',
                                     original_errors=_pending_static_failures(root, ctx))
        if not successful and not failed and not unavailable:
            raise ContextError("静态证据缺少已结束的真实结果，或结论与退出码不一致")
        if not successful and not allow_failure:
            raise policy.PolicyError("FAIL" if failed else "UNVERIFIED", "静态检查未通过或工具不可用", original_error=report)
    else:
        checks = report.get("checks")
        if report.get("status") not in ("PASS", "FAIL") or not isinstance(checks, list) or not checks:
            raise ContextError(f"{action} 缺少真实逐项检查结果")
        actual = []
        for check in checks:
            if not isinstance(check, dict):
                raise ContextError("检查项必须为结构化记录")
            if check.get("status") == "NA":
                if not isinstance(check.get("reason"), str) or not check["reason"].strip():
                    raise ContextError("NA 检查必须说明不适用原因")
                continue
            evidence = check.get("evidence")
            if (check.get("status") not in ("PASS", "FAIL") or not isinstance(evidence, list) or not evidence or
                    any(not isinstance(item, str) or not item.strip() for item in evidence)):
                raise ContextError(f"{action} 需要实际检查证据，不能仅声明结论")
            actual.append(check)
        if not actual or (action == "review" and not any(item.get("kind") == "code-review" for item in actual)):
            raise ContextError("缺少实际执行的检查，NA 不能替代审查")
        findings = report.get("findings", [])
        if not isinstance(findings, list):
            raise ContextError("findings 必须为数组")
        unresolved = False
        for item in findings:
            if not isinstance(item, dict) or not all(isinstance(item.get(key), str) and item[key].strip()
                    for key in ("id", "severity", "status")):
                raise ContextError("发现缺少 id/severity/status")
            evidence = item.get("evidence")
            evidence = [evidence] if isinstance(evidence, str) else evidence
            if not isinstance(evidence, list) or not evidence or any(not isinstance(value, str) or not value.strip() for value in evidence):
                raise ContextError("发现必须附带实际证据")
            status = item["status"].lower()
            if status == "accepted":
                if (item.get("kind") != "improvement" or item["severity"].lower() not in ("minor", "suggestion") or
                        not isinstance(item.get("reason"), str) or not item["reason"].strip()):
                    raise ContextError("仅有原因和证据的 Minor/Suggestion 纯优化可接受，错误不能改标 accepted")
            elif status not in ("fixed", "resolved", "closed"):
                unresolved = True
        failed = unresolved or any(item["status"] == "FAIL" for item in actual)
        if failed and report["status"] != "FAIL":
            raise ContextError("发现/检查实际失败，不能把报告结论标为 PASS")
        if (failed or report["status"] == "FAIL") and not allow_failure:
            raise policy.PolicyError("FAIL", f"{action} 仍未通过质量门", original_error=report)
    return report


def _ledger_run(root, ctx, run_id, env_id, ledger_root=None):
    from test_ledger import load, environment_hash
    ledger = Path(ledger_root or root).resolve()
    rows = load(root, ledger)
    row = next((item for item in rows if item.get("kind") == "run" and item.get("run_id") == run_id), None)
    if row is None or row.get("execution_context") != evidence_identity(ctx):
        raise ContextError("run_id 不属于当前实质任务范围")
    if not env_id or row.get("env_id") != env_id or row.get("environment_hash") != environment_hash():
        raise ContextError("运行环境与实跑记录不一致")
    latest = next((item for item in reversed(rows) if item.get("kind") == "run" and item.get("key") == row["key"]), None)
    if latest is None or latest["run_id"] != run_id:
        raise ContextError("不能复用同命令较新的失败之前的旧记录")
    return row


def verify_full_evidence(root, ctx, filename, env_id):
    """全量以实际 suite 清单及 full 账本验真，不把 targeted scope 改名为 full。"""
    from test_ledger import stable_pass, tree_snapshot
    from test_scope import is_test
    policy.require_action(ctx, "full-regression")
    manifest = policy.test_manifest_binding(root, ctx["version"], ctx["build_id"], ctx["test_manifest"]["path"])[1]
    if manifest.get("unit_applicability") is not None:
        # 全部正式用例 browser_only：无单测 suite 可核；test_manifest_binding 已按验收基线事实验证该声明。
        return {"kind": "full-verification", "status": "NOT_APPLICABLE", "execution_context": evidence_identity(ctx),
                "applicability": dict(manifest["unit_applicability"], paths=[manifest["acceptance_baseline"]["path"]]),
                "run_ids": [], "tests": [], "unmapped": [], "unrunnable": [], "minor": False}
    report = _read_evidence(root, ctx, filename, "full-regression")
    discovered = sorted(set(manifest["acceptance_tests"]) | {path for path in manifest["dependencies"] if is_test(path)})
    if sorted(report.get("tests", [])) != discovered:
        raise ContextError("版本全量清单必须精确覆盖冻结验收用例及必要测试依赖")
    suites = report.get("suites")
    if not isinstance(suites, list) or not suites:
        raise ContextError("全量证据缺少完整 suite/run-id 清单")
    covered, ids, names = set(), set(), set()
    snapshots = {}
    for suite in suites:
        if not isinstance(suite, dict) or not suite.get("name") or suite["name"] in names:
            raise ContextError("full suite 名称必须非空且唯一")
        names.add(suite["name"])
        row = _ledger_run(root, ctx, suite.get("run_id"), env_id, report.get("ledger_root"))
        if row["run_id"] in ids or row.get("scope") != "version" or not stable_pass(row):
            raise ContextError("版本全量要求每套最新真实 PASS，不接受系统 full/CARRIED/ERROR/重复 run")
        binding = row.get("scope_binding", {}).get("plan", {})
        if binding.get("kind") != "version" or binding.get("manifest") != manifest:
            raise ContextError("版本全量实跑账本未绑定当前冻结验收清单")
        if row.get("command") != suite.get("command"):
            raise ContextError("suite 命令与实跑 argv 不一致")
        actual_cwd = row.get("context", {}).get("cwd")
        declared_cwd = suite.get("cwd", ".")
        if actual_cwd not in (declared_cwd, str((root / declared_cwd).resolve())):
            raise ContextError("suite cwd 与实跑目录不一致")
        key = (tuple(row["inputs"]), tuple(binding.get("validation_files", [])))
        if key not in snapshots:
            snapshots[key] = tree_snapshot(root, row["inputs"], paths=binding.get("validation_files"))
        if snapshots[key]["hash"] != row.get("after_hash"):
            raise ContextError("版本全量实跑后的代码/资源/显式输入已经变化")
        tests = suite.get("tests")
        if not isinstance(tests, list) or any(path not in discovered for path in tests):
            raise ContextError("suite tests 不属于真实测试清单")
        covered.update(tests)
        ids.add(row["run_id"])
    if covered != set(discovered):
        raise ContextError("suite 实跑清单没有覆盖全部测试")
    return {"kind": "full-verification", "status": "PASS", "execution_context": evidence_identity(ctx),
            "run_ids": sorted(ids), "tests": discovered, "unmapped": [], "unrunnable": [], "minor": False}


def _equivalent_inputs(root, ctx, run_id, env_id, review_evidence, ledger_root=None):
    from test_ledger import tree_snapshot
    policy.require_action(ctx, "equivalent-evidence")
    policy.require_action(ctx, "related-test")
    if not review_evidence:
        raise ContextError("预定义等价路径需要已有适用审查，不自动补派审查")
    row = _ledger_run(root, ctx, run_id, env_id, ledger_root)
    if (row.get("status") != "ERROR" or row.get("exit_code") != 0 or
            row.get("failure_kind") not in ("TOOL_ERROR", "TREE_CHANGED", "ENV_UNAVAILABLE")):
        raise ContextError("等价路径仅接受实跑 exit0 的原工具错误，业务 FAIL 不可替代")
    selection_plan = (row.get('scope_binding') or {}).get('plan', {})
    snapshot = tree_snapshot(root, row["inputs"], paths=selection_plan.get('validation_files'))
    if snapshot["hash"] != row.get("before_hash") or snapshot["files"] != row.get("files"):
        raise ContextError("等价证据要求当前代码/资源/显式输入与原实跑完全一致")
    review = _read_evidence(root, ctx, review_evidence, "review")
    # 完整树摘要由账本提供；审查还必须覆盖真实选中源码/测试/显式输入。
    selection = (row.get("scope_binding") or {}).get("item", {})
    required = set(selection.get("sources", [])) | set(selection.get("tests", [])) | set(row["inputs"])
    if not required <= set(review["inputs"]):
        raise ContextError("已有审查未覆盖原运行的源码/测试/显式输入")
    return row, snapshot, review


def record_equivalent(root, execution_context, original_run_id, env_id, review_evidence, ledger_root=None):
    """唯一预定义等价路径；写独立 alternative，原 ERROR 行永不改写。"""
    root = _root(root)
    ctx = load_context(root, execution_context)
    row, snapshot, review = _equivalent_inputs(root, ctx, original_run_id, env_id, review_evidence, ledger_root)
    record = {"schema": 1, "kind": "alternative-evidence", "status": "EQUIVALENT",
        "execution_context": evidence_identity(ctx), "authorization_identity_hash": identity_hash(ctx),
        "original_run_id": original_run_id, "original_error_hash": _digest(row), "original_error": row,
        "source_tree_hash": snapshot["hash"], "env_id": env_id, "ledger_root": str(ledger_root or root),
        "review_evidence": str(review_evidence), "review_hash": _digest(review), "created_at": time.time()}
    record["checksum"] = _digest(record)
    path = _context_path(root, ctx["task_id"]).with_name("equivalent-" + original_run_id + ".json")
    _atomic_json(root, path, record)
    return {"status": "EQUIVALENT", "evidence_file": str(path), "original_run_id": original_run_id,
            "original_status": row["status"]}


def _verify_equivalent(root, ctx, filename, scope_file, scope_hash, run_ids, env_id):
    from test_ledger import read_scope
    path = Path(filename)
    path = path if path.is_absolute() else root / path
    _safe_inside(root, path)
    alternative = json.loads(path.read_text(encoding="utf-8"))
    if (alternative.get("kind") != "alternative-evidence" or alternative.get("status") != "EQUIVALENT" or
            alternative.get("execution_context") != evidence_identity(ctx) or
            alternative.get("checksum") != _digest({key: value for key, value in alternative.items() if key != "checksum"})):
        raise ContextError("等价证据结构/身份无效")
    row, snapshot, review = _equivalent_inputs(root, ctx, alternative["original_run_id"], env_id,
        alternative["review_evidence"], alternative.get("ledger_root"))
    if _digest(row) != alternative["original_error_hash"] or _digest(review) != alternative["review_hash"]:
        raise ContextError("原错误或既有审查证据已变化")
    plan = read_scope(root, scope_file, scope_hash, _context_path(root, ctx["task_id"]))
    binding = row.get("scope_binding") or {}
    if (list(run_ids) != [row["run_id"]] or binding.get("plan") != plan or
            plan["runs"] != [binding.get("item")] or row.get("scope_hash") != scope_hash):
        raise ContextError("预定义等价路径仅覆盖精确单运行 scope，不能遮蔽其他失败或未执行项")
    return {"kind": "alternative-verification", "status": "EQUIVALENT", "execution_context": evidence_identity(ctx),
        "run_ids": list(run_ids), "original_error": row, "alternative_evidence": str(path), "scope_hash": scope_hash,
        "unmapped": plan["unmapped"], "unrunnable": plan["unrunnable"], "minor": bool(plan["unmapped"])}


def _finished_test_runs(root, ctx, plan, run_ids, env_id):
    """只读测试任务可结束并报告 FAIL/UNVERIFIED，不以修复作为完成动作的前提。"""
    from test_ledger import tree_snapshot, evidence_hash
    rows, actual = [], []
    snapshots = {}
    for run_id in run_ids:
        row = _ledger_run(root, ctx, run_id, env_id)
        binding = row.get("scope_binding") or {}
        if binding.get("plan") != plan or row.get("scope_hash") != plan["scope_hash"]:
            raise ContextError("检测结果未绑定当前精确范围")
        if row.get("status") not in ("PASS", "FAIL", "ERROR", "CARRIED"):
            raise ContextError("测试尚未结束，不能登记动作完成")
        key = tuple(row["inputs"])
        if key not in snapshots:
            snapshots[key] = tree_snapshot(root, row["inputs"], paths=plan.get('validation_files'))
        expected_hash = evidence_hash(row) if row["status"] in ("PASS", "CARRIED") else row.get("after_hash") or row["before_hash"]
        if snapshots[key]["hash"] != expected_hash:
            raise ContextError("测试结束后源码/输入已变化，检测结论须保留原范围不能冒充当前结果")
        actual.append(_digest(binding.get("item")))
        rows.append(row)
    if sorted(actual) != sorted(_digest(item) for item in plan["runs"]):
        raise ContextError("run_ids 未精确覆盖已请求测试，不能把未执行项标完成")
    if not any(row["status"] in ("FAIL", "ERROR") for row in rows):
        raise ContextError("没有已结束的失败/工具错误记录，不能把未执行项归为业务 FAIL")
    verdict = "UNVERIFIED" if any(row["status"] == "ERROR" for row in rows) else "FAIL"
    return {"kind": "test-execution-result", "status": verdict, "action_completed": True,
            "execution_context": evidence_identity(ctx), "scope_hash": plan["scope_hash"],
            "run_ids": list(run_ids), "original_runs": rows, "unmapped": plan["unmapped"],
            "unrunnable": plan["unrunnable"], "minor": bool(plan["unmapped"])}


def check_completion(root, execution_context, scope_file=None, scope_hash=None, env_id=None,
                     run_ids=(), review_name=None, pending_authorizations=(), static_evidence=None,
                     review_evidence=None, action_evidence=None, full_evidence=None, equivalent_evidence=None):
    """只核验本任务已授权证据；未请求项不是 PASS、失败或欠账。"""
    root = _root(root)
    ctx = load_context(root, execution_context)
    allowed = set(ctx["allowed_actions"])
    restricted = policy.completion_restrictions(ctx)
    diagnostic_only = ctx["task_scope"]["kind"] in ("review", "test") and "implement" not in allowed
    development = ctx["task_scope"]["kind"] == "development" and "implement" in allowed
    expected_actions = set(policy.SCOPE_ACTIONS[ctx["task_scope"]["kind"]])
    command_name = next((name for name, alias in ALIASES.items() if alias == ctx["entry"]), ctx["entry"])
    expected_actions.update(policy.COMMAND_ACTIONS.get(command_name, ()))
    limited = bool(restricted & expected_actions)
    checks = {action: ("AUTHORIZED" if action in {"document", "commit", "push", "deploy", "equivalent-evidence"}
                       else "UNVERIFIED") if action in allowed else
                       ("SKIPPED_BY_REQUEST" if action in restricted else "NOT_REQUESTED")
              for action in policy.OPTIONAL_ACTIONS | {"static"}}
    result = dict(_result(root, ctx), completed=False, ready=False, action_completed=False,
                  quality_verdict="UNVERIFIED", quality_status="UNVERIFIED", status="UNVERIFIED", checks=checks,
                  development_completed=False, ready_for_release=False,
                  completion_kind="limited" if limited else ("diagnostic" if diagnostic_only else "development"),
                  skipped_actions=sorted(restricted - allowed),
                  not_requested_actions=sorted(policy.OPTIONAL_ACTIONS - allowed - restricted))
    supplied = {policy.canonical_action(key): value for key, value in (action_evidence or {}).items()}
    result['delivery_facts'] = _delivery_facts(root, ctx, supplied)
    result['evidence_files'] = {**supplied, **({'static': str(static_evidence)} if static_evidence else {}),
                                **({'review': str(review_evidence)} if review_evidence else {})}
    result['finalization_status'] = 'UNVERIFIED'
    try:
        required = policy.SCOPE_ACTIONS["development"] - restricted if development else set()
        if not required <= allowed:
            raise ContextError("开发完成必须保留 implement/static/related-test；减权须有真实用户例外来源")
        # 可选流程的未授权提示不阻止普通任务收口；已授权动作自身等待才是阻塞。
        pending = [item for item in pending_authorizations if policy.canonical_action(item) in allowed]
        if pending:
            return dict(result, status="BLOCKED_AUTHORIZATION", pending_authorizations=pending)
        if "static" in allowed:
            if not static_evidence:
                raise ContextError("完成需要 --static-evidence 的实际静态命令证据")
            result["static"] = _read_evidence(root, ctx, static_evidence, "static", allow_failure=diagnostic_only)
            static_status = result["static"]["status"]
            result['static_syntax_only'] = result['static'].get('inspection', {}).get('syntax_only', False)
            result['checked_file_count'] = result['static'].get('checked_file_count')
            result['fingerprint_input_count'] = len(result['static'].get('inputs', {}))
            result['unit_tests_executed'] = False
            checks["static"] = static_status if static_status in ("PASS", "FAIL") else "UNVERIFIED"
        verification = None
        if "full-regression" in allowed:
            frozen = ctx.get("test_manifest")
            if not full_evidence and not (isinstance(frozen, dict) and ctx.get("build_id") and policy.test_manifest_binding(
                    root, ctx["version"], ctx["build_id"], frozen["path"])[1].get("unit_applicability") is not None):
                raise ContextError("全量回归需要 --full-evidence 的真实 suite/run-id 清单")
            full = verify_full_evidence(root, ctx, full_evidence, env_id)
            result["full_regression"] = full
            checks["full-regression"] = full["status"]
        if "related-test" in allowed:
            from test_ledger import verify_scope, read_scope
            if not scope_file or not scope_hash or not env_id:
                raise ContextError("已授权测试需要 scope-file/scope-hash/env-id 与当前全部 run-id")
            plan = read_scope(root, scope_file, scope_hash, execution_context)
            result.update(unmapped=plan.get("unmapped", []), unrunnable=plan.get("unrunnable", []),
                          scope_hash=scope_hash, run_ids=list(run_ids), env_id=env_id)
            try:
                verification = verify_scope(root, scope_file, scope_hash, list(run_ids), env_id,
                                            execution_context=execution_context)
            except ValueError as original_error:
                if getattr(original_error, "status", None) in ("BUDGET_EXCEEDED", "UNAUTHORIZED") or str(original_error).startswith("BUDGET_EXCEEDED"):
                    raise
                if equivalent_evidence:
                    verification = _verify_equivalent(root, ctx, equivalent_evidence, scope_file, scope_hash, run_ids, env_id)
                else:
                    try:
                        ended = _finished_test_runs(root, ctx, plan, run_ids, env_id)
                    except ValueError:
                        raise original_error
                    if not diagnostic_only:
                        raise policy.PolicyError(ended["status"], "实际测试未通过开发质量门",
                                                 original_runs=ended["original_runs"]) from original_error
                    verification = ended
            if verification.get("execution_context") != evidence_identity(ctx):
                raise ContextError("测试证据不属于当前任务范围/核验策略")
            result.update(verification=verification, unmapped=verification.get("unmapped", []),
                          run_ids=verification.get("run_ids", []), scope_hash=scope_hash, env_id=env_id)
            checks["related-test"] = verification.get("status", "UNVERIFIED")
            accepted = {"PASS", "CARRIED", "EQUIVALENT"}
            if verification.get("status") == "NOT_APPLICABLE":
                applicability = verification.get("applicability", {})
                if (applicability.get("status") != "NOT_APPLICABLE" or not policy._text(applicability.get("reason"))
                        or not isinstance(applicability.get("paths"), list) or not applicability["paths"]):
                    raise ContextError("测试不适用必须给出当前路径及无可测试行为的具体依据")
                accepted.add("NOT_APPLICABLE")
                result["applicability"] = applicability
            if diagnostic_only and verification.get("action_completed"):
                accepted.update(("FAIL", "UNVERIFIED"))
            if verification.get("status") not in accepted or verification.get("unrunnable"):
                raise policy.PolicyError(verification.get("status", "UNVERIFIED"), "授权测试未通过")
            action = "related-test"
            checks[action] = verification["status"]
            if verification["status"] == "EQUIVALENT":
                checks["equivalent-evidence"] = "EQUIVALENT"
            if "related-test" in allowed:
                checks["related-test"] = verification["status"]
            result['unit_tests_executed'] = bool(verification.get('run_ids'))
            result.update(verification=verification, minor=bool(verification.get("minor")),
                          unmapped=verification.get("unmapped", []), scope_hash=scope_hash,
                          run_ids=verification["run_ids"], env_id=env_id)
        if "review" in allowed:
            if review_evidence:
                result["review"] = _read_evidence(root, ctx, review_evidence, "review", allow_failure=diagnostic_only)
            elif "full-cvl" in allowed and supplied.get("full-cvl"):
                report = _read_evidence(root, ctx, supplied["full-cvl"], "full-cvl", allow_failure=diagnostic_only)
                if not any(item.get("kind") == "code-review" for item in report["checks"]):
                    raise ContextError("full-cvl 证据缺少实际 code-review 检查")
                result["review"] = report  # 同 scope 质量审查只执行一次。
            elif review_name and env_id:
                from test_ledger import review_delta
                review = review_delta(root, review_name, env_id, execution_context=execution_context)
                if (review.get("execution_context") != evidence_identity(ctx) or review.get("code_changed") is not False
                        or review.get("requires_verification")):
                    raise ContextError("审查基线不属于当前范围或代码已变化")
                if verification and (review.get("scope_hash") != scope_hash or
                        sorted(review.get("run_ids", [])) != sorted(verification.get("run_ids", []))):
                    raise ContextError("审查与当前 scope/run_ids 不一致")
                result["review"] = review
            else:
                raise ContextError("已授权审查需要 review-evidence 或当前 ledger review-name")
            checks["review"] = result["review"].get("status", "PASS")
        for action in sorted(allowed & {"full-cvl", "docs-audit", "live-tests", "migration-rehearsal",
                                         "deployment-tool-development"}):
            if not supplied.get(action):
                raise ContextError(f"已授权 {action} 需要 --action-evidence {action}=FILE")
            result[action] = _read_evidence(root, ctx, supplied[action], action, allow_failure=diagnostic_only)
            checks[action] = result[action]["status"]
        pending_actions = []
        for action in (name for name in ("commit", "push", "deploy") if name in allowed):
            if action not in supplied:
                pending_actions.append(action)
                continue
            receipt = _read_evidence(root, ctx, supplied[action], action)
            execution = receipt.get("result", {})
            command = receipt.get("argv")
            actual_command = (isinstance(command, list) and bool(command) and
                execution.get("returncode") == 0 and isinstance(execution.get("stdout"), str) and
                isinstance(execution.get("stderr"), str))
            provider_receipt = receipt.get("receipt", {})
            actual_receipt = (isinstance(provider_receipt, dict) and
                provider_receipt.get("status") in ("success", "successful", "succeeded", "passed", "deployed", "committed", "pushed") and
                any(isinstance(provider_receipt.get(key), str) and provider_receipt[key].strip()
                    for key in ("id", "url", "sha", "run_id")))
            if not actual_command and not actual_receipt:
                raise ContextError(f"{action} 需要实际工具结果/提供方 receipt，AUTHORIZED 不等于已执行")
            result[action] = receipt
            checks[action] = "PASS"
            if action in result['delivery_facts']:
                result['delivery_facts'][action]['finalization_status'] = 'COMPLETE'
        result["pending_actions"] = pending_actions
        if "implement" in allowed or "document" in allowed:
            result.update(completion_obligations(root, execution_context))
        else:
            result.update(obligations=[], blocking_obligations=[], external_obligations=[], diagnostics=[])
        if result["blocking_obligations"]:
            return dict(result, status="BLOCKED_OBLIGATIONS", error="本任务新增族登记问题尚未闭环")
        if identity_hash(load_context(root, execution_context)) != identity_hash(ctx):
            raise ContextError("核验期间策略 revision 已变化，请读取当前上下文")
        verdict = verification["status"] if verification else "PASS"
        if verdict == "PASS" and checks.get("full-regression") == "NOT_APPLICABLE":
            verdict = "NOT_APPLICABLE"  # 版本单测不适用（全 browser_only）不能显示为单测通过。
        if "FAIL" in checks.values():
            verdict = "FAIL"
        if diagnostic_only and "UNVERIFIED" in checks.values():
            verdict = "UNVERIFIED"
        if limited and verdict not in ("FAIL", "UNVERIFIED"):
            verdict = "LIMITED"
        quality_complete = verdict in ("PASS", "CARRIED", "EQUIVALENT", "NOT_APPLICABLE") and not limited
        return dict(result, ready=True, ready_for_release=quality_complete and not diagnostic_only,
                    development_completed=development and quality_complete and not pending_actions,
                    status=verdict, action_completed=not pending_actions, terminal=not pending_actions,
                    action_status="PENDING_ACTIONS" if pending_actions else
                        ("TERMINATED" if verdict == "UNVERIFIED" else "COMPLETED"),
                    quality_verdict=verdict, quality_status=verdict,
                    finalization_status='PENDING_ACTIONS' if pending_actions else 'COMPLETE')
    except (ValueError, OSError) as exc:
        status = getattr(exc, 'status', 'UNVERIFIED')
        if development and status in ("FAIL", "UNVERIFIED", "ENV_UNAVAILABLE", "TOOL_ERROR"):
            result["next_actions"] = ["repair", "related-test"] if status == "FAIL" else ["resolve-verification", "related-test"]
            result["retry_scope"] = {"execution_context": str(execution_context), "task_id": ctx["task_id"],
                                     "write_set": ctx["write_set"], "scope_file": scope_file, "scope_hash": scope_hash}
        return dict(result, error=str(exc), status=status,
                    quality_verdict=status, quality_status=status,
                    finalization_status='BLOCKED_QUALITY' if status == 'FAIL' else 'UNVERIFIED',
                    diagnostic=getattr(exc, "details", {}))


def complete_context(root, execution_context, **evidence):
    root = _root(root)
    result = check_completion(root, execution_context, **evidence)
    if result["ready"] and result.get("pending_actions"):
        result.update(ready=False, completed=False, action_completed=False, status="PENDING_ACTIONS",
                      error="继续执行已授权动作并附实际回执；无需重新授权或重跑既有验证")
    with _task_lock(root, execution_context) as ctx:
        if result["identity_hash"] != identity_hash(ctx):
            result.update(ready=False, status="UNVERIFIED", error="完成期间上下文策略已修订")
        if result["ready"] and ctx["mode"] == "formal":
            result.update(ready=False, status="FORMAL_GATES_REQUIRED",
                          error="正式模式必须继续原正式门与归档流程；本任务完成门不替代 Sprint close")
        previously_completed = ctx["status"] == "completed"
        if result["ready"]:
            ctx["status"] = "completed"
            ctx["completed_at"] = time.time()
            result["completed"] = True
        elif previously_completed:
            ctx["status"] = "active"
            ctx.pop("completed_at", None)
        report = _context_path(root, ctx["task_id"]).with_name("completion.json")
        result["report"] = str(report)
        _atomic_json(root, report, result)
        if result["completed"] or previously_completed:
            _save(root, ctx)
        return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    for command in ("resolve", "route", "revise", "fork", "bind-sprint", "fork-version", "fork-test-build", "resolve-autopilot-root", "resolve-test-root", "verify-report-handoff", "plan-validation", "static", "equivalent", "check", "complete"):
        item = sub.add_parser(command)
        item.add_argument("--root", default=".")
        item.add_argument("--json", action="store_true")
        item.add_argument("--execution-context", required=command not in ("resolve", "resolve-autopilot-root", "resolve-test-root"))
        if command in ("resolve", "route"):
            item.add_argument("--entry", required=command == "resolve")
        if command == "resolve":
            item.add_argument("--version")
            item.add_argument("--sprint")
            item.add_argument("--since")
            item.add_argument("--acceptance", nargs="+", action="extend")
            item.add_argument("--task-scope", choices=tuple(policy.SCOPE_ACTIONS))
        if command in ("resolve", "revise"):
            item.add_argument("--write-set", "--add-write-set", dest="write_set", nargs="+", action="extend",
                              help="本任务写集路径；revise 默认只增量扩展（--add-write-set 为同义别名）")
            item.add_argument("--grant", action="append", default=[])
            item.add_argument("--authorization-source", type=json.loads)
            item.add_argument("--execution-budget", type=json.loads)
        if command == 'revise':
            item.add_argument('--verification-input', action='append')
            item.add_argument('--replace-write-set', action='store_true')
        if command in ("fork", "bind-sprint"):
            item.add_argument("--since")
            if command == 'fork':
                target = item.add_mutually_exclusive_group(required=True)
                target.add_argument('--sprint')
                target.add_argument('--child-key')
                item.add_argument('--write-set', nargs='+', action='extend')
            else:
                item.add_argument('--sprint', required=True)
        if command in ("resolve-autopilot-root", "resolve-test-root"):
            item.add_argument("--version", required=True)
            item.add_argument("--authorization-source", type=json.loads)
            item.add_argument("--existing-only", action="store_true")
        if command == "fork":
            item.add_argument("--allow-action", action="append")
        if command in ("fork-version", "fork-test-build"):
            item.add_argument("--version", required=True)
        if command == "fork-test-build":
            item.add_argument("--build-id", required=True)
            item.add_argument("--manifest", required=True)
        if command == "verify-report-handoff":
            item.add_argument("--version", required=True)
            item.add_argument("--run-id", required=True)
            item.add_argument("--soft", action="store_true", help="run 不匹配时返回 report_handoff=false 而非拒绝")
            item.add_argument("--route", action="store_true", help="通过后附带 route 结果（命令入口使用）")
        if command == "route":
            item.add_argument("--phase", choices=tuple(LIGHT_ACTIONS), default="route")
            item.add_argument("--action")
        if command == 'plan-validation':
            item.add_argument('--input', action='append', default=[])
        if command == "static":
            item.add_argument("--input", action="append", required=True)
            item.add_argument("--timeout", type=float, default=30)
            item.add_argument("argv", nargs=argparse.REMAINDER)
        if command == "equivalent":
            item.add_argument("--original-run-id", required=True)
            item.add_argument("--env-id", required=True)
            item.add_argument("--review-evidence", required=True)
            item.add_argument("--ledger-root")
        if command in ("check", "complete"):
            item.add_argument("--scope-file")
            item.add_argument("--scope-hash")
            item.add_argument("--env-id")
            item.add_argument("--run-id", action="append", default=[])
            item.add_argument("--review-name")
            item.add_argument("--static-evidence")
            item.add_argument("--full-evidence")
            item.add_argument("--equivalent-evidence")
            item.add_argument("--review-evidence")
            item.add_argument("--action-evidence", action="append", default=[])
            item.add_argument("--pending-authorization", action="append", default=[])
    args = parser.parse_args(argv)
    if getattr(args, "authorization_source", None) is not None:
        args.authorization_source = policy.with_request_id(args.root, args.authorization_source)
    code = 0
    try:
        if args.command == "resolve":
            result = resolve_context(args.root, args.entry, args.version, args.sprint,
                args.execution_context, args.since, args.write_set, args.acceptance,
                additional_grants=args.grant, authorization_source=args.authorization_source,
                execution_budget=args.execution_budget, task_scope=args.task_scope)
        elif args.command in ("resolve-autopilot-root", "resolve-test-root"):
            operation = resolve_autopilot_root if args.command == "resolve-autopilot-root" else resolve_test_root
            result = operation(args.root, args.version, args.execution_context, args.authorization_source, existing_only=args.existing_only)
        elif args.command == "verify-report-handoff":
            result = verify_report_handoff(args.root, args.execution_context, args.version, args.run_id, soft=args.soft)
            if args.route and result["report_handoff"]:
                result.update(route_context(args.root, result["root_context"], phase="route", entry=result["entry"]))
        elif args.command == "route":
            result = route_context(args.root, args.execution_context, args.phase, args.entry, args.action)
        elif args.command == "revise":
            result = revise_context(args.root, args.execution_context, args.write_set,
                additional_grants=args.grant, authorization_source=args.authorization_source,
                execution_budget=args.execution_budget, verification_inputs=args.verification_input,
                replace_write_set=args.replace_write_set)
        elif args.command in ("fork", "bind-sprint"):
            operation = fork_context if args.command == "fork" else bind_sprint
            if args.command == "fork":
                result = operation(args.root, args.execution_context, args.sprint, args.since,
                                   allowed_actions=args.allow_action, child_key=args.child_key, write_set=args.write_set)
            else:
                result = operation(args.root, args.execution_context, args.sprint, args.since)
        elif args.command == "fork-version":
            result = fork_version(args.root, args.execution_context, args.version)
        elif args.command == "fork-test-build":
            result = fork_test_build(args.root, args.execution_context, args.version, args.build_id, manifest=args.manifest)
        elif args.command == "equivalent":
            result = record_equivalent(args.root, args.execution_context, args.original_run_id,
                                       args.env_id, args.review_evidence, args.ledger_root)
        elif args.command == 'plan-validation':
            result = plan_validation(args.root, args.execution_context, args.input)
        elif args.command == "static":
            argv = args.argv[1:] if args.argv[:1] == ["--"] else args.argv
            result = run_static(args.root, args.execution_context, argv, args.input, args.timeout)
            code = 0 if result["status"] == "PASS" else 2
        else:
            operation = complete_context if args.command == "complete" else check_completion
            evidence = {}
            for value in args.action_evidence:
                action, separator, filename = value.partition("=")
                if not separator or not filename:
                    raise ContextError("action-evidence 必须为 ACTION=FILE")
                evidence[action] = filename
            result = operation(args.root, args.execution_context, scope_file=args.scope_file,
                scope_hash=args.scope_hash, env_id=args.env_id, run_ids=args.run_id,
                review_name=args.review_name, pending_authorizations=args.pending_authorization,
                static_evidence=args.static_evidence, review_evidence=args.review_evidence, action_evidence=evidence,
                full_evidence=args.full_evidence, equivalent_evidence=args.equivalent_evidence)
            code = 0 if result["ready"] else 2
    except (ValueError, OSError, subprocess.SubprocessError) as exc:
        result, code = {"status": getattr(exc, "status", "ERROR"), "error": str(exc),
                        "details": getattr(exc, "details", {}), "completed": False}, 2
    result.pop("context", None)  # CLI 只返路径/身份摘要，初始全清单留在 context.json。
    if args.command in ('static', 'check', 'complete'):
        # 完整事实在已有证据/完成报告内；默认终端只给结论、计数及引用。
        for key in ('identity', 'authorization_identity', 'identity_hash', 'input_hash', 'authorization_source'):
            result.pop(key, None)
        if isinstance(result.get('execution_context'), dict):
            result.pop('execution_context')
        for action in policy.ACTIONS:
            if isinstance(result.get(action), dict):
                value = result[action]
                result[action] = {key: value[key] for key in ('status', 'kind', 'finalization_status') if key in value}
        if isinstance(result.get('result'), dict):
            result['result'] = {key: result['result'][key] for key in ('returncode', 'executed') if key in result['result']}
        if isinstance(result.get('verification'), dict):
            result['verification'] = {key: value for key, value in result['verification'].items()
                                      if key not in ('execution_context', 'original_runs', 'original_error')}
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
