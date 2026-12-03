#!/usr/bin/env python3
"""跨平台文件锁适配：POSIX 用 flock(2)，Windows 用 LockFileEx/UnlockFileEx。

统一入口供所有需要互斥的脚本复用；模块在 Windows 上绝不导入 fcntl。
语义（两平台一致）：
- `lock(target, shared=False, blocking=True)`：target 为文件对象或文件描述符。
- 非阻塞取锁被他人占用时抛 `BlockingIOError`；加锁机制本身出错抛 `OSError`，从不吞掉、不降级为无锁。
- 锁随描述符释放：`unlock`、关闭句柄或进程退出都会由操作系统释放。
- 无效描述符（已关闭文件、负数或非法 fd）立即抛异常。
"""
from __future__ import annotations

from contextlib import contextmanager
import errno
import os

ERROR_LOCK_VIOLATION = 33
_LOCKFILE_FAIL_IMMEDIATELY = 0x1
_LOCKFILE_EXCLUSIVE_LOCK = 0x2
# 在远离数据区的偏移上加锁：Windows 强制锁会阻止其他句柄读写被锁区域，
# 锁文件本身可能被其他进程读取（例如 lock 记录），因此不锁住文件开头。
_WINDOWS_LOCK_OFFSET = 1 << 62
_WINDOWS_LOCK_LENGTH = 1


def _fileno(target):
    if isinstance(target, bool):
        raise TypeError("锁目标必须是文件对象或文件描述符")
    if isinstance(target, int):
        fd = target
    else:
        fileno = getattr(target, "fileno", None)
        if fileno is None:
            raise TypeError("锁目标必须是文件对象或文件描述符")
        fd = fileno()          # 已关闭的文件对象在这里抛 ValueError
    if fd < 0:
        raise ValueError(f"无效文件描述符: {fd}")
    os.fstat(fd)               # 非法 fd 显式 OSError(EBADF)，不静默通过
    return fd


class _PosixBackend:
    name = "posix-flock"

    def __init__(self, fcntl_module=None):
        if fcntl_module is None:
            import fcntl as fcntl_module
        self._fcntl = fcntl_module

    def lock(self, fd, shared, blocking):
        operation = self._fcntl.LOCK_SH if shared else self._fcntl.LOCK_EX
        if not blocking:
            operation |= self._fcntl.LOCK_NB
        # 非阻塞竞争失败时 flock 自身抛 BlockingIOError(EWOULDBLOCK)；阻塞模式 PEP 475 会自动重试 EINTR。
        self._fcntl.flock(fd, operation)

    def unlock(self, fd):
        self._fcntl.flock(fd, self._fcntl.LOCK_UN)


class _WindowsBackend:
    name = "windows-lockfileex"

    def __init__(self, kernel32=None):
        import ctypes
        from ctypes import wintypes
        if kernel32 is None:
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

        class OVERLAPPED(ctypes.Structure):
            _fields_ = [
                ("Internal", ctypes.c_size_t),          # ULONG_PTR：指针宽度，不能用 c_ulong
                ("InternalHigh", ctypes.c_size_t),
                ("Offset", wintypes.DWORD),
                ("OffsetHigh", wintypes.DWORD),
                ("hEvent", wintypes.HANDLE),
            ]

        self._ctypes = ctypes
        self._last_error = lambda: ctypes.get_last_error()   # 仅 Windows 存在，故延迟解析
        self._OVERLAPPED = OVERLAPPED
        self._kernel32 = kernel32
        lock_file_ex = kernel32.LockFileEx
        lock_file_ex.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.DWORD,
                                 wintypes.DWORD, wintypes.DWORD, ctypes.POINTER(OVERLAPPED)]
        lock_file_ex.restype = wintypes.BOOL
        unlock_file_ex = kernel32.UnlockFileEx
        unlock_file_ex.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.DWORD,
                                   wintypes.DWORD, ctypes.POINTER(OVERLAPPED)]
        unlock_file_ex.restype = wintypes.BOOL
        self._lock_file_ex = lock_file_ex
        self._unlock_file_ex = unlock_file_ex

    def _overlapped(self):
        overlapped = self._OVERLAPPED()
        overlapped.Offset = _WINDOWS_LOCK_OFFSET & 0xFFFFFFFF
        overlapped.OffsetHigh = _WINDOWS_LOCK_OFFSET >> 32
        return overlapped

    def _handle(self, fd):
        import msvcrt
        return msvcrt.get_osfhandle(fd)   # 无效 fd 抛 OSError

    def lock(self, fd, shared, blocking):
        flags = 0 if shared else _LOCKFILE_EXCLUSIVE_LOCK
        if not blocking:
            flags |= _LOCKFILE_FAIL_IMMEDIATELY
        overlapped = self._overlapped()
        ok = self._lock_file_ex(self._handle(fd), flags, 0, _WINDOWS_LOCK_LENGTH, 0,
                                self._ctypes.byref(overlapped))
        if ok:
            return
        code = self._last_error()
        if code == ERROR_LOCK_VIOLATION:
            raise BlockingIOError(errno.EAGAIN, "文件锁已被其他进程占用")
        raise OSError(errno.EIO, f"LockFileEx 失败（Windows 错误码 {code}）")

    def unlock(self, fd):
        overlapped = self._overlapped()
        ok = self._unlock_file_ex(self._handle(fd), 0, _WINDOWS_LOCK_LENGTH, 0,
                                  self._ctypes.byref(overlapped))
        if not ok:
            code = self._last_error()
            raise OSError(errno.EIO, f"UnlockFileEx 失败（Windows 错误码 {code}）")


_backend = None


def _current_backend():
    global _backend
    if _backend is None:
        _backend = _WindowsBackend() if os.name == "nt" else _PosixBackend()
    return _backend


def backend_name():
    """返回当前生效的锁实现名称，供诊断与测试断言。"""
    return _current_backend().name


def lock(target, *, shared=False, blocking=True):
    """取锁；非阻塞竞争失败抛 BlockingIOError，其余加锁错误抛 OSError。"""
    _current_backend().lock(_fileno(target), shared, blocking)


def unlock(target):
    """释放 lock() 取得的锁；释放失败抛 OSError，不吞异常。"""
    _current_backend().unlock(_fileno(target))


@contextmanager
def locked(target, *, shared=False, blocking=True):
    """上下文形式：with locked(stream): ... 退出时释放。"""
    lock(target, shared=shared, blocking=blocking)
    try:
        yield target
    finally:
        unlock(target)
