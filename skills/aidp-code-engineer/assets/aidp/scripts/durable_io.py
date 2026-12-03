#!/usr/bin/env python3
"""跨平台的原子替换与持久化原语（证据、账本、锁记录等落盘共用）。

保证边界（不超出平台提供的能力）：
- 原子可见性：`replace_durable` 对同一卷上的替换是原子的，读者要么看到旧文件，要么看到新文件。
- 数据刷盘：调用方在替换前用 `fsync_stream` 把临时文件数据刷到存储设备。
- 断电持久性：POSIX 另对父目录 fsync，使替换（目录项）也落盘。
  Windows 不提供对目录做 fsync 的 API（打开目录 O_RDONLY 会 PermissionError），因此改用
  MoveFileExW(MOVEFILE_WRITE_THROUGH)：替换操作在返回前写穿到存储设备。该语义仅对替换本身成立，
  不等同于 POSIX 的目录 fsync 语义，文档与返回值都如实标明，不声称更强的保证。
"""
from __future__ import annotations

import errno
import os
from pathlib import Path

MOVEFILE_REPLACE_EXISTING = 0x1
MOVEFILE_WRITE_THROUGH = 0x8


def fsync_stream(stream):
    """把已写入的数据刷到设备：flush + fsync。任何失败都直接抛出。"""
    stream.flush()
    os.fsync(stream.fileno())


def _is_windows():
    return os.name == "nt"


def fsync_directory(directory):
    """对目录做 fsync，返回 True；Windows 无此原语，返回 False（调用方应改用 write-through 替换）。"""
    if _is_windows():
        return False
    fd = os.open(Path(directory), os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)
    return True


class _WindowsMover:
    def __init__(self, kernel32=None):
        import ctypes
        from ctypes import wintypes
        if kernel32 is None:
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        self._ctypes = ctypes
        self._last_error = lambda: ctypes.get_last_error()
        move = kernel32.MoveFileExW
        move.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD]
        move.restype = wintypes.BOOL
        self._move = move

    def replace(self, source, destination):
        ok = self._move(str(source), str(destination),
                        MOVEFILE_REPLACE_EXISTING | MOVEFILE_WRITE_THROUGH)
        if not ok:
            code = self._last_error()
            raise OSError(errno.EIO, f"MoveFileExW 替换失败（Windows 错误码 {code}）: {destination}")


def replace_durable(source, destination, *, _windows_mover=None):
    """用 source 原子替换 destination 并尽可能持久化；返回所用的持久化策略名称。

    - POSIX：os.replace 后 fsync 父目录（目录项落盘）；目录 fsync 失败直接抛出。
    - Windows：MoveFileExW(REPLACE_EXISTING | WRITE_THROUGH)；不做目录 fsync。
    """
    source, destination = Path(source), Path(destination)
    if _is_windows() or _windows_mover is not None:
        mover = _windows_mover or _WindowsMover()
        mover.replace(source, destination)
        return "windows-write-through"
    os.replace(source, destination)
    fsync_directory(destination.parent)
    return "posix-dir-fsync"
