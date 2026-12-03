#!/usr/bin/env python3
"""静态识别常见 shell 写目标；不执行命令，不把未知动态写入当成安全。

API analyze(command, cwd, env=None) -> {targets, uncertain, reasons}。
这是入口协议的误操作护栏，不是任意程序/恶意 shell 的安全沙箱。
"""
from __future__ import annotations

import ast
import fnmatch
import glob
import os
from pathlib import Path
import re
import shlex
import tempfile
import uuid

from aidp_paths import runtime_dir

ASSIGN = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)=(.*)$", re.S)
VARIABLE = re.compile(r"\$(?:\{([A-Za-z_][A-Za-z0-9_]*)\}|([A-Za-z_][A-Za-z0-9_]*))")
SHELLS = {"bash", "sh", "dash", "zsh"}
WRITERS = {"sed", "tee", "cp", "mv", "install", "rm", "touch", "mkdir", "truncate", "chmod", "chown", "ln"}
SEPARATORS = {";", "&&", "||", "|", "&", "|&", "(", ")"}
REDIRECTS = {">", ">>", ">|", "&>", "&>>", ">&", "<", "<<", "<<<", "<&", "<>"}

HEREDOC_OP = re.compile(r"<<(-?)[ \t]*(?:'([^'\n]*)'|\"([^\"\n]*)\"|(\\?)([A-Za-z0-9_.-]+))")
DATA_READERS = {"cat", "rg", "grep", "egrep", "fgrep", "head", "tail", "wc", "sort", "uniq", "cut", "tr", "read",
                "jq", "awk", "sed", "diff", "cmp", "base64", "tee", "docker"}
FILE_HANDLE_METHODS = {"write", "writelines", "flush", "close", "read", "readline", "readlines", "seek", "tell"}
SAFE_CALL_METHODS = {
    "replace", "strip", "lstrip", "rstrip", "split", "rsplit", "splitlines", "join", "format", "startswith",
    "endswith", "lower", "upper", "title", "encode", "decode", "append", "extend", "insert", "pop", "items",
    "keys", "values", "add", "update", "setdefault", "copy", "count", "index", "find", "rfind", "sub", "subn",
    "findall", "finditer", "search", "match", "fullmatch", "group", "groups", "compile", "dedent", "sort",
    "isdigit", "isalpha", "partition", "rpartition", "relative_to", "with_suffix", "resolve", "joinpath",
    "as_posix", "parent", "name", "exit",
}
SAFE_CALL_NAMES = {"sorted", "enumerate", "range", "list", "dict", "set", "tuple", "min", "max", "sum", "any",
                   "all", "zip", "reversed", "float", "isinstance", "sys.exit", "exit", "format", "abs", "round"}
SAFE_CALL_NAMES |= {"yaml.safe_load", "yaml.safe_load_all", "yaml.load", "yaml.full_load"}  # 只读解析
SAFE_CALL_PREFIXES = ("re.", "os.path.", "json.", "textwrap.", "math.", "datetime.", "time.", "string.")

# git 子命令：commit/tag/notes 只写 .git 元数据，消息来自 -m / -F（含 stdin），不产生工作区写目标
GIT_MESSAGE_SUBS = {"commit", "tag", "notes"}
GIT_PATH_SUBS = {"mv", "rm"}          # 按 mv/rm 同口径解析路径
GLOB_CHARS = "*?["


def git_subcommand(args):
    """跳过 git 全局选项后的子命令下标；无子命令返回 None。-C/-c 另行处理。"""
    i = 0
    while i < len(args):
        a = args[i]
        if a in {"-C", "-c", "--namespace", "--exec-path"} or a in {"--git-dir", "--work-tree"}:
            i += 2
        elif a.startswith("-"):
            i += 1
        else:
            return i
    return None


def strip_heredocs(text):
    """剥离 here-document 正文，返回 (无正文命令文本, 按出现顺序的正文列表)。

    正文是 stdin 数据，不是命令；不剥离会把正文里的 > / ; 误当成写入。
    """
    out, docs, pending = [], [], []
    i, size, quote = 0, len(text), None
    while i < size:
        char = text[i]
        if quote:
            out.append(char)
            if char == "\\" and quote == '"' and i + 1 < size:
                out.append(text[i + 1])
                i += 2
                continue
            if char == quote:
                quote = None
            i += 1
            continue
        if char == "\\" and i + 1 < size:
            out.append(text[i:i + 2])
            i += 2
            continue
        if char in "\"'":
            quote = char
        elif char == "#" and (i == 0 or text[i - 1] in " \t\n;|&()"):
            end = text.find("\n", i)
            end = size if end < 0 else end
            out.append(text[i:end])
            i = end
            continue
        elif text.startswith("<<<", i):
            out.append("<<<")
            i += 3
            continue
        elif text.startswith("<<", i):
            match = HEREDOC_OP.match(text, i)
            if match:
                delimiter = match.group(2) if match.group(2) is not None else (
                    match.group(3) if match.group(3) is not None else match.group(5))
                quoted = match.group(5) is None or bool(match.group(4))
                pending.append((delimiter, bool(match.group(1)), quoted))
                out.append("<< __AIDP_HEREDOC__")
                i = match.end()
                continue
        elif char == "\n" and pending:
            out.append("\n")
            i += 1
            for delimiter, strip_tabs, quoted in pending:
                body = []
                while i < size:
                    end = text.find("\n", i)
                    line = text[i:] if end < 0 else text[i:end]
                    i = size if end < 0 else end + 1
                    if (line.lstrip("\t") if strip_tabs else line) == delimiter:
                        break
                    body.append(line)
                docs.append({"delimiter": delimiter, "quoted": quoted,
                             "body": "\n".join(body) + ("\n" if body else "")})
            pending = []
            continue
        out.append(char)
        i += 1
    for delimiter, _, quoted in pending:
        docs.append({"delimiter": delimiter, "quoted": quoted, "body": ""})
    return "".join(out), docs


def command_text(value):
    """Claude string / Codex argv；argv 必须 quote 后再解析，不能空格拼接。"""
    if isinstance(value, str) and value.strip():
        return value
    if isinstance(value, list) and value and all(isinstance(x, str) for x in value):
        return shlex.join(value)
    raise ValueError("shell command 必须是非空字符串或 argv 字符串数组")


def _tokens(text):
    # 保留引号内换行；外部换行是命令分隔符。
    out, quote, escaped, comment = [], None, False, False
    for char in text:
        if comment:
            if char != "\n":
                continue
            comment = False
        if not quote and not escaped and char == "#" and (not out or out[-1][-1:] in " \t;|&()"):
            comment = True
            continue
        if escaped:
            out.append(char)
            escaped = False
            continue
        if char == "\\" and quote != "'":
            escaped = True
        elif char in "\"'":
            if quote == char:
                quote = None
            elif quote is None:
                quote = char
        out.append(" ; " if char == "\n" and quote is None else char)
    lex = shlex.shlex("".join(out), posix=True, punctuation_chars=";&|<>()")
    lex.whitespace_split = True
    lex.commenters = ""
    return list(lex)


class _Analysis:
    def __init__(self):
        self.targets = []
        self.writes = []
        self.reasons = []
        self.trusted_eval = set()
        self.cwd_mutation = False
        self.metadata_operations_only = True
        self.command_variables = set()
        self.conditional_assignments = set()
        self.details = []      # 结构化拒绝原因：category/fragment/reason
        self.external = []     # 容器/外部副作用：不是仓库文件直写，由调用方走授权提示
        self.heredocs = []     # 已剥离正文、按出现顺序等待消费的 here-document

    def unknown(self, reason, category="other", fragment=None):
        text = reason if not fragment else "%s：%s" % (reason, fragment)
        if text not in self.reasons:
            self.reasons.append(text)
            self.details.append({"category": category, "reason": reason,
                                 "fragment": fragment or ""})

    def side_effect(self, kind, fragment):
        item = {"kind": kind, "fragment": fragment}
        if item not in self.external:
            self.external.append(item)

    def expand(self, value, env):
        def substitute(match):
            name = match.group(1) or match.group(2)
            return str(env[name]) if name in env else match.group(0)
        value = VARIABLE.sub(substitute, value)
        # 连先前的 cwd 命令别名也保留：分支末次赋值不能抹掉另一条路径上的 cd。
        if re.search(r"(?:^|\s)(?:cd|pushd|popd)(?:\s|$)", value):
            self.cwd_mutation = True
        if "__AIDP_DYNAMIC" in value or any(c in value for c in ("$", "`", "*", "?", "[", "{", "\n", "\x00")):
            return None
        return value

    def path(self, value, cwd, env):
        value = self.expand(value, env)
        if not value or value == "-":
            return None
        if value.startswith("~/"):
            home = env.get("HOME")
            if not home:
                return None
            value = home + value[1:]
        elif value.startswith("~"):
            return None
        path = Path(value)
        return str(Path(os.path.normpath(path if path.is_absolute() else Path(cwd) / path)))

    def write(self, value, cwd, env, *, metadata=False):
        # 条件元数据例外只覆盖重定向/mkdir；ln/cp/mv 等可能改变后续路径含义。
        self.metadata_operations_only = self.metadata_operations_only and metadata
        target = self.path(value, cwd, env)
        if target is None:
            scratch = self.scratch_wildcard_dir(value, cwd, env)
            if scratch is not None:
                self.write(scratch, cwd, env, metadata=metadata)
                return
            self.unknown("写目标含未解析变量、通配符或动态展开", "wildcard", value)
        else:
            if target not in self.targets:
                self.targets.append(target)
            # 同一个目标在不同上下文下重复写，仍需逐条校验；不记录其他环境变量。
            binding = {key: env[key] for key in ("AIDP_EXECUTION_CONTEXT",) if key in env}
            self.writes.append({"target": target, "env": binding,
                                "variable_path": bool(VARIABLE.search(value))})

    def scratch_wildcard_dir(self, value, cwd, env):
        """scratch 目录下「仅末段带通配符」的写目标 → 其所在目录；不满足安全条件返回 None。

        只放行 /tmp、系统临时目录与 memory/.aidp/scratch 下形如 `/tmp/aidp-*.log` 的清理类写入：
        目录部分必须是字面量、末段通配符前至少 3 个字面字符、且模式不得匹配到当前仓库的任一祖先目录。
        """
        if any(c in value for c in "$`{\n\x00~") or not any(c in value for c in GLOB_CHARS):
            return None
        raw = Path(value)
        abs_path = os.path.normpath(raw if raw.is_absolute() else Path(cwd) / raw)
        head, tail = os.path.split(abs_path)
        if any(c in head for c in GLOB_CHARS) or not any(c in tail for c in GLOB_CHARS):
            return None
        literal = re.split(r"[*?\[]", tail, 1)[0]
        if len(literal) < 3:
            return None
        roots = {"/tmp", os.path.realpath(tempfile.gettempdir()), os.path.join(runtime_dir(cwd), "scratch")}
        if not any(head == r or head.startswith(r.rstrip(os.sep) + os.sep) for r in roots):
            return None
        here = Path(cwd).resolve()
        for ancestor in [here, *here.parents]:
            if fnmatch.fnmatchcase(str(ancestor), abs_path):
                return None
        return head

    def _tick_flags_export(self, command, cwd):
        """只信任与 helper 同一安装目录的固定导出契约，不执行脚本。"""
        try:
            argv = _tokens(command)
        except ValueError:
            return False
        if len(argv) < 3 or not re.fullmatch(r"python(?:[23](?:\.\d+)?)?", Path(argv[0]).name):
            return False
        path = Path(argv[1])
        path = path if path.is_absolute() else Path(cwd) / path
        if path.resolve() != Path(__file__).resolve().with_name("autopilot_tick_flags.py"):
            return False
        args, shell, command_seen = argv[2:], False, False
        while args:
            option = args.pop(0)
            if option == "--shell" and not shell:
                shell = True
            elif option == "--command" and not command_seen and args and args[0] in {"autopilot", "aiauto-test"}:
                args.pop(0)
                command_seen = True
            elif option in {"--command=autopilot", "--command=aiauto-test"} and not command_seen:
                command_seen = True
            else:
                return False
        return shell

    def _remember_assignments(self, text, env):
        """仅把前面完整语句中的常量赋值提供给后续命令替换。"""
        try:
            words = _tokens(text)
        except ValueError:
            return
        if words and words[0] == "export":
            words = words[1:]
        if not words or not all(ASSIGN.match(word) for word in words):
            return
        for word in words:
            key, value = ASSIGN.match(word).groups()
            env[key] = self.expand(value, env) or "__AIDP_DYNAMIC__"

    def substitutions(self, text, cwd, env, depth):
        """分析实际执行的替换；替换输出标为动态，不能成为已知写目标。"""
        out, quote, i, statement = [], None, 0, 0
        env = dict(env)
        while i < len(text):
            char = text[i]
            if quote is None and char == "#" and (i == 0 or text[i - 1] in " \t\n;|&()"):
                end = text.find("\n", i)
                if end == -1:
                    out.append(text[i:])
                    break
                self._remember_assignments("".join(out[statement:]), env)
                out.append(text[i:end + 1])
                statement = len(out)
                i = end + 1
                continue
            if char == "\\" and quote != "'" and i + 1 < len(text):
                out.append(text[i:i + 2])
                i += 2
                continue
            if char in "\"'":
                if quote == char:
                    quote = None
                elif quote is None:
                    quote = char
            start = (text.startswith("$(", i) or (quote is None and text[i:i + 2] in {"<(", ">("}))
            backtick = char == "`" and quote != "'"
            if quote != "'" and (start or backtick):
                offset = 1 if backtick else 2
                end, nesting, inner_quote = i + offset, 1, None
                while end < len(text):
                    current = text[end]
                    if current == "\\" and inner_quote != "'":
                        end += 2
                        continue
                    if current in "\"'" and not backtick:
                        if inner_quote == current:
                            inner_quote = None
                        elif inner_quote is None:
                            inner_quote = current
                    if inner_quote is None:
                        if backtick and current == "`":
                            break
                        if not backtick:
                            if current == "(":
                                nesting += 1
                            elif current == ")":
                                nesting -= 1
                                if not nesting:
                                    break
                    end += 1
                if end >= len(text):
                    self.unknown("命令替换未闭合")
                    return text
                inner = text[i + offset:end]
                self.shell(inner, cwd, env, depth + 1)
                if quote == '"' and text.startswith("$(", i) and self._tick_flags_export(inner, cwd):
                    token = "__AIDP_DYNAMIC_TICK_" + uuid.uuid4().hex + "__"
                    self.trusted_eval.add(token)
                    out.append(token)
                else:
                    out.append("__AIDP_DYNAMIC__")
                i = end + 1
                continue
            if quote is None and char in ";\n":
                self._remember_assignments("".join(out[statement:]), env)
                out.append(char)
                statement = len(out)
            else:
                out.append(char)
            i += 1
        return "".join(out)

    def shell(self, command, cwd, env, depth=0):
        outer = self.heredocs
        try:
            self._shell(command, cwd, env, depth)
        finally:
            self.heredocs = outer

    def _shell(self, command, cwd, env, depth=0):
        if depth > 8:
            self.unknown("shell 包装层级过深", "wrapper")
            return
        command, documents = strip_heredocs(command)
        try:
            words = _tokens(self.substitutions(command, cwd, env, depth))
        except ValueError:
            self.unknown("shell 引号或语法无法解析", "parse", command.strip()[:80])
            return
        self.heredocs = documents  # 嵌套替换会重置队列，故在其后装入本层正文
        env = dict(env)
        env["PWD"] = str(cwd)
        metadata_dir = runtime_dir(cwd)
        if any(word in {"cd", "pushd", "popd", "-C", "--chdir"}
               or word.startswith("--chdir=") for word in words):
            self.cwd_mutation = True
        segment, conditional = [], False
        for word in words + [";"]:
            if word in {"if", "elif", "for", "while", "until", "case"}:
                conditional = True
            assignment = ASSIGN.match(word)
            if conditional and assignment:
                self.conditional_assignments.add(assignment.group(1))
            if word in SEPARATORS:
                cwd = self.segment(segment, cwd, env, depth)
                segment = []
            else:
                segment.append(word)
        compound = any(word in {"(", ")", "&", "for", "while", "if"} for word in words)
        # || exit/true 不改变先前已确定的写目标。其他 OR 分支也逐段解析；
        # 只有 cwd 或变量参与目标时仍不能用线性模拟证明分支写集。
        uncertain_or = False
        for index, word in enumerate(words):
            if word != "||":
                continue
            tail = []
            for part in words[index + 1:]:
                if part in SEPARATORS:
                    break
                tail.append(part)
            terminal = (tail in (["true"], [":"], ["exit"])
                        or (len(tail) == 2 and tail[0] == "exit"
                            and (tail[1] == "$?" or tail[1].isdigit())))
            uncertain_or = uncertain_or or not terminal
        branch_environment = uncertain_or and ("cd" in words or any(w["variable_path"] for w in self.writes))
        # 官方条件围栏只写固定运行元数据时，分支只影响是否写入，不影响目标。
        # 不豁免变量目标或任何 cwd 变化；目标仍逐条交 entry_gate（含 symlink）核验。
        fixed_metadata = (self.metadata_operations_only and not self.cwd_mutation
                          and not (self.command_variables & self.conditional_assignments)) and all(
            not write["variable_path"] and (write["target"] == os.devnull
                or write["target"] == metadata_dir or write["target"].startswith(metadata_dir + os.sep))
            for write in self.writes)
        if (compound or branch_environment) and not fixed_metadata and any(target != os.devnull for target in self.targets):
            self.unknown("条件分支、循环或子 shell 的写入环境不确定", "compound")

    def segment(self, words, cwd, env, depth):
        if not words:
            return cwd
        local = dict(env)
        # 只用于收窄 metadata 例外，不解释或执行控制流。then $CMD 也须记录。
        command_words = list(words)
        while command_words and command_words[0] in {"if", "then", "elif", "else", "do", "while", "until", "!"}:
            command_words.pop(0)
        if command_words:
            variable = VARIABLE.fullmatch(command_words[0])
            if variable:
                self.command_variables.add(variable.group(1) or variable.group(2))
        while words and ASSIGN.match(words[0]):
            key, value = ASSIGN.match(words.pop(0)).groups()
            expanded = self.expand(value, local)
            if expanded is None:
                local[key] = "__AIDP_DYNAMIC__"
            else:
                local[key] = expanded
        if not words:
            env.update(local)
            return cwd
        argv, i, here_string, heredoc = [], 0, False, None
        while i < len(words):
            word = words[i]
            if word in REDIRECTS:
                if i + 1 >= len(words):
                    self.unknown("重定向缺少目标", "redirect")
                    break
                target = words[i + 1]
                if argv and argv[-1].isdigit():
                    argv.pop()  # 2>file
                if word in {">", ">>", ">|", "&>", "&>>", "<>"}:
                    self.write(target, cwd, local, metadata=True)
                elif word == ">&" and not (target.isdigit() or target == "-"):
                    self.write(target, cwd, local, metadata=True)
                elif word == "<<<":
                    here_string = True
                elif word == "<<":
                    heredoc = self.heredocs.pop(0) if self.heredocs else None
                    if heredoc is None:
                        self.unknown("here-document 正文无法定位", "heredoc")
                i += 2
            else:
                argv.append(word)
                i += 1
        if not argv:
            return cwd
        if VARIABLE.fullmatch(argv[0]):
            variable = VARIABLE.fullmatch(argv[0])
            self.command_variables.add(variable.group(1) or variable.group(2))
            expanded = self.expand(argv[0], local)
            if expanded is not None:
                # 未引号命令变量执行的是词拆分，不把变量里的 ; 当作 shell 语法。
                argv = expanded.split() + argv[1:]
        while argv and Path(argv[0]).name in {"env", "command", "exec", "nohup", "sudo"}:
            wrapper = Path(argv.pop(0)).name
            while argv and (argv[0].startswith("-") or ASSIGN.match(argv[0])):
                item = argv.pop(0)
                if ASSIGN.match(item):
                    key, value = ASSIGN.match(item).groups()
                    expanded = self.expand(value, local)
                    if expanded is not None:
                        local[key] = expanded
                    else:
                        local[key] = "__AIDP_DYNAMIC__"
                elif item in {"-u", "--unset", "-C", "--chdir"} and argv:
                    value = argv.pop(0)
                    if item in {"-C", "--chdir"}:
                        self.cwd_mutation = True
                        new = self.path(value, cwd, local)
                        if new:
                            cwd = new
                        else:
                            self.unknown("env 工作目录无法解析")
                    else:
                        local.pop(value, None)
                elif wrapper == "env" and item in {"-i", "--ignore-environment"}:
                    local.clear()
                elif item not in {"--", "-p", "-n"}:
                    self.unknown(wrapper + " 包装参数无法确定")
        if not argv:
            return cwd
        name = Path(argv[0]).name
        args = argv[1:]
        if name in {"cd", "pushd", "popd"}:
            self.cwd_mutation = True
        if heredoc is not None:
            self.heredoc_consumer(name, args, heredoc, cwd, local, depth)
        if here_string:
            reads_stdin = name in {"cat", "rg", "grep", "sed", "head", "tail", "wc", "sort", "uniq", "cut", "tr", "read"}
            python_code = bool(re.fullmatch(r"python(?:[23](?:\.\d+)?)?", name)) and "-c" in args
            shell_code = name in SHELLS and any(a.startswith("-") and not a.startswith("--") and "c" in a for a in args)
            if not (reads_stdin or python_code or shell_code):
                self.unknown("here-string 消费方不能证明只把 stdin 当数据", "heredoc", name)
        if name == "export":
            for item in args:
                match = ASSIGN.match(item)
                if match:
                    key, value = match.groups()
                    expanded = self.expand(value, local)
                    if expanded is not None:
                        env[key] = expanded
                    else:
                        env[key] = "__AIDP_DYNAMIC__"
            return cwd
        if name == "cd":
            if len(args) != 1 or args[0].startswith("-"):
                self.unknown("cd 目标无法解析", "cwd")
                return cwd
            new = self.path(args[0], cwd, local)
            if new is None:
                self.unknown("cd 目标含动态展开", "cwd")
                return cwd
            env["PWD"] = new
            return new
        if name in SHELLS:
            flag = next((i for i, a in enumerate(args) if a.startswith("-") and not a.startswith("--") and "c" in a), None)
            if flag is not None and flag + 1 < len(args):
                self.shell(args[flag + 1], cwd, local, depth + 1)
            elif (not args or any(a in {"-s", "-"} for a in args)) and heredoc is None:
                self.unknown("shell 从标准输入读取动态程序", "dynamic-exec", name)
            # 外部脚本正文不在本静态解析器覆盖范围内。
        elif re.fullmatch(r"python(?:[23](?:\.\d+)?)?", name) and "-c" in args:
            index = args.index("-c")
            if index + 1 < len(args):
                self.python(args[index + 1], cwd, local, depth + 1)
            else:
                self.unknown("python -c 缺少程序", "python")
        elif name == "docker" or name == "docker-compose" or name == "podman":
            self.docker(name, args, cwd, local)
        elif name == "eval":
            if len(args) != 1 or args[0] not in self.trusted_eval:
                self.unknown("动态执行命令不能证明无业务写入；仅兼容本安装的 tick_flags --shell 固定引导", "dynamic-exec", " ".join(argv)[:80])
        elif name in {"source", "."} or "$" in name or "`" in name:
            self.unknown("动态执行命令不能证明无业务写入", "dynamic-exec", name)
        elif name == "sed":
            inplace = any(a == "--in-place" or a.startswith("--in-place=") or a.startswith("-i")
                          or (a.startswith("-") and not a.startswith("--") and "i" in a[1:]) for a in args)
            if inplace:
                operands, expression = [], False
                i = 0
                while i < len(args):
                    a = args[i]
                    if a in {"-e", "--expression", "-f", "--file"}:
                        expression = True
                        i += 2
                        continue
                    if a.startswith(("--expression=", "--file=")) or (a.startswith(("-e", "-f")) and len(a) > 2):
                        expression = True
                    elif a and not a.startswith("-"):
                        operands.append(a)  # 空串是 BSD 风格 -i '' 的后缀位，不是文件
                    i += 1
                if not expression and operands:
                    operands.pop(0)  # 第一个非选项参数是 s/…/…/ 脚本，不参与写目标判定
                if not operands:
                    self.unknown("sed -i 缺少文件参数，无法确定写目标", "sed", " ".join(args)[:80])
                suffix = next((a.split("=", 1)[1] for a in args if a.startswith("--in-place=")), "")
                suffix = next((a[2:] for a in args if a.startswith("-i") and len(a) > 2), suffix)
                for item in operands:
                    self.write(item, cwd, local)
                    if suffix:
                        if "*" in suffix:
                            self.unknown("sed 备份后缀含动态目标", "sed")
                        else:
                            self.write(item + suffix, cwd, local)
            elif any(re.search(r"(?:^|[; ])w\s+", a) for a in args):
                self.unknown("sed w 指令写目标需拆成显式重定向", "sed", " ".join(args)[:80])
        elif name in WRITERS:
            operands, dest, i = [], None, 0
            values = {"-t", "--target-directory", "-m", "--mode", "-o", "--owner", "-g", "--group",
                      "-S", "--suffix", "-s", "--size", "--reference"}
            options = True
            while i < len(args):
                a = args[i]
                if options and a == "--":
                    options = False
                elif options and a in values and i + 1 < len(args):
                    if a in {"-t", "--target-directory"}:
                        dest = args[i + 1]
                    i += 1
                elif options and a.startswith("--target-directory="):
                    dest = a.split("=", 1)[1]
                elif options and a.startswith("-t") and len(a) > 2 and name in {"cp", "mv", "install"}:
                    dest = a[2:]
                elif not options or not a.startswith("-"):
                    operands.append(a)
                i += 1
            if name in {"cp", "mv", "install", "ln"}:
                sources = operands if dest else operands[:-1]
                destination = dest or (operands[-1] if len(operands) >= 2 else None)
                if destination:
                    dpath = self.path(destination, cwd, local)
                    if dpath and (dest or Path(dpath).is_dir() or destination.endswith("/")) and not any(a in {"-T", "--no-target-directory"} for a in args):
                        for source in sources:
                            self.write(str(Path(dpath) / Path(source).name), cwd, local)
                    else:
                        self.write(destination, cwd, local)
                elif name == "install" and "-d" in args:
                    for operand in operands:
                        self.write(operand, cwd, local)
                else:
                    self.unknown(name + " 写目标无法解析")
                if name == "mv":
                    for source in sources:
                        self.write(source, cwd, local)
            else:
                for operand in operands:
                    if operand != "-":
                        self.write(operand, cwd, local, metadata=(name == "mkdir"))
        elif name == "git":
            self.git(args, cwd, local, depth)
        elif name in {"find", "xargs"}:
            if any(a in WRITERS or a in {"-exec", "-execdir", "-delete"} for a in args):
                self.unknown("循环或复合命令写目标需展开后校验", "compound", " ".join(argv)[:80])
        elif name not in {"echo", "printf", "cat", "rg", "grep"} and any(Path(a).name in WRITERS for a in args):
            self.unknown("未识别的包装器包含写入命令", "wrapper", " ".join(argv)[:80])
        return cwd

    def git(self, args, cwd, env, depth):
        """git mv / rm 按 mv / rm 同口径解析路径；commit / tag / notes 不产生工作区写目标。"""
        base, i = cwd, 0
        while i < len(args):
            a = args[i]
            if a == "-C":
                moved = self.path(args[i + 1], base, env) if i + 1 < len(args) else None
                if moved is None:
                    self.unknown("git -C 目录无法解析", "cwd", " ".join(args[i:i + 2]))
                    return
                base, i = moved, i + 2
            elif a in {"--git-dir", "--work-tree"} or a.startswith(("--git-dir=", "--work-tree=")):
                self.unknown("git --git-dir/--work-tree 改变仓库定位，无法静态判定写目标", "cwd", a)
                return
            elif a in {"-c", "--namespace", "--exec-path"}:
                i += 2
            elif a.startswith("-"):
                i += 1
            else:
                break
        else:
            return
        sub, rest = args[i], args[i + 1:]
        if sub in GIT_PATH_SUBS:
            self.segment([sub] + rest, base, env, depth)
        elif sub in GIT_MESSAGE_SUBS:
            return
        elif any(Path(a).name in WRITERS for a in args):
            self.unknown("未识别的包装器包含写入命令", "wrapper", " ".join(["git"] + args)[:80])

    def heredoc_consumer(self, name, args, doc, cwd, env, depth):
        """here-document 正文是 stdin：解释器读 stdin 时按程序分析，数据读者放行。"""
        body = doc["body"]
        if not doc["quoted"] and ("$(" in body or "`" in body):
            self.substitutions(body, cwd, dict(env), depth + 1)  # 未加引号的正文会真实执行替换
        python = bool(re.fullmatch(r"python(?:[23](?:\.\d+)?)?", name))
        script_args = [a for a in args if not a.startswith("-") or a == "-"]
        if python and "-c" not in args and "-m" not in args and (not script_args or script_args == ["-"]):
            self.python(body, cwd, env, depth + 1)  # python3 - <<'EOF'：正文即程序
        elif name in SHELLS and ("-c" not in "".join(a for a in args if a.startswith("-") and not a.startswith("--"))) \
                and (not args or any(a in {"-s", "-"} for a in args)):
            self.shell(body, cwd, env, depth + 1)
        elif name == "git" and git_subcommand(args) is not None and args[git_subcommand(args)] in GIT_MESSAGE_SUBS:
            return  # git commit -F - / tag -F -：正文是提交说明，不是命令
        elif python or name in SHELLS or name in DATA_READERS or name in WRITERS:
            return  # 脚本文件/-c/-m 的 stdin 与数据读者：正文只是数据
        else:
            self.unknown("here-document 消费方不能证明只把 stdin 当数据", "heredoc", name)

    def docker(self, name, args, cwd, env):
        """容器写入分两类：落到仓库 bind mount 的按宿主路径校验，其余是外部副作用走授权提示。"""
        words = list(args)
        while words and words[0].startswith("-"):
            words.pop(0)
        sub = words.pop(0) if words else ""
        if name != "docker" and name != "podman":
            sub = next((w for w in args if w in {"run", "exec", "cp"}), "")
            words = args[args.index(sub) + 1:] if sub else []
        fragment = " ".join([name, *args])[:100]
        if sub == "cp":
            operands = [w for w in words if not w.startswith("-")]
            if len(operands) < 2:
                self.unknown("docker cp 参数不完整", "docker-write", fragment)
                return
            src, dest = operands[0], operands[-1]
            container_side = lambda value: re.match(r"^[A-Za-z0-9][A-Za-z0-9_.-]*:", value) and not value.startswith(("./", "/", "~"))
            if container_side(dest):
                self.side_effect("docker-cp-into-container", fragment)   # 写容器文件系统
            else:
                self.write(dest, cwd, env)                                # 容器→宿主：落宿主路径
                if not container_side(src):
                    self.unknown("docker cp 两端都不是容器路径，无法判定方向", "docker-write", fragment)
            return
        if sub not in {"run", "exec", "compose"}:
            return
        mounts, command, i, workdir = [], [], 0, "/"
        value_options = {"-v", "--volume", "--mount", "-w", "--workdir", "-u", "--user", "-e", "--env", "--name",
                         "--entrypoint", "--network", "--net", "-p", "--publish", "--env-file", "-l", "--label",
                         "--add-host", "--cap-add", "--cap-drop", "--memory", "-m", "--cpus", "--platform",
                         "--restart", "--pull", "--hostname", "-h", "--device", "--group-add", "--tmpfs",
                         "--user", "--log-driver", "--ulimit", "--shm-size"}
        if sub == "exec":
            value_options |= {"-w", "--workdir"}
        while i < len(words):
            item = words[i]
            if item in {"-v", "--volume"} and i + 1 < len(words):
                mounts.append(words[i + 1])
                i += 2
            elif item.startswith("--volume="):
                mounts.append(item.split("=", 1)[1])
                i += 1
            elif item == "--mount" and i + 1 < len(words):
                mounts.append(words[i + 1])
                i += 2
            elif item.startswith("--mount="):
                mounts.append(item.split("=", 1)[1])
                i += 1
            elif item in {"-w", "--workdir"} and i + 1 < len(words):
                workdir = words[i + 1]
                i += 2
            elif item in value_options:
                i += 2
            elif item.startswith("-"):
                i += 1
            else:
                # run 的第一个位置参数是镜像，exec 的是容器名；其后才是容器内命令。
                command = words[i + 1:]
                break
        if not command:
            return
        table = []
        for mount in mounts:
            if "=" in mount and "," in mount:
                fields = dict(part.split("=", 1) for part in mount.split(",") if "=" in part)
                if fields.get("type", "bind") == "bind":
                    table.append((fields.get("source") or fields.get("src"), fields.get("target") or fields.get("destination") or fields.get("dst")))
            else:
                parts = mount.split(":")
                if len(parts) >= 2:
                    table.append((parts[0], parts[1]))
        self.container_command(command, table, cwd, env, fragment, workdir)

    def container_command(self, command, mounts, cwd, env, fragment, workdir="/"):
        """容器内命令的写目标：落在 bind mount 内 → 映射成宿主路径；否则视为容器内副作用。"""
        probe = _Analysis()
        probe.shell(shlex.join(command), workdir if workdir.startswith("/") else "/", {}, 1)
        if not probe.writes:
            if probe.reasons:
                self.side_effect("docker-exec-in-container", fragment)
            return
        host_hit = False
        for write in probe.writes:
            target = write["target"]
            for source, destination in mounts:
                if not source or not destination:
                    continue
                destination = destination.rstrip("/") or "/"
                if target != destination and not target.startswith(destination + "/"):
                    continue
                host = self.expand(source, env)
                if host is None:
                    self.unknown("bind mount 源路径含未解析变量", "docker-write", source)
                    host_hit = True
                    break
                host = host if os.path.isabs(host) else str(Path(cwd) / host)
                relative = target[len(destination):].lstrip("/")
                self.write(str(Path(host) / relative) if relative else host, cwd, env)
                host_hit = True
                break
        if not host_hit:
            self.side_effect("docker-exec-in-container", fragment)
        elif probe.reasons:
            self.unknown("容器内命令写入含无法解析的目标", "docker-write", fragment)

    def python(self, program, cwd, env, depth):
        try:
            tree = ast.parse(program)
        except (ValueError, SyntaxError):
            self.unknown("python -c 无法静态解析", "python")
            return
        values = {}

        def literal(node):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                return node.value
            if isinstance(node, ast.Name):
                return values.get(node.id)
            if isinstance(node, ast.Call) and node.args and label(node.func) in {"Path", "pathlib.Path"}:
                return literal(node.args[0])
            if isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Div, ast.Add)):
                left, right = literal(node.left), literal(node.right)
                if left is not None and right is not None:
                    return str(Path(left) / right) if isinstance(node.op, ast.Div) else left + right
            return None

        def label(node):
            if isinstance(node, ast.Name):
                return node.id
            if isinstance(node, ast.Attribute):
                return label(node.value) + "." + node.attr
            return ""

        def write(node):
            value = literal(node)
            if value is None:
                self.unknown("python 写目标不是可解析的常量路径", "python")
            else:
                self.write(value, cwd, env)

        file_ops = {"open", "write_text", "write_bytes", "unlink", "touch", "mkdir", "rmdir", "chmod", "rename",
                    "replace", "remove", "makedirs", "rmtree", "copy", "copy2", "copyfile", "move", "system",
                    "run", "call", "check_call", "Popen", "chdir"}

        def touches_files(node):
            for child in ast.walk(node):
                if isinstance(child, ast.Call):
                    callee = child.func.attr if isinstance(child.func, ast.Attribute) else label(child.func)
                    if callee in file_ops and not (callee == "replace" and len(child.args) >= 2):
                        return True
            return False

        handles = set()
        # 按语句顺序处理，后续赋值不能改写先前 open 的目标。
        for node in (node for statement in tree.body for node in ast.walk(statement)):
            if isinstance(node, (ast.For, ast.While, ast.If, ast.Try, ast.FunctionDef, ast.Lambda)) and touches_files(node):
                self.unknown("python 控制流中的文件操作不能静态证明安全", "python", "控制流内含文件写入")
            if isinstance(node, ast.With):
                for item in node.items:
                    if isinstance(item.optional_vars, ast.Name) and isinstance(item.context_expr, ast.Call) \
                            and label(item.context_expr.func) in {"open", "io.open"}:
                        handles.add(item.optional_vars.id)
            if isinstance(node, ast.Assign) and isinstance(node.value, ast.Call) \
                    and label(node.value.func) in {"open", "io.open"}:
                handles.update(t.id for t in node.targets if isinstance(t, ast.Name))
            if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
                values[node.targets[0].id] = literal(node.value)
            if not isinstance(node, ast.Call):
                continue
            name = label(node.func)
            method = node.func.attr if isinstance(node.func, ast.Attribute) else ""
            if name in {"open", "io.open"} or method == "open":
                path = node.args[0] if name in {"open", "io.open"} and node.args else getattr(node.func, "value", None)
                modes = node.args[1:] if name in {"open", "io.open"} else node.args
                mode = literal(modes[0]) if modes else "r"
                for keyword in node.keywords:
                    if keyword.arg == "mode":
                        mode = literal(keyword.value)
                if mode is None or any(x in mode for x in "wax+"):
                    write(path)
            elif method in {"write_text", "write_bytes", "unlink", "touch", "mkdir", "rmdir", "chmod"}:
                write(node.func.value)
            elif name in {"os.remove", "os.unlink", "os.rmdir", "os.mkdir", "os.makedirs", "shutil.rmtree"}:
                if node.args:
                    write(node.args[0])
                else:
                    self.unknown("python 文件调用缺参数", "python")
            elif (method == "replace" and len(node.args) >= 2) and not name.startswith(("os.", "shutil.")):
                pass  # str.replace(old, new)；Path.replace 只有一个参数
            elif method in {"rename", "replace"} or name in {"shutil.copy", "shutil.copy2", "shutil.copyfile", "shutil.move"}:
                if name.startswith(("os.", "shutil.")):
                    if len(node.args) >= 2:
                        write(node.args[1])
                        if name in {"os.rename", "os.replace", "shutil.move"}:
                            write(node.args[0])
                    else:
                        self.unknown("python 移动/复制参数不完整", "python")
                elif node.args:
                    write(node.func.value)
                    write(node.args[0])
            elif name == "os.chdir":
                self.unknown("python chdir 需拆成 shell cd 后的独立命令", "python")
            elif name in {"os.system", "subprocess.run", "subprocess.call", "subprocess.check_call", "subprocess.Popen"}:
                try:
                    command = ast.literal_eval(node.args[0])
                    self.shell(command_text(command), cwd, env, depth + 1)
                except (ValueError, TypeError, IndexError):
                    self.unknown("python 子进程命令无法解析", "python")
            elif name in {"print", "len", "str", "repr", "int", "bool", "Path", "pathlib.Path", "json.dumps", "json.loads", "json.load"}:
                pass
            elif method in {"get", "read", "read_text", "read_bytes", "exists", "is_file", "is_dir", "stat", "glob", "rglob"}:
                pass
            elif method == "write" and isinstance(node.func.value, ast.Call) and label(node.func.value.func) in {"open", "io.open"}:
                pass  # 内层 open 独立检查
            elif (method in FILE_HANDLE_METHODS and isinstance(node.func.value, ast.Name)
                  and node.func.value.id in handles):
                pass  # open() 已按模式检查；句柄方法不改变目标
            elif name in SAFE_CALL_NAMES or name.startswith(SAFE_CALL_PREFIXES) or (
                    method in SAFE_CALL_METHODS and not touches_files(node)):
                pass
            else:
                self.unknown("python 调用的写入效果无法确定", "python", name or method)


def _expand_globs(word, cwd):
    """含通配符的字面量词 → 磁盘上现有匹配（相对输入保持相对形式）；无匹配 / 含动态展开返回 []。"""
    if any(c in word for c in "$`{") or not any(c in word for c in GLOB_CHARS):
        return []
    absolute = word if os.path.isabs(word) else os.path.join(cwd, word)
    hits = sorted(glob.glob(absolute))
    return [h if os.path.isabs(word) else os.path.relpath(h, cwd) for h in hits][:20]


def suggest_equivalents(command, cwd):
    """被拒命令的等价合规写法（字面量路径、逐条命令）；无法确定时返回 []。只建议，不执行。"""
    try:
        text, docs = strip_heredocs(command_text(command))
    except ValueError:
        return []
    text = text.strip()
    loop = re.fullmatch(r"for\s+(\w+)\s+in\s+(.+?)\s*;\s*do\s+(.+?)\s*;\s*done", text, re.S)
    if loop:
        var, items_text, body = loop.groups()
        try:
            items = shlex.split(items_text)
        except ValueError:
            return []
        out = []
        for item in items:
            if any(c in item for c in "$`("):
                return []
            for value in (_expand_globs(item, cwd) or ([] if any(c in item for c in GLOB_CHARS) else [item])):
                line = re.sub(r'"?\$(?:\{%s\}|%s\b)"?' % (var, var), lambda _m: shlex.quote(value), body)
                if re.search(r"\$|`", line):
                    return []
                out.append(line)
        return out[:20]
    xargs = re.fullmatch(r"xargs\s+([^<|;&]+?)\s*<<\s*__AIDP_HEREDOC__", text)
    if xargs and docs and not re.search(r"\s-[IJLnPsd]", " " + xargs.group(1)):
        names = docs[0]["body"].split()
        if names and not any(c in "".join(names) for c in "$`*?[(){}"):
            return [xargs.group(1) + " " + shlex.join(names)]
        return []
    if re.search(r"[;&|<>()`$]", text):
        return []
    try:
        words = shlex.split(text)
    except ValueError:
        return []
    changed, rebuilt = False, []
    for word in words:
        hits = _expand_globs(word, cwd)
        if hits:
            changed = True
            rebuilt.extend(hits)
        else:
            rebuilt.append(word)
    return [shlex.join(rebuilt)] if changed else []


def analyze(command, cwd, env=None):
    result = _Analysis()
    resolved = str(Path(cwd).resolve())
    result.shell(command_text(command), resolved, os.environ if env is None else env)
    uncertain = bool(result.reasons)
    return {"targets": result.targets, "writes": result.writes,
            "uncertain": uncertain, "reasons": result.reasons,
            "details": result.details, "external": result.external,
            "suggestions": suggest_equivalents(command, resolved) if uncertain else []}
