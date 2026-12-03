#!/usr/bin/env python3
"""进程树与独占执行：真实 POSIX 跨进程生命周期 + Windows 契约模拟 + agent_loop 锁模式端到端。

验证边界（如实）：
- POSIX 用例在 Linux 上真实执行（进程组、超时整树停止、holder 持锁、SIGTERM 释放、并发互斥）。
- Windows 用例只做契约模拟（注入假 kernel32，断言 Job Object 调用序列、标志与 .cmd 包装），
  不证明真实 Windows 内核行为；报告中标注为「模拟」，不作为 Windows 真机通过证据。
"""
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))
import aidp_proc  # noqa: E402
import file_lock  # noqa: E402

AGENT_LOOP = SCRIPTS / "agent_loop.sh"
POSIX_ONLY = unittest.skipIf(os.name == "nt", "真实 POSIX 进程/信号用例只在 POSIX 执行")


def _alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


@POSIX_ONLY
class PosixProcessTreeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)

    def test_timeout_stops_whole_tree_including_grandchild(self):
        pidfile = self.dir / "gc.pid"
        result = aidp_proc.run(["bash", "-c", f"sleep 300 & echo $! > {pidfile}; wait"], timeout=1, kill_after=5)
        self.assertTrue(result["timed_out"], result)
        self.assertEqual(result["rc"], 124, result)
        grandchild = int(pidfile.read_text())
        time.sleep(0.3)
        self.assertFalse(_alive(grandchild), "超时后孙进程必须一并停止")

    def test_exit_code_and_output_pass_through(self):
        out = []
        result = aidp_proc.run_tee(["bash", "-c", "echo hi; echo err >&2; exit 7"],
                                   on_chunk=lambda name, chunk: out.append((name, chunk)))
        self.assertEqual(result["rc"], 7, result)
        self.assertIn(("stdout", b"hi\n"), out)
        self.assertIn(("stderr", b"err\n"), out)

    def test_output_sink_failure_cannot_be_reported_as_success(self):
        def failed_sink(name, chunk):
            raise OSError("evidence disk full")
        with self.assertRaisesRegex(OSError, "evidence disk full"):
            aidp_proc.run_tee([sys.executable, "-c", "print('evidence')"], on_chunk=failed_sink)

    def test_start_callback_failure_stops_child(self):
        tree = mock.Mock()
        with mock.patch.object(aidp_proc.Tree, "start", return_value=tree):
            with self.assertRaisesRegex(OSError, "start failed"):
                aidp_proc.run_tee(["tool"], on_start=lambda: (_ for _ in ()).throw(OSError("start failed")))
        tree.kill.assert_called_once()
        tree.close.assert_called_once()

    def test_cancel_event_stops_tree_and_returns_130(self):
        event = threading.Event()
        threading.Timer(0.5, event.set).start()
        started = time.monotonic()
        result = aidp_proc.run_tee(["bash", "-c", "sleep 300"], cancel_event=event, kill_after=5,
                                   on_chunk=lambda *_: None)
        self.assertTrue(result["cancelled"], result)
        self.assertEqual(result["rc"], 130)
        self.assertLess(time.monotonic() - started, 30)

    def test_run_tee_rejects_nothing_on_normal_completion_and_keeps_detached_children(self):
        pidfile = self.dir / "detached.pid"
        result = aidp_proc.run_tee(["bash", "-c", f"sleep 60 >/dev/null 2>&1 & echo $! > {pidfile}"],
                                   on_chunk=lambda *_: None)
        self.assertEqual(result["rc"], 0)
        detached = int(pidfile.read_text())
        try:
            self.assertTrue(_alive(detached), "正常完成不应误杀后台残留（与历史 POSIX 行为一致）")
        finally:
            os.kill(detached, signal.SIGKILL)


@POSIX_ONLY
class ExclusiveHolderLifecycleTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.lock = self.dir / "memory/.aidp/locks/loop-sprint-x.lock"
        self.marker = self.dir / "ran"

    def holder(self, body, *, extra=()):
        return subprocess.Popen([sys.executable, str(SCRIPTS / "aidp_proc.py"), "exclusive", "--lock", str(self.lock),
                                 "--busy-log", str(self.dir / "busy.log"), *extra, "--", "bash", "-c", body],
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)

    def other_can_lock(self):
        with open(self.lock, "a+b") as stream:
            try:
                file_lock.lock(stream, blocking=False)
            except BlockingIOError:
                return False
            file_lock.unlock(stream)
            return True

    def test_lock_is_held_for_whole_command_and_released_after(self):
        holder = self.holder(f"echo start >> {self.marker}; sleep 2; echo end >> {self.marker}")
        time.sleep(0.8)
        self.assertFalse(self.other_can_lock(), "命令运行期间锁必须被 holder 持有")
        out, err = holder.communicate(timeout=30)
        self.assertEqual(holder.returncode, 0, err)
        self.assertTrue(self.other_can_lock(), "命令结束后锁必须释放")
        self.assertEqual(self.marker.read_text().split(), ["start", "end"])

    def test_holder_exports_native_owner_and_lock_binding(self):
        holder = self.holder('printf "%s\\n%s\\n" "$AIDP_LOCK_OWNER_PID" "$AIDP_LOCK_HELD"')
        out, err = holder.communicate(timeout=30)
        self.assertEqual(holder.returncode, 0, err)
        self.assertEqual(out.splitlines(), [str(holder.pid), f"{holder.pid}:{self.lock.resolve()}"])

    def test_busy_holder_skips_command_and_logs(self):
        first = self.holder(f"sleep 3; echo first >> {self.marker}")
        time.sleep(0.8)
        second = self.holder(f"echo second >> {self.marker}")
        out, err = second.communicate(timeout=30)
        self.assertEqual(second.returncode, 0, err)
        self.assertIn("跳过", (self.dir / "busy.log").read_text())
        first.communicate(timeout=30)
        self.assertEqual(self.marker.read_text().split(), ["first"], "锁被占时命令绝不执行")

    def test_lock_open_failure_returns_3_and_never_runs_command(self):
        self.lock.parent.mkdir(parents=True)
        self.lock.mkdir()   # 锁路径是目录：无法打开，必须视为加锁机制错误
        holder = self.holder(f"echo ran >> {self.marker}")
        out, err = holder.communicate(timeout=30)
        self.assertEqual(holder.returncode, 3, (out, err))
        self.assertFalse(self.marker.exists())

    def test_killed_posix_holder_keeps_lock_until_child_exits(self):
        holder = self.holder(f"echo started > {self.marker}; sleep 2")
        try:
            for _ in range(50):
                if self.marker.exists():
                    break
                time.sleep(0.02)
            self.assertTrue(self.marker.exists())
            holder.kill()
            holder.wait(timeout=5)
            self.assertFalse(self.other_can_lock(), "holder 被 KILL 后活跃子进程须继续持锁")
            holder.communicate(timeout=10)
            self.assertTrue(self.other_can_lock())
        finally:
            if holder.poll() is None:
                holder.kill()
            holder.communicate(timeout=10)

    def test_sigterm_to_holder_stops_child_tree_and_releases_lock(self):
        pidfile = self.dir / "child.pid"
        holder = self.holder(f"sleep 300 & echo $! > {pidfile}; wait")
        for _ in range(50):
            if pidfile.exists() and pidfile.read_text().strip():
                break
            time.sleep(0.1)
        child = int(pidfile.read_text())
        holder.send_signal(signal.SIGTERM)
        holder.communicate(timeout=60)
        time.sleep(0.3)
        self.assertFalse(_alive(child), "holder 被 TERM 时必须先停止命令树，再释放锁")
        self.assertTrue(self.other_can_lock())


class WindowsContractSimulationTests(unittest.TestCase):
    """模拟：注入假 kernel32，只断言调用契约（不代表真实 Windows 行为）。"""

    def make_job(self):
        kernel32 = mock.Mock()
        kernel32.CreateJobObjectW.return_value = 4001
        kernel32.SetInformationJobObject.return_value = 1
        kernel32.OpenProcess.return_value = 4002
        kernel32.AssignProcessToJobObject.return_value = 1
        kernel32.TerminateJobObject.return_value = 1
        kernel32.CloseHandle.return_value = 1
        return aidp_proc._WinJob(kernel32=kernel32), kernel32

    def test_job_is_kill_on_close_and_assigned_then_terminated(self):
        job, k32 = self.make_job()
        handle = job.create()
        job.set_kill_on_close(handle)
        job.assign(handle, 1234)
        job.terminate(handle)
        info = k32.SetInformationJobObject.call_args.args
        self.assertEqual(info[1], 9)                                   # JobObjectExtendedLimitInformation
        self.assertEqual(info[0], 4001)
        k32.AssignProcessToJobObject.assert_called_once_with(4001, 4002)
        k32.TerminateJobObject.assert_called_once_with(4001, 1)
        k32.CloseHandle.assert_any_call(4002)                          # 进程句柄用后即关

    def test_release_clears_kill_on_close_before_closing(self):
        job, k32 = self.make_job()
        handle = job.create()
        job.release(handle)
        flags_call = k32.SetInformationJobObject.call_args
        self.assertEqual(flags_call.args[0], 4001)
        k32.CloseHandle.assert_called_with(4001)

    def test_assign_failure_is_raised_not_swallowed(self):
        job, k32 = self.make_job()
        k32.AssignProcessToJobObject.return_value = 0
        job._last_error = lambda: 5          # Linux 无 ctypes.get_last_error：注入错误码
        with self.assertRaises(OSError):
            job.assign(4001, 1234)

    def test_tree_start_on_windows_kills_process_when_assignment_fails(self):
        job, k32 = self.make_job()
        k32.AssignProcessToJobObject.return_value = 0
        job._last_error = lambda: 5
        fake_process = mock.Mock(pid=1234)
        with mock.patch.object(aidp_proc.subprocess, "Popen", return_value=fake_process) as popen:
            with self.assertRaises(OSError):
                aidp_proc.Tree.start(["tool.exe"], windows=True, win_job=job)
        fake_process.kill.assert_called_once()
        self.assertEqual(popen.call_args.kwargs["creationflags"], aidp_proc.CREATE_NEW_PROCESS_GROUP | aidp_proc.CREATE_SUSPENDED)

    def test_resume_uses_matching_thread_and_closes_handles(self):
        job, k32 = self.make_job()
        k32.CreateToolhelp32Snapshot.return_value = 5001
        def first(handle, pointer):
            pointer._obj.th32OwnerProcessID = 1234
            pointer._obj.th32ThreadID = 4321
            return 1
        k32.Thread32First.side_effect = first
        k32.OpenThread.return_value = 5002
        k32.ResumeThread.return_value = 1
        job.resume(1234)
        k32.OpenThread.assert_called_once_with(2, False, 4321)
        k32.ResumeThread.assert_called_once_with(5002)
        k32.CloseHandle.assert_any_call(5001)
        k32.CloseHandle.assert_any_call(5002)

    def test_child_is_suspended_until_job_assignment(self):
        job = mock.Mock()
        process = mock.Mock(pid=1234)
        with mock.patch.object(aidp_proc.subprocess, "Popen", return_value=process) as popen:
            tree = aidp_proc.Tree.start(["tool.exe"], windows=True, win_job=job)
        self.assertTrue(popen.call_args.kwargs["creationflags"] & 0x4)
        calls = [call[0] for call in job.mock_calls]
        self.assertLess(calls.index("assign"), calls.index("resume"))
        tree.close()

    def test_windows_kill_cleans_descendants_after_parent_exit(self):
        job = mock.Mock()
        tree = aidp_proc.Tree(mock.Mock(), job=job, job_handle=123)
        tree.process.poll.return_value = 0
        tree.kill()
        job.terminate.assert_called_once_with(123)

    def test_cmd_meta_in_launcher_or_arguments_is_rejected(self):
        for argv in ([r"C:\\bad&dir\\mvn.cmd", "-o"], ["mvn.cmd", "%EXPAND%"]):
            with self.subTest(argv=argv), self.assertRaises(ValueError):
                aidp_proc.command_for_popen(argv, windows=True)

    def test_native_git_uses_resolved_executable_and_system_environment(self):
        import build_unit_test as build
        resolved = r"C:\Program Files\Git\cmd\git.exe"
        with mock.patch.object(build.os, "name", "nt"), \
                mock.patch.object(build.shutil, "which", return_value=resolved), \
                mock.patch.dict(os.environ, {"SystemRoot": r"C:\Windows"}), \
                mock.patch.object(build.aidp_proc, "run_tee", return_value={"timed_out": False, "rc": 0}) as run:
            build.git("C:/repo", "status")
        self.assertEqual(run.call_args.args[0][0], resolved)
        self.assertEqual(run.call_args.kwargs["env"]["SystemRoot"], r"C:\Windows")
        self.assertEqual(run.call_args.kwargs["env"]["GIT_CONFIG_NOSYSTEM"], "1")

    def test_cmd_launcher_is_wrapped_and_arguments_survive_quoting(self):
        argv = [r"C:\Program Files\apache maven\bin\mvn.cmd", "-o", "compiler:compile", "-Dname=中文 值"]
        command = aidp_proc.command_for_popen(argv, windows=True)
        self.assertIsInstance(command, str)
        self.assertIn(" /d /s /c ", command)
        self.assertIn(r'"C:\Program Files\apache maven\bin\mvn.cmd"', command)
        self.assertIn('"-Dname=中文 值"', command)
        self.assertEqual(aidp_proc.command_for_popen(["python", "-c", "x"], windows=True), ["python", "-c", "x"])
        self.assertEqual(aidp_proc.command_for_popen(argv, windows=False), argv)


@POSIX_ONLY
class AgentLoopLockModeTests(unittest.TestCase):
    """agent_loop 的 python 锁模式（无 flock / 原生 Windows 路径）：真实进程并发互斥与无解释器时明确失败。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / "project"
        (self.root / "memory").mkdir(parents=True)
        (self.root / "memory/aidp-config.yaml").write_text("development:\n  branch_policy: current\nscheduler:\n  agent: claude\n")
        subprocess.run(["git", "init", "-q", str(self.root)], check=True)
        self.marker = self.root / "marker"

    def env(self, **extra):
        values = dict(os.environ, AIDP_LOCK_MODE="python", AIDP_HOME=str(SCRIPTS.parent),
                      AIDP_PROJECT_ROOT=str(self.root), AIDP_AGENT="claude",
                      AIDP_AGENT_EXEC=f"sh -c 'echo ran >> {self.marker}; sleep 4' # {{prompt}}")
        values.update(extra)
        return values

    def run_once(self, env, cmd="sprint-selftest"):
        return subprocess.Popen(["bash", str(AGENT_LOOP), "--once", cmd], cwd=str(self.root), env=env,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)

    def test_concurrent_runs_are_mutually_exclusive_under_python_lock_mode(self):
        first = self.run_once(self.env())
        time.sleep(2)
        second = self.run_once(self.env())
        second.communicate(timeout=120)
        first.communicate(timeout=120)
        self.assertEqual(first.returncode, 0)
        self.assertEqual(second.returncode, 0)
        self.assertEqual(self.marker.read_text().split(), ["ran"], "持锁期间的第二轮绝不执行命令")
        log = (self.root / "memory/.aidp/logs/sprint-selftest.log").read_text(encoding="utf-8")
        self.assertIn("上一轮仍在运行，跳过", log)

    def test_no_usable_interpreter_fails_explicitly_with_exit_3(self):
        bindir = Path(self.tmp.name) / "onlytools"
        bindir.mkdir()
        for tool in ("bash", "sh", "tr", "sed", "uname", "date", "mkdir", "chmod", "cat", "grep", "printf",
                     "dirname", "basename", "git", "rm", "sleep", "env", "touch", "ls", "true", "false", "stat"):
            found = shutil.which(tool)
            if found:
                (bindir / tool).symlink_to(found)
        env = self.env(PATH=str(bindir))
        result = subprocess.run(["bash", str(AGENT_LOOP), "--once", "sprint-selftest"], cwd=str(self.root),
                                env=env, capture_output=True, text=True, timeout=120)
        self.assertEqual(result.returncode, 3, result.stderr)
        self.assertIn("找不到可用的 Python", result.stderr)
        self.assertFalse(self.marker.exists())


if __name__ == "__main__":
    unittest.main()
