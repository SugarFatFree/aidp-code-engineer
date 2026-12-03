#!/usr/bin/env python3
"""跨平台文件锁与持久化原语：真实跨进程 flock（Linux）、Windows LockFileEx 契约（注入假 kernel32）、
无 fcntl 环境下的模块导入、目录 fsync 替换策略、台账保存在 Windows 分支下的行为。

平台边界（如实标注）：
- 本文件在 Linux 上真实执行 POSIX 分支（跨进程共享/排他/非阻塞/阻塞/释放）。
- 跨进程与账本并发用例可在 Windows 原生 Python 上直接执行；本次未在 Windows 真机运行。
- 在 Linux 中另做 Windows「调用契约」模拟（参数类型、标志位、OVERLAPPED 偏移、错误码映射）；
  模拟不能证明真实 Windows 内核行为，必须与原生平台结果分开报告。
"""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import contextmanager
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))
import durable_io
from aidp_paths import test_ledger as ledger_file
import file_lock
import test_ledger

POSIX_ONLY = unittest.skipIf(os.name == "nt", "真实 flock 跨进程用例只在 POSIX 执行")
CHILD = "import sys; sys.path.insert(0, sys.argv[1]); import file_lock, os, time\n"


def _spawn(body, path):
    return subprocess.Popen([sys.executable, "-c", CHILD + body, str(SCRIPTS), path],
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)


class CrossPlatformLockTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = os.path.join(self.tmp.name, "中文 路径.lock")

    def _child(self, body):
        return _spawn(body, self.path)

    def test_backend_matches_native_platform(self):
        self.assertEqual(file_lock.backend_name(), "windows-lockfileex" if os.name == "nt" else "posix-flock")

    def test_exclusive_nonblocking_contention_raises_blocking_io_error_across_processes(self):
        with open(self.path, "a+b") as held:
            file_lock.lock(held)
            try:
                child = self._child(
                    "f = open(sys.argv[2], 'a+b')\n"
                    "try:\n file_lock.lock(f, blocking=False)\n print('got', flush=True)\n"
                    "except BlockingIOError:\n print('busy', flush=True)\n"
                    "f.close()\n")
                out, err = child.communicate(timeout=20)
                self.assertEqual(child.returncode, 0, err)
                self.assertEqual(out.strip(), "busy")
            finally:
                file_lock.unlock(held)

    def test_shared_locks_coexist_but_block_exclusive(self):
        with open(self.path, "a+b") as held:
            file_lock.lock(held, shared=True)
            try:
                child = self._child(
                    "f = open(sys.argv[2], 'a+b')\n"
                    "file_lock.lock(f, shared=True, blocking=False)\nprint('shared-ok', flush=True)\n"
                    "try:\n file_lock.lock(f, blocking=False)\n print('excl-got', flush=True)\n"
                    "except BlockingIOError:\n print('excl-busy', flush=True)\n")
                out, err = child.communicate(timeout=20)
                self.assertEqual(child.returncode, 0, err)
                self.assertEqual(out.split(), ["shared-ok", "excl-busy"])
            finally:
                file_lock.unlock(held)

    def test_blocking_waiter_acquires_only_after_release(self):
        with open(self.path, "a+b") as held:
            file_lock.lock(held)
            child = self._child(
                "f = open(sys.argv[2], 'a+b')\nprint('waiting', flush=True)\n"
                "file_lock.lock(f)\nprint('acquired', flush=True)\nfile_lock.unlock(f)\n")
            self.assertEqual(child.stdout.readline().strip(), "waiting")
            time.sleep(0.3)
            self.assertIsNone(child.poll(), "持锁期间阻塞等待方不应结束")
            file_lock.unlock(held)
            out, err = child.communicate(timeout=20)
            self.assertEqual(child.returncode, 0, err)
            self.assertEqual(out.strip(), "acquired")

    def test_closing_descriptor_releases_lock(self):
        held = open(self.path, "a+b")
        file_lock.lock(held)
        child = self._child(
            "f = open(sys.argv[2], 'a+b')\n"
            "try:\n file_lock.lock(f, blocking=False)\n print('got', flush=True)\n"
            "except BlockingIOError:\n print('busy', flush=True)\n")
        out, _ = child.communicate(timeout=20)
        self.assertEqual(out.strip(), "busy")
        held.close()
        child = self._child(
            "f = open(sys.argv[2], 'a+b')\nfile_lock.lock(f, blocking=False)\nprint('got', flush=True)\n")
        out, err = child.communicate(timeout=20)
        self.assertEqual(child.returncode, 0, err)
        self.assertEqual(out.strip(), "got")

    def test_killed_holder_releases_lock_to_other_processes(self):
        holder = self._child(
            "f = open(sys.argv[2], 'a+b')\nfile_lock.lock(f)\nprint('held', flush=True)\n"
            "time.sleep(60)\n")
        self.assertEqual(holder.stdout.readline().strip(), "held")
        holder.kill()
        holder.communicate(timeout=20)
        with open(self.path, "a+b") as stream:
            file_lock.lock(stream, blocking=False)     # 进程异常退出后内核已释放
            file_lock.unlock(stream)

    def test_locked_context_releases_on_exception(self):
        with open(self.path, "a+b") as stream:
            with self.assertRaises(RuntimeError):
                with file_lock.locked(stream):
                    raise RuntimeError("body failed")
            file_lock.lock(stream, blocking=False)     # 异常路径也已释放
            file_lock.unlock(stream)


class InvalidDescriptorTests(unittest.TestCase):
    def test_negative_descriptor_is_explicit_error(self):
        with self.assertRaises(ValueError):
            file_lock.lock(-1)

    def test_unknown_descriptor_is_os_error(self):
        with self.assertRaises(OSError):
            file_lock.lock(987654)

    def test_closed_file_object_is_explicit_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            stream = open(os.path.join(tmp, "c.lock"), "a+b")
            stream.close()
            with self.assertRaises(ValueError):
                file_lock.lock(stream)

    def test_non_descriptor_target_rejected(self):
        with self.assertRaises(TypeError):
            file_lock.lock("not-a-file")


@contextmanager
def _last_error(backend, code):
    previous = backend._last_error
    backend._last_error = lambda: code
    try:
        yield
    finally:
        backend._last_error = previous


class WindowsLockFileExContractTests(unittest.TestCase):
    """注入假 kernel32：只验证调用契约，不代表真实 Windows 行为（标注为模拟）。"""

    def make(self, lock_ok=1, unlock_ok=1):
        kernel32 = mock.Mock()
        kernel32.LockFileEx = mock.Mock(return_value=lock_ok)
        kernel32.UnlockFileEx = mock.Mock(return_value=unlock_ok)
        backend = file_lock._WindowsBackend(kernel32=kernel32)
        backend._handle = lambda fd: 4242          # 真实环境为 msvcrt.get_osfhandle
        backend._ctypes = mock.Mock(wraps=backend._ctypes)
        backend._ctypes.byref = lambda obj: obj    # 便于检查 OVERLAPPED 字段
        return backend, kernel32

    def test_exclusive_blocking_flags_and_overlapped_offset(self):
        backend, k32 = self.make()
        backend.lock(9, shared=False, blocking=True)
        args = k32.LockFileEx.call_args.args
        self.assertEqual(args[0], 4242)
        self.assertEqual(args[1], file_lock._LOCKFILE_EXCLUSIVE_LOCK)     # 0x2，阻塞
        self.assertEqual(args[3:5], (1, 0))
        overlapped = args[5]
        self.assertEqual(overlapped.Offset, file_lock._WINDOWS_LOCK_OFFSET & 0xFFFFFFFF)
        self.assertEqual(overlapped.OffsetHigh, file_lock._WINDOWS_LOCK_OFFSET >> 32)

    def test_shared_nonblocking_flags(self):
        backend, k32 = self.make()
        backend.lock(9, shared=True, blocking=False)
        flags = k32.LockFileEx.call_args.args[1]
        self.assertEqual(flags, file_lock._LOCKFILE_FAIL_IMMEDIATELY)     # 共享无 EXCLUSIVE 位

    def test_exclusive_nonblocking_flags(self):
        backend, k32 = self.make()
        backend.lock(9, shared=False, blocking=False)
        flags = k32.LockFileEx.call_args.args[1]
        self.assertEqual(flags, file_lock._LOCKFILE_EXCLUSIVE_LOCK | file_lock._LOCKFILE_FAIL_IMMEDIATELY)

    def test_contention_maps_to_blocking_io_error(self):
        backend, _ = self.make(lock_ok=0)
        with _last_error(backend, file_lock.ERROR_LOCK_VIOLATION):
            with self.assertRaises(BlockingIOError):
                backend.lock(9, shared=False, blocking=False)

    def test_other_lock_error_is_os_error_not_contention(self):
        backend, _ = self.make(lock_ok=0)
        with _last_error(backend, 6):   # ERROR_INVALID_HANDLE
            with self.assertRaises(OSError) as raised:
                backend.lock(9, shared=False, blocking=False)
        self.assertNotIsInstance(raised.exception, BlockingIOError)

    def test_unlock_uses_same_region_and_failure_raises(self):
        backend, k32 = self.make(unlock_ok=0)
        with _last_error(backend, 6):
            with self.assertRaises(OSError):
                backend.unlock(9)
        args = k32.UnlockFileEx.call_args.args
        self.assertEqual(args[2:4], (1, 0))
        self.assertEqual(args[4].OffsetHigh, file_lock._WINDOWS_LOCK_OFFSET >> 32)

    def test_argtypes_declared_for_pointer_sized_overlapped(self):
        kernel32 = mock.Mock()
        file_lock._WindowsBackend(kernel32=kernel32)
        self.assertEqual(len(kernel32.LockFileEx.argtypes), 6)
        self.assertEqual(len(kernel32.UnlockFileEx.argtypes), 5)


class DurableReplaceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)

    def test_posix_replace_fsyncs_parent_directory(self):
        if os.name == "nt":
            self.skipTest("POSIX 目录 fsync 只在 POSIX 执行")
        src, dst = self.dir / "a.tmp", self.dir / "a.json"
        src.write_text("new")
        dst.write_text("old")
        with mock.patch.object(durable_io.os, "fsync", wraps=os.fsync) as fsync:
            strategy = durable_io.replace_durable(src, dst)
        self.assertEqual(strategy, "posix-dir-fsync")
        self.assertEqual(dst.read_text(), "new")
        self.assertGreaterEqual(fsync.call_count, 1)

    def test_posix_directory_fsync_failure_is_raised_not_swallowed(self):
        if os.name == "nt":
            self.skipTest("POSIX 目录 fsync 只在 POSIX 执行")
        src, dst = self.dir / "b.tmp", self.dir / "b.json"
        src.write_text("x")
        with mock.patch.object(durable_io.os, "open", side_effect=PermissionError("denied")):
            with self.assertRaises(PermissionError):
                durable_io.replace_durable(src, dst)

    def test_windows_path_never_opens_directory_and_uses_write_through(self):
        src, dst = self.dir / "c.tmp", self.dir / "c.json"
        src.write_text("data")
        dst.write_text("old")
        kernel32 = mock.Mock()
        kernel32.MoveFileExW = mock.Mock(return_value=1)
        mover = durable_io._WindowsMover(kernel32=kernel32)
        with mock.patch.object(durable_io.os, "open", side_effect=PermissionError("must not open dir")):
            with mock.patch.object(durable_io, "_is_windows", return_value=True):
                # 模拟 Windows：不得尝试打开目录（这正是旧实现 Permission denied 的来源）
                strategy = durable_io.replace_durable(src, dst, _windows_mover=mover)
        self.assertEqual(strategy, "windows-write-through")
        args = kernel32.MoveFileExW.call_args.args
        self.assertEqual(args[2], durable_io.MOVEFILE_REPLACE_EXISTING | durable_io.MOVEFILE_WRITE_THROUGH)

    def test_windows_move_failure_is_raised(self):
        kernel32 = mock.Mock()
        kernel32.MoveFileExW = mock.Mock(return_value=0)
        mover = durable_io._WindowsMover(kernel32=kernel32)
        mover._last_error = lambda: 5
        with self.subTest("windows move failure"):
            with self.assertRaises(OSError):
                mover.replace(self.dir / "s", self.dir / "d")

    def test_fsync_directory_reports_unsupported_on_windows(self):
        with mock.patch.object(durable_io, "_is_windows", return_value=True):
            with mock.patch.object(durable_io.os, "open", side_effect=PermissionError("nope")):
                self.assertFalse(durable_io.fsync_directory(self.dir))


class LedgerSaveOnWindowsSimulationTests(unittest.TestCase):
    """模拟 Windows：目录不能以 O_RDONLY 打开。旧实现在 os.replace 之后 PermissionError，台账保存失败。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.ledger = Path(ledger_file(self.root))
        self.ledger.parent.mkdir(parents=True, exist_ok=True)

    def _windows_mover(self):
        """模拟 Windows 替换：用 os.replace 代表 MoveFileExW 的可见性语义（真实 Win32 调用由契约用例覆盖）。"""
        class FakeMover:
            def replace(self, source, destination):
                os.replace(source, destination)
        return mock.patch.object(durable_io, "_WindowsMover", return_value=FakeMover())

    def _deny_directory_open(self):
        real_open = os.open

        def guarded(path, flags, *args, **kwargs):
            if os.path.isdir(path):
                raise PermissionError(13, "Permission denied", str(path))
            return real_open(path, flags, *args, **kwargs)
        return mock.patch.object(test_ledger.os, "open", side_effect=guarded)

    def test_save_succeeds_when_directory_cannot_be_opened_as_on_windows(self):
        with self._deny_directory_open(), self._windows_mover(), \
                mock.patch.object(durable_io, "_is_windows", return_value=True):
            test_ledger.save(self.root, [{"kind": "run", "run_id": "r1"}])
        rows = [json.loads(line) for line in self.ledger.read_text().splitlines()]
        self.assertEqual([row["run_id"] for row in rows], ["r1"])
        self.assertTrue(all("checksum" in row for row in rows))

    def test_save_replaces_existing_content_atomically_without_temp_residue(self):
        self.ledger.write_text('{"kind":"run","run_id":"old"}\n')
        with self._deny_directory_open(), self._windows_mover(), \
                mock.patch.object(durable_io, "_is_windows", return_value=True):
            test_ledger.save(self.root, [{"kind": "run", "run_id": "new"}])
        self.assertIn('"new"', self.ledger.read_text())
        self.assertEqual([p.name for p in self.ledger.parent.iterdir()], [self.ledger.name])

    def test_save_failure_keeps_old_ledger_and_removes_temp(self):
        self.ledger.write_text('{"kind":"run","run_id":"old"}\n')
        with mock.patch.object(durable_io, "replace_durable", side_effect=OSError("disk gone")):
            with self.assertRaises(OSError):
                test_ledger.save(self.root, [{"kind": "run", "run_id": "new"}])
        self.assertIn('"old"', self.ledger.read_text())
        self.assertEqual([p.name for p in self.ledger.parent.iterdir()], [self.ledger.name])

    def test_ledger_lock_serializes_concurrent_processes(self):
        code = ("import sys, json; sys.path.insert(0, sys.argv[1]); import test_ledger, pathlib\n"
                "from aidp_paths import test_ledger as ledger_file\n"
                "root = pathlib.Path(sys.argv[2]); ledger = pathlib.Path(ledger_file(root)); tag = sys.argv[3]\n"
                "for i in range(15):\n"
                " with test_ledger.lock(root, 'write'):\n"
                "  rows = [json.loads(l) for l in ledger.read_text().splitlines()] if ledger.exists() else []\n"
                "  rows.append({'kind': 'run', 'run_id': f'{tag}-{i}'})\n"
                "  test_ledger.save(root, rows)\n")
        procs = [subprocess.Popen([sys.executable, "-c", code, str(SCRIPTS), str(self.root), tag],
                                  stderr=subprocess.PIPE, text=True)
                 for tag in ("a", "b", "c")]
        for proc in procs:
            _, err = proc.communicate(timeout=120)
            self.assertEqual(proc.returncode, 0, err)
        rows = [json.loads(line) for line in self.ledger.read_text().splitlines()]
        self.assertEqual(len(rows), 45)
        self.assertEqual(len({row["run_id"] for row in rows}), 45, "并发追加不得丢更新")


class ImportWithoutFcntlTests(unittest.TestCase):
    """模拟 Windows 的解释器：sys.modules['fcntl'] = None 使 import fcntl 失败，各模块仍须可导入。"""

    MODULES = ("entry_context", "test_ledger", "build_unit_test", "planning_state", "commit_gate",
               "alloc_id", "baseline_edit", "autopilot_tick_flags", "aidp_run_metrics", "aiauto_test_join",
               "file_lock", "durable_io")

    def test_modules_import_with_fcntl_unavailable(self):
        code = ("import sys; sys.modules['fcntl'] = None; sys.path.insert(0, sys.argv[1])\n"
                "import importlib\n"
                "for name in sys.argv[2:]:\n importlib.import_module(name)\nprint('imported')\n")
        result = subprocess.run([sys.executable, "-c", code, str(SCRIPTS), *self.MODULES],
                                capture_output=True, text=True, timeout=120)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), "imported")

    def test_file_lock_never_imports_fcntl_on_windows_branch(self):
        with mock.patch.dict(sys.modules, {"fcntl": None}):
            backend = file_lock._WindowsBackend(kernel32=mock.Mock())
        self.assertEqual(backend.name, "windows-lockfileex")


if __name__ == "__main__":
    unittest.main()
