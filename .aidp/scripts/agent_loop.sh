#!/usr/bin/env bash
# agent_loop.sh —— 以非交互模式唤起 AIDP 命令（Claude Code / Codex / DeepSeek Harness 通用）
#
# 两种形态：
#   "$AIDP_HOME/scripts/agent_loop.sh" --once sprint-autopilot --unattended  # 单次执行
#   "$AIDP_HOME/scripts/agent_loop.sh" 10m sprint-autopilot --unattended     # 前台循环
#
# 7×24 推荐由 `python3 $AIDP_HOME/scripts/aidp_scheduler.py install` 为开发链路与测试链路各装一个
# 操作系统定时任务，每个任务调用本脚本的 --once 形态。
#
# 每轮都会：
#   · 自动补齐 `--unattended --no-loop`（已带则不重复）——被操作系统调度唤起即「无人值守 + 有下一轮」；
#   · export AIDP_TICK_COMMAND=<命令>（Stop 护栏据此识别本进程是否在执行 autopilot tick）、
#     export ARGUMENTS="<参数>"（供原生命令正文读取）；
#   · 加载 ~/.config/aidp/env（可选，KEY=VALUE 行；放通知 webhook、CICD 令牌等凭据环境变量）；
#   · flock 互斥：同一命令上一轮未结束则本轮跳过（无 flock 或原生 Windows 时由 holder 进程 aidp_proc.py exclusive 持锁；无法加锁即告警退出非 0）；
#   · tick 硬超时（timeout → gtimeout → python3 回退）；所有非零退出写 memory/.aidp/alerts.jsonl，
#     连续达阈按原因/退出码通知一次并指数退避，成功清状态（`aidp_scheduler.py tick-result/tick-check`）；
#   · 日志追加到 memory/.aidp/logs/<命令>.log。
#
# Agent：AIDP_AGENT 环境变量 > memory/aidp-config.yaml 的 scheduler.agent（auto 时按 agent_env.py detect 取第一个）。
# 执行命令模板（{prompt} 为占位符）：AIDP_AGENT_EXEC > scheduler.exec.<agent> > 内置默认。
#   claude 内置默认：claude -p --permission-mode acceptEdits {prompt}
#   codex  内置默认：codex exec --sandbox workspace-write {prompt}
#   dsh    无内置默认：须在 scheduler.exec.dsh 或 AIDP_AGENT_EXEC 中配置（写法以所用版本官方文档为准）
# 各 CLI 的参数以所用版本官方文档为准；非交互执行需预授权工具权限，见 $AIDP_HOME/reference/agent-tools.md 第三节。
set -euo pipefail

SCRIPT_DIR="$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)"
AIDP_HOME="${AIDP_HOME:-$(CDPATH= cd -- "$SCRIPT_DIR/.." && pwd)}"
home_name="$(basename -- "$AIDP_HOME")"
host_name="$(basename -- "$(dirname -- "$AIDP_HOME")")"
if [ "$home_name" = "aidp" ] && { [ "$host_name" = ".claude" ] || [ "$host_name" = ".agents" ]; }; then
  default_root="$(CDPATH= cd -- "$AIDP_HOME/../.." && pwd)"
elif [ "$home_name" = ".claude" ] || [ "$home_name" = ".agents" ] || [ "$home_name" = ".aidp" ]; then
  default_root="$(CDPATH= cd -- "$AIDP_HOME/.." && pwd)"
else
  echo "[agent_loop] 非法 AIDP_HOME: $AIDP_HOME" >&2; exit 2
fi
root="${AIDP_PROJECT_ROOT:-$default_root}"
export AIDP_HOME AIDP_PROJECT_ROOT="$root"
cd "$root"

# 解释器选择：python3 / python 逐个 PATH 目录试运行，版本下限取自单一信源 PYTHON_MIN_VERSION。
# 只 command -v 不够：Windows 商店占位 python3 存在但执行返回 49 且无输出。
# PATH 扫描：set -f 防通配；跳过空项（POSIX 中空项=当前目录，不执行当前目录里的程序）；相对目录转绝对路径。
PY_MIN="$(tr -d ' \t\r\n' <"$SCRIPT_DIR/PYTHON_MIN_VERSION")"
[ -n "$PY_MIN" ] || { echo "[agent_loop] ⛔ 缺少 PYTHON_MIN_VERSION" >&2; exit 3; }
export PYTHONUTF8=1   # 子进程（含 python 编写的 Agent 辅助脚本）统一 UTF-8，不依赖 Windows 默认代码页
aidp_pick_python() (
  set -f
  for c in python3 python; do
    IFS=:
    for d in $PATH; do
      [ -n "$d" ] || continue
      case "$d" in /*|[A-Za-z]:*) ;; *) d="$PWD/$d" ;; esac
      for p in "$d/$c" "$d/$c.exe"; do
        [ -f "$p" ] && [ -x "$p" ] || continue
        if "$p" -c 'import sys; m = tuple(int(x) for x in sys.argv[1].split(".")); sys.exit(sys.version_info[:len(m)] < m)' "$PY_MIN" </dev/null >/dev/null 2>&1; then
          printf '%s' "$p"; exit 0
        fi
      done
    done
  done
  exit 1
)
if ! python3 -c 'import sys; m = tuple(int(x) for x in sys.argv[1].split(".")); sys.exit(sys.version_info[:len(m)] < m)' "$PY_MIN" </dev/null >/dev/null 2>&1; then
  # python3 不可用时必须选出替代解释器，否则明确失败（不得继续跑坏的 python3）
  if ! _py="$(aidp_pick_python)"; then
    echo "[agent_loop] ⛔ 找不到可用的 Python ${PY_MIN}+（已扫描 PATH 中的 python3、python；Windows 商店占位 python3 不算）" >&2
    exit 3
  fi
  _shim="$root/memory/.aidp/bin"
  _pq="$(printf '%s' "$_py" | sed "s/'/'\\''/g")"
  if ! mkdir -p "$_shim" 2>/dev/null || ! printf "#!/bin/sh\nexec '%s' \"\$@\"\n" "$_pq" >"$_shim/python3" || ! chmod +x "$_shim/python3"; then
    echo "[agent_loop] ⛔ 无法写入 python3 转发壳：$_shim" >&2
    exit 3
  fi
  PATH="$_shim:$PATH"; export PATH
fi

# Git Bash 会转换传给原生程序的路径参数，但不会普遍转换自定义环境变量。
# 把运行根传作 argv 后由原生 Python 规范为 D:/...，供其后所有 Python 子进程读取。
if [ "$(python3 -c 'import os; print(os.name)')" = nt ]; then
  AIDP_HOME=$(python3 -c 'from pathlib import Path; import sys; print(Path(sys.argv[1]).resolve().as_posix())' "$AIDP_HOME") || exit 3
  root=$(python3 -c 'from pathlib import Path; import sys; print(Path(sys.argv[1]).resolve().as_posix())' "$root") || exit 3
  export AIDP_HOME AIDP_PROJECT_ROOT="$root"
fi

usage() {
  echo "用法: $0 --once <命令名> [参数...]" >&2
  echo "      $0 <间隔，如 5m|10m|1h> <命令名> [参数...]" >&2
  exit 2
}
[ $# -ge 2 ] || usage

once=0
secs=0
if [ "$1" = "--once" ]; then
  once=1; shift
else
  interval="$1"; shift
  case "$interval" in
    *s) secs=${interval%s} ;;
    *m) secs=$(( ${interval%m} * 60 )) ;;
    *h) secs=$(( ${interval%h} * 3600 )) ;;
    *) usage ;;
  esac
fi
[ $# -ge 1 ] || usage
cmd="$1"; shift
orig_rest=("$@")   # 锁持有者（holder）重新调用本脚本时使用：--once <cmd> <原参数>

# 参数补齐：--unattended / --no-loop
extra=()
has_unattended=0; has_no_loop=0
for t in "$@"; do
  [ "$t" = "--unattended" ] && has_unattended=1
  [ "$t" = "--no-loop" ] && has_no_loop=1
done
[ "$has_unattended" = 1 ] || extra+=("--unattended")
[ "$has_no_loop" = 1 ] || extra+=("--no-loop")
args="$* ${extra[*]:-}"
args="$(echo "$args" | sed -e 's/^ *//' -e 's/ *$//')"

# KEY=VALUE 仅作数据读取，NUL 分隔直接 export；禁止 source/eval 执行凭据文件。
while IFS= read -r -d '' env_key && IFS= read -r -d '' env_value; do
  export "$env_key=$env_value"
done < <(python3 - "$SCRIPT_DIR" <<'PY'
import sys
sys.path.insert(0, sys.argv[1])
from aidp_scheduler import env_file_values
for key, value in env_file_values().items():
    sys.stdout.buffer.write(key.encode() + b'\0' + value.encode() + b'\0')
PY
)

cfg_get() {
  # $1 = agent | exec.<agent>
  python3 - "$1" <<'PY' 2>/dev/null || true
import os, sys
sys.path.insert(0, os.path.join(os.environ["AIDP_HOME"], "scripts"))
import aidp_config
c = aidp_config.scheduler_config(".")
k = sys.argv[1]
if k == "agent":
    print(c.get("agent") or "auto")
elif k.startswith("exec."):
    print((c.get("exec") or {}).get(k[5:], ""))
PY
}

configure_agent() {
agent="${AIDP_AGENT:-}"
if [ -z "$agent" ]; then
  agent="$(cfg_get agent)"
  [ -n "$agent" ] || agent=auto
fi
if [ "$agent" = "auto" ]; then
  agent="$(python3 "$AIDP_HOME/scripts/agent_env.py" detect | python3 -c 'import json,sys; print(json.load(sys.stdin)["agents"][0])')" || return 2
fi
agent="${agent%%,*}"

case "$agent" in
  codex)  prompt="\$${cmd} ${args}"; default_exec='codex exec --sandbox workspace-write {prompt}' ;;
  dsh)    prompt="/${cmd} ${args}";  default_exec='' ;;
  claude) prompt="/${cmd} ${args}";  default_exec='claude -p --permission-mode acceptEdits {prompt}' ;;
  *) echo "[agent_loop] 未知 Agent: $agent" >&2; return 2 ;;
esac
exec_tpl="${AIDP_AGENT_EXEC:-}"
[ -n "$exec_tpl" ] || exec_tpl="$(cfg_get "exec.$agent")"
[ -n "$exec_tpl" ] || exec_tpl="$default_exec"
if [ -z "$exec_tpl" ]; then
  echo "[agent_loop] Agent=$agent 没有内置的非交互执行命令：请在 memory/aidp-config.yaml 的 scheduler.exec.$agent" \
       "或环境变量 AIDP_AGENT_EXEC 中配置（{prompt} 为占位符，写法以该 Agent 当前版本官方文档为准）" >&2
  return 2
fi
}

export AIDP_TICK_COMMAND="$cmd"
export ARGUMENTS="$args"

mkdir -p memory/.aidp/locks memory/.aidp/logs
lock="memory/.aidp/locks/loop-${cmd}.lock"
log="memory/.aidp/logs/${cmd}.log"

# 告警旁路：追加本地告警台账（与 autopilot_fail_handle / notify 同一写口 aidp_paths.append_alert）。
# ⛔ cron 下 stderr 直接被丢弃，只打 stderr = 没告警；必须落台账。
loop_alert() {
  # $1 = kind，$2 = message
  python3 - "$1" "$2" "$cmd" <<'PY' 9>&- 2>>"$log" || printf '🚨 [AIDP-ALERT] %s %s\n' "$1" "$2" >&2
import os, sys
sys.path.insert(0, os.path.join(os.environ["AIDP_HOME"], "scripts"))
import aidp_paths
aidp_paths.append_alert(".", kind=sys.argv[1], source="agent_loop", command=sys.argv[3], message=sys.argv[2])
PY
}

# ★ 平台预检（macOS 默认既无 flock 也无 timeout）。
#   ⛔ 旧写法 `if ! flock -n 9` 在缺 flock 时拿到 127，被当成「上一轮仍在运行」→ 每轮静默跳过、exit 0，
#   整条链路零信号停摆。缺 flock 时退回 python3 file_lock（POSIX flock(2) 锁挂在打开的文件描述上，子进程加的锁
#   在本 subshell 的 fd 9 关闭前一直有效）；两者都不可用 → 告警并以非 0 退出。
lock_mode=flock
case "$(uname -s 2>/dev/null)" in MINGW*|MSYS*|CYGWIN*) native_windows=1 ;; *) native_windows=0 ;; esac
if [ "${AIDP_LOCK_MODE:-}" = python ] || [ "$native_windows" = 1 ] || ! command -v flock >/dev/null 2>&1; then
  # python 模式：由 aidp_proc.py exclusive 作为持锁 holder 存活于整条命令期间（不是短命进程取 fd 再退出）。
  lock_mode=python
  if ! python3 -c 'import sys; sys.path.insert(0, sys.argv[1]); import file_lock, aidp_proc' "$SCRIPT_DIR" >/dev/null 2>&1; then
    loop_alert loop-lock-unavailable "file_lock/aidp_proc 不可用，${cmd} 无法互斥，本轮拒绝执行"
    echo "[agent_loop] $(date '+%F %T') ⛔ file_lock 不可用，拒绝执行" >>"$log"
    exit 3
  fi
fi
# 硬超时执行器：GNU timeout → gtimeout（Homebrew coreutils）→ aidp_proc 回退。
# ⛔ Windows 自带的 timeout.exe 是 sleep 命令，不是超时器：必须确认是 GNU 版本。
timeout_bin=""
if command -v timeout >/dev/null 2>&1 && timeout --version 2>/dev/null | grep -q GNU; then timeout_bin=timeout
elif command -v gtimeout >/dev/null 2>&1 && gtimeout --version 2>/dev/null | grep -q GNU; then timeout_bin=gtimeout
fi

# holder 标识只在本次脚本入口消费，绑定原生 PID 与准确锁路径；不泄漏给后续嵌套命令。
lock_owner=""
if [ "$lock_mode" = python ] && [ -n "${AIDP_LOCK_OWNER_PID:-}" ]; then
  lock_path_native=$(python3 -c 'from pathlib import Path; import sys; print(Path(sys.argv[1]).resolve())' "$lock") || exit 3
  case "$AIDP_LOCK_OWNER_PID" in
    *[!0-9]*|0) ;;
    *) [ "${AIDP_LOCK_HELD:-}" = "$AIDP_LOCK_OWNER_PID:$lock_path_native" ] && lock_owner="$AIDP_LOCK_OWNER_PID" ;;
  esac
fi
unset AIDP_LOCK_HELD AIDP_LOCK_OWNER_PID

# 非阻塞取锁：0 = 取得；1 = 被占；2 = 加锁机制出错。
# python 模式下锁由 holder 持有（见 run_locked）；无 holder 的 python 模式 = 无锁，必须拒绝。
try_lock() {
  if [ "$lock_mode" = flock ]; then
    flock -n 9
    return $?
  fi
  if [ -n "$lock_owner" ]; then
    return 0
  fi
  return 2
}

run_one() {
  (
    lrc=0
    try_lock || lrc=$?
    if [ "$lrc" = 1 ]; then
      echo "[agent_loop] $(date '+%F %T') ${cmd} 上一轮仍在运行，跳过" >>"$log"
      exit 0
    elif [ "$lrc" != 0 ]; then
      # ⛔ 加锁机制本身出错 ≠ 锁被占：当成「跳过」就是静默停摆
      loop_alert loop-lock-error "${cmd} 加锁失败（mode=${lock_mode} rc=${lrc}），本轮拒绝执行"
      echo "[agent_loop] $(date '+%F %T') ⛔ 加锁失败（mode=${lock_mode} rc=${lrc}）" >>"$log"
      exit 3
    fi
    # 直接 tick 的持久占位同样在此锁内读写；短命 Python 只做原子准入，不冒充跨工具持锁。
    reserved=0
    python3 - "$lock" "$cmd" <<'PY' 9>&- >>"$log" 2>&1 || reserved=$?
import json, os, sys, time
try:
    with open(sys.argv[1], encoding="utf-8") as fh:
        raw = fh.read().strip()
    rec = json.loads(raw) if raw else {}
    if not isinstance(rec, dict):
        raise ValueError("invalid lock record")
except (OSError, ValueError):
    sys.exit(3)
if rec.get("owner") != "session":
    sys.exit(0)
# ★ 交互会话遗留占位（关会话未 finish）会让 OS 调度每轮静默跳过；不自动回收（原 tick 可能仍在改文件），
#   但占位超过 30 分钟必须出声：每小时至多一条本地告警，等 watchdog 的 hung 判定之前就让人看到。
try:
    age = int(time.time()) - int(rec.get("started_at") or 0)
    marker = sys.argv[1] + ".session-skip-alerted"
    stale_marker = (not os.path.exists(marker)) or time.time() - os.path.getmtime(marker) > 3600
    if rec.get("started_at") and age >= 1800 and stale_marker:
        sys.path.insert(0, os.path.join(os.environ["AIDP_HOME"], "scripts"))
        import aidp_paths
        aidp_paths.append_alert(".", kind="loop-session-placeholder", source="agent_loop", command=sys.argv[2],
            message=f"{sys.argv[2]} 的交互会话占位已持续 {age}s 未 finish，OS 调度每轮都被跳过；"
                    "确认原 tick 已停止后，用其原 token 执行 autopilot_tick_flags.py finish（禁止删锁文件）")
        open(marker, "a").close(); os.utime(marker, None)
except Exception:  # noqa: BLE001 —— 告警旁路，不影响跳过决定
    pass
sys.exit(4)
PY
    if [ "$reserved" = 4 ]; then
      echo "[agent_loop] $(date '+%F %T') ${cmd} 直接 tick 尚未 finish，跳过" >>"$log"
      exit 0
    elif [ "$reserved" != 0 ]; then
      loop_alert loop-lock-error "${cmd} 锁记录不可读，本轮拒绝执行"
      exit 3
    fi
    # 本轮令牌先于准入生成：既是 lock 记录的 token，也是无头授权来源的 request_id。
    export AIDP_TICK_TOKEN
    AIDP_TICK_TOKEN=$(python3 -c 'import uuid; print(uuid.uuid4().hex)' 9>&-)
    # 本轮 owner = 持有链路锁、在 agent 存活期间常驻的本 shell：派发槽据此 PID 判活，owner 退出即可回收。
    export AIDP_TICK_OWNER_PID="${lock_owner:-${BASHPID:-$$}}"
    # 只有取得链路锁且无直接 tick 占位才消费退避轮；跳过不是执行成功或失败。
    # tick-check 是唯一准入判据：退避、测试委派核验（独立测试进程只继承具体父子委派，不靠命令名获得权限）、
    # autopilot 的授权来源与预算耗尽处置都在其中完成，本脚本只消费其 JSON，不再重算而漂移。
    admission=0
    admission_out=$(python3 "$AIDP_HOME/scripts/aidp_scheduler.py" tick-check --root "$root" --command "$cmd" \
      --token "$AIDP_TICK_TOKEN" --tick-args="$args" --json 9>&- 2>>"$log") || admission=$?
    printf '%s\n' "$admission_out" >>"$log"
    admission_get() {
      printf '%s' "$admission_out" | python3 -c 'import json,sys; v=json.load(sys.stdin).get(sys.argv[1]); print(v if isinstance(v,str) else "")' "$1" 9>&- 2>/dev/null || true
    }
    if [ "$admission" = 4 ] || [ "$admission" = 5 ]; then
      # 4 = 退避 / 待测版本无可信委派；5 = 无授权来源。后两者已由 tick-check 写本地告警并刷新心跳。
      echo "[agent_loop] $(date '+%F %T') ${cmd} 跳过本轮（原因：$(admission_get reason)）" >>"$log"
      exit 0
    elif [ "$admission" != 0 ]; then
      loop_alert loop-state-error "${cmd} 读取退避状态失败（rc=${admission}），本轮拒绝执行"
      exit "$admission"
    fi
    AIDP_EXECUTION_CONTEXT=""
    if [ "$cmd" = sprint-aiauto-test ]; then
      AIDP_EXECUTION_CONTEXT="$(admission_get execution_context)"
      export AIDP_EXECUTION_CONTEXT
    elif [ "$cmd" = sprint-autopilot ]; then
      # 授权来源只来自用户 install 时记录的持续指令（kind=explicit-command、request_id=本轮令牌）；
      # 已有根带持续来源 / 用户已选 project-policy 时无需供给。
      auth_json="$(admission_get authorization_source)"
      if [ -n "$auth_json" ]; then
        AUTHORIZATION_SOURCE_JSON="$auth_json"
        export AUTHORIZATION_SOURCE_JSON
      fi
    fi
    # ★ 取得锁之后才写本轮起点（锁文件以 `>>` 打开、不截断）：aidp_scheduler watchdog 据此算持锁时长。
    #   ⛔ 旧写法 `9>"$lock"` 在 flock 之前就截断文件 —— 每次「跳过」都刷新 mtime，
    #   用 mtime 估 tick 起点的挂死判定因此永不触发。
    printf '{"owner":"agent_loop","pid":%s,"token":"%s","started_at":%s}\n' "${BASHPID:-$$}" "$AIDP_TICK_TOKEN" "$(date +%s)" >"$lock" || exit 3
    log_offset=$(python3 -c 'import os,sys; print(os.path.getsize(sys.argv[1]))' "$log" 9>&-)
    rc=0
    configure_agent >>"$log" 2>&1 || rc=$?
    if [ "$rc" != 0 ]; then
      echo "[agent_loop] Agent 配置失败，请检查 scheduler.exec.${agent:-auto}，见 $log" >&2
      python3 "$AIDP_HOME/scripts/aidp_scheduler.py" tick-result --root "$root" --command "$cmd" \
        --rc "$rc" --log "$log" --log-offset "$log_offset" --quiet 9>&- >>"$log" 2>&1 || true
      exit "$rc"
    fi
    # 提示词由 configure_agent 生成，委派上下文必须在其后追加；变量只来自上面已验真的交接。
    if [ -n "${AIDP_EXECUTION_CONTEXT:-}" ] && [ "$cmd" = sprint-aiauto-test ]; then
      prompt="$prompt --execution-context $(printf '%q' "$AIDP_EXECUTION_CONTEXT")"
    fi
    quoted=$(printf '%q' "$prompt")
    echo "[agent_loop] $(date '+%F %T') 开始 agent=$agent prompt=$prompt" >>"$log"
    cmdline="${exec_tpl//\{prompt\}/$quoted}"
    # ★ tick 必须有硬超时。⛔ 裸执行没有上限时的失效形态是**最安静的一种**：
    #   Agent 进程挂死（网络悬停 / 模型侧无响应 / 等一个永不回来的工具结果）→ 本函数永不返回
    #   → 互斥锁被永久持有 → 之后每次调度都走上面的「上一轮仍在运行，跳过」
    #   → watchdog 看见锁被持有就判 `running` → **永不 stale、永不告警、台账一行不写**。
    #   整条 7×24 链路静默停摆，且没有任何恢复路径。
    #   `AIDP_TICK_MAX_SECONDS=0` 可显式关掉（不推荐）。
    # 环境变量优先，其次 memory/aidp-config.yaml 的 scheduler.tick_max_seconds，最后 7200。
    # ★ 执行行一律 `9>&-`：tick 里 nohup 拉起的常驻进程（dev server / chrome）若继承 fd 9，
    #   会在 tick 结束后永久持锁，后续每轮都被判「上一轮仍在运行」。
    tick_max=$(python3 - "$SCRIPT_DIR" "$root" <<'PY' 9>&-
import os, sys
sys.path.insert(0, sys.argv[1])
from aidp_scheduler import effective_tick_max
print(effective_tick_max(sys.argv[2], env=os.environ))
PY
    )
    if [ "$tick_max" -gt 0 ] 2>/dev/null; then
      if [ -n "$timeout_bin" ]; then
        "$timeout_bin" --signal=TERM --kill-after=60 "$tick_max" bash -c "$cmdline" 9>&- >>"$log" 2>&1 || rc=$?
      else
        python3 "$SCRIPT_DIR/aidp_proc.py" run --timeout "$tick_max" --kill-after 60 -- bash -c "$cmdline" 9>&- >>"$log" 2>&1 || rc=$?
      fi
      if [ "$rc" = 124 ] || [ "$rc" = 137 ]; then
        echo "[agent_loop] $(date '+%F %T') ⏱️ 本轮超过 ${tick_max}s 上限，已终止（rc=$rc）" >>"$log"
        printf '🚨 [AIDP-ALERT] %s tick 超过 %ss 上限被终止（rc=%s），见 %s\n' \
          "$cmd" "$tick_max" "$rc" "$log" >&2
      fi
    else
      printf '⚠️ [agent_loop] AIDP_TICK_MAX_SECONDS=0，本轮 tick 无硬超时保护（挂死将静默停摆）\n' >&2
      bash -c "$cmdline" 9>&- >>"$log" 2>&1 || rc=$?
    fi
    echo "[agent_loop] $(date '+%F %T') 结束 rc=$rc" >>"$log"
    # 所有非零退出记账、按本轮日志归因并退避；只有成功执行清零。保留 Agent 原始 rc。
    python3 "$AIDP_HOME/scripts/aidp_scheduler.py" tick-result --root "$root" --command "$cmd" \
      --rc "$rc" --tick-max "$tick_max" --log "$log" --log-offset "$log_offset" --quiet 9>&- >>"$log" 2>&1 || true
    exit "$rc"
  ) 9>>"$lock"
}

# python 锁模式：holder 在整轮 run_one 期间持有锁（Windows LockFileEx 与其他 file_lock 调用同文件同区域竞争）。
# holder 以 --once 重新调用本脚本，env AIDP_LOCK_HELD 标记「锁已由 holder 持有」。无锁绝不继续。
run_locked() {
  if [ "$lock_mode" = python ] && [ -z "$lock_owner" ]; then
    python3 "$SCRIPT_DIR/aidp_proc.py" exclusive --lock "$lock" --busy-exit 0 \
      --busy-log "$log" --busy-message "${cmd} 上一轮仍在运行，跳过" -- \
      bash "$SCRIPT_DIR/agent_loop.sh" --once "$cmd" "${orig_rest[@]}"
    return $?
  fi
  run_one
}

if [ "$once" = 1 ]; then
  python3 "$AIDP_HOME/scripts/aidp_scheduler.py" watchdog --quiet >>"$log" 2>&1 || true
  run_locked || exit $?
  exit 0
fi

echo "[agent_loop] command=$cmd interval=${secs}s（日志：$log）" >&2
while true; do
  python3 "$AIDP_HOME/scripts/aidp_scheduler.py" watchdog --quiet >>"$log" 2>&1 || true
  run_locked || true   # 单轮失败已持久记账；前台守护仍须等到下一轮，不能被 set -e 退出。
  sleep "$secs"
done
