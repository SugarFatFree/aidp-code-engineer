#!/usr/bin/env python3
"""跨平台进程树控制与独占执行（仅标准库）。

- Tree.start / run_tee：启动子进程并能整树停止。
  · POSIX：新会话 + 进程组；停止时对整组发 TERM，grace 秒后 KILL（与历史行为一致）。
  · Windows：子进程加入 Job Object（KILL_ON_JOB_CLOSE）。停止 = TerminateJobObject 整树终止；
    持有 job 句柄的进程（exclusive 持锁 holder）若异常退出，内核也会杀掉整树，避免「锁已释放、命令仍在跑」。
  · Windows 子进程以挂起状态创建，加入 Job 后才恢复主线程，避免派生进程逃出 Job；
    正常完成时 release() 清除 KILL_ON_JOB_CLOSE，已关闭输出的后台进程与 POSIX 一样不被误杀。
- .cmd / .bat 只能经 cmd.exe 运行：Windows 下包装为 `cmd.exe /d /s /c "…"`，参数元字符由调用方先拒绝。
- exclusive：持 file_lock 独占锁运行命令；holder 进程在整条命令期间存活并持锁。
  取锁失败（他人持有）按 --busy-exit 退出且不执行命令；加锁机制出错退出 3，且同样不执行命令（无锁绝不继续）。
- run：超时整树停止，返回码对齐 GNU timeout：超时 124（TERM 后退出）/ 137（被 KILL）。

验证边界：POSIX 分支在 Linux 上真实执行；Windows 分支仅契约模拟（注入假 kernel32），不代表真机。
"""
from __future__ import annotations

import argparse
import errno
import os
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

_script_dir = str(Path(__file__).resolve().parent)
if _script_dir not in sys.path:
    sys.path.insert(0, _script_dir)

IS_WINDOWS = os.name == "nt"
CREATE_NEW_PROCESS_GROUP = 0x00000200
CREATE_SUSPENDED = 0x00000004
_JOB_OBJECT_EXTENDED_LIMIT_INFORMATION = 9
_JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000
_PROCESS_SET_QUOTA = 0x0100
_PROCESS_TERMINATE = 0x0001


def command_for_popen(argv, *, windows=None):
    """返回可交给 subprocess 的命令：Windows 上的 .cmd/.bat 包装为 cmd.exe 字符串命令行；其余原样。"""
    windows = IS_WINDOWS if windows is None else windows
    argv = [str(item) for item in argv]
    if windows and argv and argv[0].lower().endswith((".cmd", ".bat")):
        if any(any(char in item for char in '&|<>^%!"\r\n\x00') for item in argv):
            raise ValueError("批处理启动器路径或参数含 cmd 元字符，无法保证原样执行")
        from subprocess import list2cmdline
        comspec = os.environ.get("COMSPEC") or "cmd.exe"
        # /s 让 cmd 只剥去最外层一对引号，参数内的空格/中文/引号按 list2cmdline 的转义保留。
        return f'"{comspec}" /d /s /c "{list2cmdline(argv)}"'
    return argv


class _WinJob:
    """Windows Job Object 薄封装（ctypes，显式声明参数类型）。kernel32 可注入以便契约测试。"""

    def __init__(self, kernel32=None):
        import ctypes
        from ctypes import wintypes
        if kernel32 is None:
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        self._ctypes = ctypes
        self._last_error = lambda: ctypes.get_last_error()

        class IO_COUNTERS(ctypes.Structure):
            _fields_ = [(name, ctypes.c_ulonglong) for name in (
                "ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
                "ReadTransferCount", "WriteTransferCount", "OtherTransferCount")]

        class BASIC(ctypes.Structure):
            _fields_ = [("PerProcessUserTimeLimit", ctypes.c_longlong), ("PerJobUserTimeLimit", ctypes.c_longlong),
                        ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                        ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
                        ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD),
                        ("SchedulingClass", wintypes.DWORD)]

        class EXTENDED(ctypes.Structure):
            _fields_ = [("BasicLimitInformation", BASIC), ("IoInfo", IO_COUNTERS),
                        ("ProcessMemoryLimit", ctypes.c_size_t), ("JobMemoryLimit", ctypes.c_size_t),
                        ("PeakProcessMemoryUsed", ctypes.c_size_t), ("PeakJobMemoryUsed", ctypes.c_size_t)]

        self._EXTENDED = EXTENDED
        create = kernel32.CreateJobObjectW
        create.argtypes, create.restype = [ctypes.c_void_p, wintypes.LPCWSTR], wintypes.HANDLE
        setinfo = kernel32.SetInformationJobObject
        setinfo.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
        setinfo.restype = wintypes.BOOL
        open_process = kernel32.OpenProcess
        open_process.argtypes, open_process.restype = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD], wintypes.HANDLE
        assign = kernel32.AssignProcessToJobObject
        assign.argtypes, assign.restype = [wintypes.HANDLE, wintypes.HANDLE], wintypes.BOOL
        terminate = kernel32.TerminateJobObject
        terminate.argtypes, terminate.restype = [wintypes.HANDLE, wintypes.UINT], wintypes.BOOL
        close = kernel32.CloseHandle
        close.argtypes, close.restype = [wintypes.HANDLE], wintypes.BOOL
        self._k = {"create": create, "setinfo": setinfo, "open": open_process, "assign": assign,
                   "terminate": terminate, "close": close}
        self._kernel32 = kernel32

    def resume(self, pid):
        """恢复刚创建的挂起主线程；在加入 Job 之前不允许运行任何子程序。"""
        from ctypes import wintypes
        ctypes = self._ctypes

        class THREADENTRY32(ctypes.Structure):
            _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD),
                        ("th32ThreadID", wintypes.DWORD), ("th32OwnerProcessID", wintypes.DWORD),
                        ("tpBasePri", wintypes.LONG), ("tpDeltaPri", wintypes.LONG),
                        ("dwFlags", wintypes.DWORD)]

        snapshot = self._kernel32.CreateToolhelp32Snapshot
        snapshot.argtypes, snapshot.restype = [wintypes.DWORD, wintypes.DWORD], wintypes.HANDLE
        first, next_thread = self._kernel32.Thread32First, self._kernel32.Thread32Next
        for fn in (first, next_thread):
            fn.argtypes, fn.restype = [wintypes.HANDLE, ctypes.POINTER(THREADENTRY32)], wintypes.BOOL
        open_thread, resume = self._kernel32.OpenThread, self._kernel32.ResumeThread
        open_thread.argtypes, open_thread.restype = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD], wintypes.HANDLE
        resume.argtypes, resume.restype = [wintypes.HANDLE], wintypes.DWORD
        handle = snapshot(0x00000004, 0)  # TH32CS_SNAPTHREAD
        if handle in (None, ctypes.c_void_p(-1).value):
            raise self._fail("CreateToolhelp32Snapshot")
        try:
            entry = THREADENTRY32()
            entry.dwSize = ctypes.sizeof(entry)
            found = first(handle, ctypes.byref(entry))
            while found:
                if entry.th32OwnerProcessID == pid:
                    thread = open_thread(0x0002, False, entry.th32ThreadID)  # THREAD_SUSPEND_RESUME
                    if not thread:
                        raise self._fail("OpenThread")
                    try:
                        if resume(thread) == 0xFFFFFFFF:
                            raise self._fail("ResumeThread")
                    finally:
                        self._k["close"](thread)
                    return
                entry.dwSize = ctypes.sizeof(entry)
                found = next_thread(handle, ctypes.byref(entry))
            raise OSError(errno.ESRCH, "未找到新进程的挂起主线程，拒绝继续")
        finally:
            self._k["close"](handle)

    def _fail(self, what):
        code = self._last_error()
        return OSError(errno.EIO, f"{what} 失败（Windows 错误码 {code}）")

    def create(self):
        handle = self._k["create"](None, None)
        if not handle:
            raise self._fail("CreateJobObjectW")
        return handle

    def _set_limit(self, handle, kill_on_close):
        info = self._EXTENDED()
        info.BasicLimitInformation.LimitFlags = _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE if kill_on_close else 0
        if not self._k["setinfo"](handle, _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION, self._ctypes.byref(info),
                                  self._ctypes.sizeof(info)):
            raise self._fail("SetInformationJobObject")

    def set_kill_on_close(self, handle):
        self._set_limit(handle, True)

    def release(self, handle):
        """正常完成：清除 KILL_ON_JOB_CLOSE 再关闭句柄，留存后台进程与 POSIX 一样不被误杀。"""
        self._set_limit(handle, False)
        self.close(handle)

    def assign(self, handle, pid):
        process = self._k["open"](_PROCESS_SET_QUOTA | _PROCESS_TERMINATE, False, pid)
        if not process:
            raise self._fail(f"OpenProcess({pid})")
        try:
            if not self._k["assign"](handle, process):
                raise self._fail("AssignProcessToJobObject")
        finally:
            self._k["close"](process)

    def terminate(self, handle):
        if not self._k["terminate"](handle, 1):
            raise self._fail("TerminateJobObject")

    def close(self, handle):
        self._k["close"](handle)


class Tree:
    """一棵被管理的进程树：启动、等待、整树停止。"""

    def __init__(self, process, *, job=None, job_handle=None):
        self.process = process
        self._job = job
        self._job_handle = job_handle

    @classmethod
    def start(cls, argv, *, cwd=None, env=None, stdin=None, stdout=None, stderr=None, pass_fds=(),
              windows=None, win_job=None):
        """pass_fds 仅 POSIX 生效（Windows 无 fd 继承语义；其存活绑定由 Job Object 的 KILL_ON_JOB_CLOSE 提供）。"""
        windows = IS_WINDOWS if windows is None else windows
        if not windows:
            process = subprocess.Popen(list(map(str, argv)), cwd=cwd, env=env, stdin=stdin, stdout=stdout,
                                       stderr=stderr, start_new_session=True, pass_fds=tuple(pass_fds))
            return cls(process)
        job = win_job or _WinJob()
        handle = job.create()
        try:
            job.set_kill_on_close(handle)
            process = subprocess.Popen(command_for_popen(argv, windows=True), cwd=cwd, env=env, stdin=stdin,
                                       stdout=stdout, stderr=stderr,
                                       creationflags=CREATE_NEW_PROCESS_GROUP | CREATE_SUSPENDED)
        except BaseException:
            job.close(handle)
            raise
        try:
            job.assign(handle, process.pid)
            job.resume(process.pid)
        except BaseException:
            process.kill()
            process.wait()
            job.close(handle)
            raise
        return cls(process, job=job, job_handle=handle)

    def wait(self, timeout=None):
        return self.process.wait(timeout=timeout)

    def kill(self, grace=60.0):
        """停止整树。POSIX：整组 TERM，grace 后 KILL；Windows：整 job 终止。返回 exited|terminated|killed。"""
        if self._job is not None:
            # 领头进程已退出也可能留有子进程，终止整个 Job，而非只看 poll()。
            self._job.terminate(self._job_handle)
            self.process.wait()
            return "terminated"
        try:
            os.killpg(self.process.pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
        try:
            self.process.wait(timeout=grace)
            outcome = "terminated"
        except subprocess.TimeoutExpired:
            outcome = "killed"
        try:
            os.killpg(self.process.pid, signal.SIGKILL)   # 清理领头进程退出后组内残留
        except ProcessLookupError:
            pass
        self.process.wait()
        return outcome

    def close(self):
        if self._job is not None and self._job_handle is not None:
            self._job.release(self._job_handle)
            self._job_handle = None


def _interrupt(*_args):
    raise KeyboardInterrupt


def _exit_code(rc):
    return 128 - rc if rc < 0 else rc


def run_tee(argv, *, cwd=None, env=None, timeout=None, kill_after=60.0, cancel_event=None,
            on_chunk=None, on_start=None, stdin=None, pass_fds=(), windows=None, win_job=None):
    """运行命令并把 stdout/stderr 分块交给 on_chunk(name, bytes)；超时/取消整树停止。

    返回 {"rc": int, "timed_out": bool, "cancelled": bool, "kill": str|None}。
    rc：超时 124（TERM 后退出）/ 137（KILL）；取消 130；否则子进程退出码。
    """
    tree = Tree.start(argv, cwd=cwd, env=env, stdin=stdin, stdout=subprocess.PIPE if on_chunk else None,
                      stderr=subprocess.PIPE if on_chunk else None, pass_fds=pass_fds, windows=windows,
                      win_job=win_job)
    readers, pipes, output_errors = [], [], []
    started = time.monotonic()
    timed_out = cancelled = False
    kill_outcome = None
    try:
        if on_start is not None:
            on_start()
        if on_chunk is not None:
            for name in ("stdout", "stderr"):
                pipe = getattr(tree.process, name)
                pipes.append(pipe)

                def pump(pipe=pipe, name=name):
                    try:
                        while True:
                            chunk = pipe.read1(65536) if hasattr(pipe, "read1") else pipe.read(65536)
                            if not chunk:
                                break
                            on_chunk(name, chunk)
                    except BaseException as exc:
                        output_errors.append(exc)
                thread = threading.Thread(target=pump, daemon=True)
                thread.start()
                readers.append(thread)
        while True:
            if output_errors:
                raise OSError(f"输出证据保存失败：{output_errors[0]}") from output_errors[0]
            try:
                rc = tree.wait(timeout=0.1)
                break
            except subprocess.TimeoutExpired:
                if cancel_event is not None and cancel_event.is_set():
                    cancelled = True
                elif timeout is not None and time.monotonic() - started >= timeout:
                    timed_out = True
                if cancelled or timed_out:
                    kill_outcome = tree.kill(grace=kill_after)
                    rc = tree.process.returncode
                    break
    except BaseException:
        kill_outcome = tree.kill(grace=kill_after)
        raise
    finally:
        try:
            for thread in readers:
                thread.join(timeout=5)
            if any(thread.is_alive() for thread in readers):
                # 未闭合的输出不能算完整证据；先终止持管道子树，防止返回后继续写已关闭的账本流。
                tree.kill(grace=kill_after)
                for thread in readers:
                    thread.join(timeout=5)
                output_errors.append(OSError("命令退出后输出管道仍未闭合"))
            if not any(thread.is_alive() for thread in readers):
                for pipe in pipes:
                    pipe.close()
        finally:
            tree.close()
    if output_errors:
        raise OSError(f"输出证据保存失败：{output_errors[0]}") from output_errors[0]
    if timed_out:
        rc = 124 if kill_outcome == "terminated" else 137
    elif cancelled:
        rc = 130
    else:
        rc = _exit_code(rc)
    return {"rc": rc, "timed_out": timed_out, "cancelled": cancelled, "kill": kill_outcome}


def run(argv, *, cwd=None, env=None, timeout=None, kill_after=60.0, windows=None, pass_fds=()):
    """阻塞运行（stdout/stderr 直接继承），返回 run_tee 同口径的结果字典。"""
    tree = Tree.start(argv, cwd=cwd, env=env, windows=windows, pass_fds=pass_fds)
    kill_outcome = None
    timed_out = False
    try:
        try:
            rc = tree.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            timed_out = True
            kill_outcome = tree.kill(grace=kill_after)
            rc = tree.process.returncode
        except BaseException:
            tree.kill(grace=kill_after)
            raise
    finally:
        tree.close()
    if timed_out:
        rc = 124 if kill_outcome == "terminated" else 137
    else:
        rc = _exit_code(rc)
    return {"rc": rc, "timed_out": timed_out, "cancelled": False, "kill": kill_outcome}


def exclusive(lock_path, argv, *, busy_exit=0, busy_log=None, busy_message="上一轮仍在运行，跳过",
              timeout=None, kill_after=60.0):
    """持 file_lock 独占锁运行 argv；锁在整条命令期间由本进程持有。

    - 取得锁：运行命令并返回其退出码（超时/信号按 run 口径）。
    - 锁被他人持有：写 busy_message 到 busy_log（若给定），返回 busy_exit，不执行命令。
    - 加锁机制出错：返回 3，不执行命令（无锁绝不继续）。
    """
    import file_lock
    path = Path(lock_path)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        stream = path.open("a+b")
    except OSError as exc:
        print(f"[aidp_proc] 锁文件不可打开，拒绝执行: {exc}", file=sys.stderr)
        return 3
    try:
        try:
            file_lock.lock(stream, blocking=False)
        except BlockingIOError:
            if busy_log:
                with open(busy_log, "a", encoding="utf-8") as log:
                    log.write(f"[aidp_proc] {time.strftime('%F %T')} {busy_message}\n")
            return busy_exit
        except OSError as exc:
            print(f"[aidp_proc] 加锁失败，拒绝执行: {exc}", file=sys.stderr)
            return 3
        try:
            env = dict(os.environ, AIDP_LOCK_OWNER_PID=str(os.getpid()),
                       AIDP_LOCK_HELD=f"{os.getpid()}:{path.resolve()}")
            return run(argv, env=env, timeout=timeout, kill_after=kill_after,
                       pass_fds=(stream.fileno(),))["rc"]
        finally:
            file_lock.unlock(stream)
    finally:
        stream.close()


def _cli(argv):
    parser = argparse.ArgumentParser(description="进程树运行 / 独占执行（见模块文档）")
    sub = parser.add_subparsers(dest="action", required=True)
    rp = sub.add_parser("run", help="超时整树停止地运行命令")
    rp.add_argument("--timeout", type=float, default=None)
    rp.add_argument("--kill-after", type=float, default=60.0)
    ep = sub.add_parser("exclusive", help="持独占锁运行命令（holder 在命令全程持锁）")
    ep.add_argument("--lock", required=True)
    ep.add_argument("--busy-exit", type=int, default=0)
    ep.add_argument("--busy-log")
    ep.add_argument("--busy-message", default="上一轮仍在运行，跳过")
    ep.add_argument("--timeout", type=float, default=None)
    ep.add_argument("--kill-after", type=float, default=60.0)
    for p in (rp, ep):
        p.add_argument("command", nargs=argparse.REMAINDER, help="-- 之后的命令")
    args = parser.parse_args(argv)
    command = list(args.command)
    if command[:1] == ["--"]:
        command = command[1:]
    if not command:
        parser.error("缺少要运行的命令（用 -- 分隔）")
    if args.action == "run":
        signal.signal(signal.SIGTERM, _interrupt)
        result = run(command, timeout=args.timeout, kill_after=args.kill_after)
        return result["rc"]
    # holder：SIGTERM 转为 KeyboardInterrupt，经 run 的 except 分支先整树停止再释放锁。
    signal.signal(signal.SIGTERM, _interrupt)
    try:
        return exclusive(args.lock, command, busy_exit=args.busy_exit, busy_log=args.busy_log,
                         busy_message=args.busy_message, timeout=args.timeout, kill_after=args.kill_after)
    except KeyboardInterrupt:
        return 143


if __name__ == "__main__":
    sys.exit(_cli(sys.argv[1:]))
