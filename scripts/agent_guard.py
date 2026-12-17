#!/usr/bin/env python3
"""coder-assistant 护栏引擎：由宿主钩子调用，按项目策略拦截写入落点、本机重任务和危险 Git 命令，
并在收尾时对本会话的改动运行检查。字段说明见 references/shared/guardrails.md。

用法：
  python3 agent_guard.py session-start       钩子：输出会话环境，记录收尾检查基线
  python3 agent_guard.py pre-tool            钩子：检查写入目标与 Bash 命令，违规时拒绝
  python3 agent_guard.py stop                钩子：工作区有新变化时运行收尾检查，失败时阻断
  python3 agent_guard.py heavy -- <命令...>   非钩子：用本机全局锁串行运行重任务

钩子子命令从标准输入读取一个 JSON 对象（Codex 与 Claude Code 的钩子载荷），只在需要时向 stdout
输出一行 JSON，退出码始终为 0：
  - pre-tool 拒绝：{"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
    "permissionDecisionReason": "..."}}；放行时不输出。
  - stop 阻断：{"decision": "block", "reason": "..."}；放行时不输出。
  - session-start：{"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": "..."}}。

策略文件是会话 cwd 所在 Git 仓库根目录下的 `.codex/agent-policy.json`；文件不存在时所有事件都不输出、
全部放行。路径规则一律使用相对该根目录的 POSIX 路径，根目录以外的写入不受约束。

内部异常放行约定：钩子遇到任何内部异常（stdin 不是合法 JSON、策略文件损坏、Git 不可用等）一律放行——
不输出 stdout、退出码 0，错误以 `[agent-guard]` 前缀写入 stderr。单个策略字段类型不符或正则无法编译时
只忽略该项并告警，其余规则照常生效。heavy 拿不到锁目录等内部错误时告警后不加锁直接运行命令。

仅使用 Python 标准库，兼容 Python 3.9 及以上版本。
"""

import fcntl
import fnmatch
import functools
import hashlib
import json
import os
import re
import shlex
import signal
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager

POLICY_FILE = os.path.join(".codex", "agent-policy.json")
CHECK_TIMEOUT = 120
OUTPUT_HEAD_LINES = 40
OUTPUT_LINE_CHARS = 1000
MAX_STOP_BLOCKS = 3
CARD_MAX_CHARS = 8000
GIT_TIMEOUT = 60
MAX_SHELL_DEPTH = 4
HEAVY_POLL_SECONDS = 1.0
FINAL_REMINDER = "编码任务用 `$coder-assistant`，按 S/M/L 分级。"

SHELLS = {"bash", "sh", "zsh", "dash"}
# 命令段开头的 shell 保留字只是语法，不是要执行的命令
SHELL_RESERVED = {"!", "{", "if", "then", "else", "elif", "do", "while", "until", "time"}
# CJK 扩展 A、基本区、兼容表意文字及补充平面的表意文字
CJK = re.compile("[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\U00020000-\U0003ffff]")
PATCH_HEADER = re.compile(r"^\s*\*\*\* (Add File|Update File|Delete File|Move to): (.*?)\s*$")
PATCH_OPS = {"Add File": "add", "Update File": "update", "Delete File": "delete", "Move to": "move"}
HEREDOC = re.compile(r"<<(-?)[ \t]*(?:'([^'\n]+)'|\"([^\"\n]+)\"|\\?([A-Za-z_][A-Za-z0-9_.-]*))")
ASSIGNMENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\+?=")
SHELL_META = re.compile(r"[\s|&;<>()$`\\\"'*?\[\]#~{}!=]")

# git 全局选项中带独立参数的选项；其余以 - 开头的全局选项不带参数或用 = 连接参数
GIT_GLOBAL_WITH_VALUE = {"-C", "-c", "--git-dir", "--work-tree", "--namespace", "--super-prefix",
                         "--config-env", "--attr-source"}
COMMIT_SHORT_WITH_VALUE = set("mFCct")
COMMIT_SHORT_OPTIONAL_VALUE = set("uS")
COMMIT_LONG_WITH_VALUE = {"--message", "--file", "--reuse-message", "--reedit-message", "--fixup",
                          "--squash", "--author", "--date", "--template", "--cleanup", "--trailer",
                          "--pathspec-from-file"}
PUSH_SHORT_WITH_VALUE = set("o")
PUSH_LONG_WITH_VALUE = {"--repo", "--receive-pack", "--exec", "--push-option", "--recurse-submodules"}

WRITE_FOOTER = ("按上述提示调整后重新提交；不要改用其他工具、命令或拆分改动来绕过护栏。"
                "确属规则误判时停下向用户说明，由用户决定是否调整项目策略。")
COMMAND_FOOTER = ("按上述提示修改后重新提交；不要换写法、包装、拆分命令或改用其他工具来绕过护栏。"
                  "确属规则误判时停下向用户说明，由用户决定是否调整项目策略。")


class GuardError(Exception):
    """可预期的内部错误：钩子放行并在 stderr 说明。"""


# ---------- 输出 ----------


def warn(message):
    data = ("[agent-guard] " + message + "\n").encode("utf-8", "replace")
    try:
        stream = getattr(sys.stderr, "buffer", None)
        if stream is None:
            sys.stderr.write(data.decode("utf-8"))
        else:
            stream.write(data)
        sys.stderr.flush()
    except (OSError, ValueError):
        pass  # stderr 不可写时静默，保证钩子仍按约定放行


def emit(obj):
    """向 stdout 写一行 JSON；路径中的非法字节替换掉，保证宿主能解析。"""
    data = json.dumps(obj, ensure_ascii=False).encode("utf-8", "replace") + b"\n"
    stream = getattr(sys.stdout, "buffer", None)
    if stream is None:
        sys.stdout.write(data.decode("utf-8"))
    else:
        stream.write(data)
    sys.stdout.flush()


def clip(text, limit=OUTPUT_LINE_CHARS):
    return text if len(text) <= limit else text[: limit - 1] + "…"


def quote_list(items):
    return "、".join(f"`{item}`" for item in items)


# ---------- Git 与路径 ----------


def run_git(args, cwd):
    try:
        proc = subprocess.run(["git", *args], cwd=cwd, stdin=subprocess.DEVNULL,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=GIT_TIMEOUT)
    except subprocess.TimeoutExpired as exc:
        raise GuardError(f"git {' '.join(args)} 超过 {GIT_TIMEOUT} 秒未完成") from exc
    except OSError as exc:
        raise GuardError(f"无法运行 git（{exc}）") from exc
    return proc.returncode, proc.stdout, proc.stderr


def git_text(args, cwd):
    code, out, _ = run_git(args, cwd)
    text = out.decode("utf-8", "surrogateescape").strip()
    return text if code == 0 and text else None


def payload_cwd(payload):
    cwd = payload.get("cwd")
    if not isinstance(cwd, str) or not cwd.strip():
        cwd = os.getcwd()
    return os.path.abspath(cwd)


def find_git_root(cwd):
    """返回 cwd 所在 Git 仓库根目录（已解析符号链接）；不在仓库中返回 None。"""
    if not os.path.isdir(cwd):
        raise GuardError(f"会话目录不存在：{cwd}")
    top = git_text(["rev-parse", "--show-toplevel"], cwd)
    return os.path.realpath(top) if top else None


def resolve_target(raw, cwd, root):
    """把写入路径规范化为 (绝对路径, 相对 git 根的 POSIX 路径)；不在根目录下返回 None。"""
    path = os.path.normpath(raw if os.path.isabs(raw) else os.path.join(cwd, raw))
    head, tail = os.path.split(path)
    if not tail or tail in (".", ".."):
        return None
    full = os.path.join(os.path.realpath(head), tail)
    prefix = root.rstrip("/") + "/"
    if not full.startswith(prefix):
        return None
    return full, full[len(prefix):]


def clean_rel(value):
    value = value.strip()
    while value.startswith("./"):
        value = value[2:]
    return value


def dir_prefix(value):
    value = clean_rel(value)
    if value in ("", "."):
        return ""
    return value if value.endswith("/") else value + "/"


@functools.lru_cache(maxsize=256)
def glob_regex(pattern):
    """`**/` 匹配零或多级目录，`**` 匹配任意字符，`*`、`?` 不跨 `/`。"""
    parts, i = [], 0
    while i < len(pattern):
        if pattern.startswith("**/", i):
            parts.append("(?:.*/)?")
            i += 3
        elif pattern.startswith("**", i):
            parts.append(".*")
            i += 2
        elif pattern[i] == "*":
            parts.append("[^/]*")
            i += 1
        elif pattern[i] == "?":
            parts.append("[^/]")
            i += 1
        else:
            parts.append(re.escape(pattern[i]))
            i += 1
    return re.compile("".join(parts), re.S)


def glob_match(pattern, rel):
    return glob_regex(pattern).fullmatch(rel) is not None


# ---------- 策略 ----------


def _string(item):
    return item if isinstance(item, str) else None


def _directory_name(item):
    if isinstance(item, str) and item not in ("", ".", "..") and "/" not in item and "\0" not in item:
        return item
    return None


def _rel_string(item):
    return clean_rel(item) if isinstance(item, str) else None


def _argv(item):
    if isinstance(item, list) and item and all(isinstance(arg, str) for arg in item):
        return list(item)
    return None


def _area_gate(item):
    if isinstance(item, dict) and isinstance(item.get("prefix"), str) and isinstance(item.get("card"), str):
        return {"prefix": clean_rel(item["prefix"]), "card": clean_rel(item["card"])}
    return None


def _index_rule(item):
    if isinstance(item, dict) and isinstance(item.get("under"), str) and isinstance(item.get("index"), str):
        return {"under": dir_prefix(item["under"]), "index": clean_rel(item["index"])}
    return None


def _cjk_rule(item):
    if not isinstance(item, dict) or not isinstance(item.get("under"), str):
        return None
    excepts = item.get("except", [])
    if not isinstance(excepts, list) or not all(isinstance(value, str) for value in excepts):
        return None
    return {"under": dir_prefix(item["under"]), "except": list(excepts)}


def _list_field(shape, convert):
    """数组字段：整体类型不符时忽略该键，单项不合格时只跳过该项。"""

    def validate(key, value, problems):
        if not isinstance(value, list):
            problems.append(f"`{key}` 应为{shape}数组，已忽略")
            return None
        result = []
        for number, item in enumerate(value, 1):
            converted = convert(item)
            if converted is None:
                problems.append(f"`{key}` 第 {number} 项应为{shape}，已跳过")
            else:
                result.append(converted)
        return result

    return validate


def _text_field(key, value, problems):
    if isinstance(value, str):
        return value
    problems.append(f"`{key}` 应为字符串，已忽略")
    return None


def _version_field(key, value, problems):
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    problems.append(f"`{key}` 应为整数，已忽略")
    return None


def _patterns_field(key, value, problems):
    if not isinstance(value, list):
        problems.append(f"`{key}` 应为正则字符串数组，已忽略")
        return None
    result = []
    for number, item in enumerate(value, 1):
        if not isinstance(item, str):
            problems.append(f"`{key}` 第 {number} 项应为正则字符串，已跳过")
            continue
        try:
            result.append((item, re.compile(item)))
        except re.error as exc:
            problems.append(f"`{key}` 第 {number} 项正则无法编译（{exc}），已跳过")
    return result


FIELD_VALIDATORS = {
    "version": _version_field,
    "session_notes": _list_field("字符串", _string),
    "requirements_repo": _text_field,
    "allowed_top_level_dirs": _list_field("目录名", _directory_name),
    "forbidden_dir_names": _list_field("字符串", _string),
    "new_doc_allow": _list_field("glob 字符串", _rel_string),
    "doc_placement_hint": _text_field,
    "area_gates": _list_field("含字符串 prefix、card 的对象", _area_gate),
    "new_dir_requires_index": _list_field("含字符串 under、index 的对象", _index_rule),
    "require_cjk_name": _list_field("含字符串 under 和可选字符串数组 except 的对象", _cjk_rule),
    "heavy_patterns": _patterns_field,
    "heavy_wrapper": _text_field,
    "closeout_checks": _list_field("只读收尾检查 argv", _argv),
    "stop_checks": _list_field("非空字符串数组（argv）", _argv),
}


def validate_policy(data):
    """返回 (生效策略, 问题列表)；未知键和类型不符的键或单项被忽略。"""
    policy, problems = {}, []
    for key, value in data.items():
        if key.startswith(("_", "$")):
            continue
        validator = FIELD_VALIDATORS.get(key)
        if validator is None:
            problems.append(f"未知字段 `{key}`，已忽略")
            continue
        result = validator(key, value, problems)
        if result is not None:
            policy[key] = result
    return policy, problems


def load_policy(root):
    """读取策略；文件不存在返回 (None, [])，无法解析时抛出 GuardError。"""
    path = os.path.join(root, POLICY_FILE)
    if not os.path.lexists(path):
        return None, []
    try:
        with open(path, "rb") as handle:
            data = json.loads(handle.read())
    except (OSError, ValueError) as exc:
        raise GuardError(f"策略文件 {path} 无法读取或不是合法 JSON（{exc}）") from exc
    if not isinstance(data, dict):
        raise GuardError(f"策略文件 {path} 的顶层不是 JSON 对象")
    policy, problems = validate_policy(data)
    for problem in problems:
        warn("策略问题：" + problem)
    return policy, problems


# ---------- 会话状态 ----------


def safe_session_id(value):
    text = value if isinstance(value, str) else ("" if value is None else str(value))
    text = re.sub(r"[^A-Za-z0-9._-]", "", text)[:128]
    return text if text.strip(".") else "no-session"


class SessionState:
    """`$TMPDIR/agent-guard/<session_id>/state.json`，按 git 根分别保存，fcntl 加锁读写。"""

    def __init__(self, session_id):
        base = os.environ.get("TMPDIR") or "/tmp"
        self.directory = os.path.join(base, "agent-guard", safe_session_id(session_id))

    @contextmanager
    def locked(self):
        os.makedirs(self.directory, mode=0o700, exist_ok=True)
        fd = os.open(os.path.join(self.directory, "state.lock"), os.O_RDWR | os.O_CREAT, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            path = os.path.join(self.directory, "state.json")
            try:
                with open(path, "r", encoding="utf-8") as handle:
                    data = json.load(handle)
            except (OSError, ValueError):
                data = {}
            if not isinstance(data, dict):
                data = {}
            yield data
            temp = path + ".tmp"
            with open(temp, "w", encoding="utf-8") as handle:
                json.dump(data, handle, ensure_ascii=False)
            os.replace(temp, path)
        finally:
            os.close(fd)


def root_state(data, root):
    roots = data.get("roots")
    if not isinstance(roots, dict):
        roots = data["roots"] = {}
    entry = roots.get(root)
    if not isinstance(entry, dict):
        entry = roots[root] = {}
    return entry


# ---------- 写入检查 ----------


def parse_patch(text):
    """解析 apply_patch 文本，返回 [(操作, 原始路径, [新增行...])]；操作为 add/update/delete/move。"""
    entries, current = [], None
    for line in text.splitlines():
        match = PATCH_HEADER.match(line)
        if match:
            path = match.group(2).strip()
            current = [PATCH_OPS[match.group(1)], path, []] if path else None
            if current is not None:
                entries.append(current)
            continue
        if line.strip() in ("*** Begin Patch", "*** End Patch"):
            current = None
            continue
        if current is not None and line.startswith("+"):
            current[2].append(line[1:])
    return [tuple(entry) for entry in entries]


def patch_text(tool_input):
    if isinstance(tool_input, str):
        return tool_input
    if isinstance(tool_input, dict):
        for key in ("command", "input", "patch"):
            value = tool_input.get(key)
            if isinstance(value, list):
                value = "\n".join(str(part) for part in value)
            if isinstance(value, str) and value:
                return value
    return ""


def shell_command(tool_input):
    value = tool_input.get("command") if isinstance(tool_input, dict) else tool_input
    if isinstance(value, list):
        return " ".join(shlex.quote(str(part)) for part in value)
    return value if isinstance(value, str) else ""


def collect_write_entries(tool, tool_input, command):
    if tool == "apply_patch":
        return parse_patch(patch_text(tool_input))
    if tool == "Bash":
        return parse_patch(command) if "*** Begin Patch" in command else []
    key = {"Edit": "file_path", "Write": "file_path", "MultiEdit": "file_path",
           "NotebookEdit": "notebook_path"}.get(tool)
    if key and isinstance(tool_input, dict):
        path = tool_input.get(key)
        if isinstance(path, str) and path.strip():
            return [("write", path.strip(), [])]
    return []


def read_text(path):
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as handle:
            return handle.read()
    except OSError:
        return ""


def new_file_problems(policy, root, rel, added):
    problems = []
    parts = rel.split("/")
    dirs, name = parts[:-1], parts[-1]

    top_level_dirs = policy.get("allowed_top_level_dirs")
    if top_level_dirs is not None and dirs and dirs[0] not in top_level_dirs:
        allowed = quote_list(top_level_dirs) or "无"
        problems.append(
            f"新文件 `{rel}` 位于未登记的顶层目录 `{dirs[0]}`（allowed_top_level_dirs：{allowed}）。"
            "请移到负责该内容的目录。确需扩展顶层目录时，同步目录索引和项目策略。")

    forbidden = policy.get("forbidden_dir_names")
    if forbidden:
        hit = next((part for part in dirs if part in forbidden), None)
        if hit is not None:
            problems.append(
                f"新文件 `{rel}` 位于名为 `{hit}` 的目录中；项目禁止把文件放进 {quote_list(forbidden)} "
                "这类泛化目录（forbidden_dir_names）。按职责放到所属模块的具体目录。")

    allow = policy.get("new_doc_allow")
    if allow is not None and name.lower().endswith(".md") and not any(glob_match(g, rel) for g in allow):
        hint = policy.get("doc_placement_hint") or "优先补充已有文档，或放到允许的位置。"
        allowed = quote_list(allow) if allow else "无"
        problems.append(f"新文档 `{rel}` 不在允许新建文档的位置（new_doc_allow：{allowed}）。{hint}")

    for rule in policy.get("new_dir_requires_index", []):
        under, index = rule["under"], rule["index"]
        if not rel.startswith(under):
            continue
        rest = rel[len(under):].split("/")
        if len(rest) < 2 or os.path.exists(os.path.join(root, under + rest[0])):
            continue
        text = read_text(os.path.join(root, index)) + "\n" + "\n".join(added.get(index, []))
        if rest[0] not in text:
            problems.append(
                f"新目录 `{under}{rest[0]}/` 没有在索引 `{index}` 中登记（new_dir_requires_index）。"
                f"先在 `{index}` 登记 `{rest[0]}`（可放在同一补丁中），或把文件放进已有目录。")

    for rule in policy.get("require_cjk_name", []):
        under, excepts = rule["under"], rule["except"]
        if not rel.startswith(under) or CJK.search(name):
            continue
        if any(fnmatch.fnmatchcase(name, pattern) for pattern in excepts):
            continue
        exempt = quote_list(excepts) if excepts else "无"
        problems.append(
            f"新文件 `{rel}` 位于 `{under}` 下，文件名须包含中文（require_cjk_name，例外：{exempt}）。"
            "改用中文文件名。")
    return problems


def read_card(root, gate):
    with open(os.path.join(root, gate["card"]), "r", encoding="utf-8", errors="replace") as handle:
        text = handle.read().strip("\n")
    if len(text) > CARD_MAX_CHARS:
        text = text[:CARD_MAX_CHARS] + f"\n……（超过 {CARD_MAX_CHARS} 字符已截断，完整内容见 `{gate['card']}`）"
    return text


def gate_notice(policy, root, rels, state):
    """本会话首次写入闸门前缀时返回提示（同时记为已提示）；规则文件缺失时只告警。"""
    gates = [gate for gate in policy.get("area_gates", []) if any(rel.startswith(gate["prefix"]) for rel in rels)]
    if not gates:
        return None
    cards = []
    with state.locked() as data:
        entry = root_state(data, root)
        shown = entry.get("gates_shown")
        if not isinstance(shown, list):
            shown = entry["gates_shown"] = []
        for gate in gates:
            if gate["prefix"] in shown:
                continue
            try:
                text = read_card(root, gate)
            except OSError as exc:
                warn(f"区域闸门 `{gate['prefix']}` 的规则文件 `{gate['card']}` 无法读取（{exc.strerror or exc}），本次不拦截。")
                continue
            shown.append(gate["prefix"])
            cards.append((gate, text))
    if not cards:
        return None
    head = "本会话首次修改 {}，先阅读下列区域规则，符合后重新提交同一改动：".format(
        "、".join(f"`{gate['prefix']}`" for gate, _ in cards))
    if len(cards) == 1:
        return head + "\n" + cards[0][1]
    return head + "".join(f"\n\n【{gate['card']}】\n{text}" for gate, text in cards)


def write_checks(policy, root, cwd, entries, state):
    """返回 (新文件问题列表, 区域闸门提示或 None)。"""
    targets, added = [], {}
    for op, raw, lines in entries:
        resolved = resolve_target(raw, cwd, root)
        if resolved is None:
            continue
        full, rel = resolved
        is_new = op == "move" or (op in ("add", "write") and not os.path.lexists(full))
        targets.append((rel, is_new))
        added.setdefault(rel, []).extend(lines)
    problems = []
    for rel, is_new in targets:
        if not is_new:
            continue
        for problem in new_file_problems(policy, root, rel, added):
            if problem not in problems:
                problems.append(problem)
    return problems, gate_notice(policy, root, [rel for rel, _ in targets], state)


# ---------- 命令检查 ----------


def read_heredoc(text, i, delimiter, strip_tabs):
    start, n = i, len(text)
    while i < n:
        newline = text.find("\n", i)
        end = n if newline < 0 else newline
        line = text[i:end]
        if (line.lstrip("\t") if strip_tabs else line) == delimiter:
            return text[start:i], (n if newline < 0 else newline + 1)
        i = end + 1
    return text[start:], n


def split_segments(command):
    """带引号感知地按 ; && || | & 换行（以及子 shell、命令替换边界）切分命令。

    返回 [(段文本, [heredoc 正文...])]；heredoc 正文是数据，不切成命令段。
    """
    segments, pending = [], []
    current = {"text": [], "heredocs": []}
    quote = None
    i, n = 0, len(command)

    def close():
        nonlocal current
        segments.append(current)
        current = {"text": [], "heredocs": []}

    def last_char():
        return current["text"][-1][-1:] if current["text"] else ""

    while i < n:
        ch = command[i]
        if quote == "'":
            current["text"].append(ch)
            quote = None if ch == "'" else quote
            i += 1
            continue
        if quote == '"':
            if ch == "\\" and i + 1 < n:
                current["text"].append(command[i:i + 2])
                i += 2
                continue
            current["text"].append(ch)
            quote = None if ch == '"' else quote
            i += 1
            continue
        if ch == "\\":
            if command.startswith("\\\n", i):
                i += 2
                continue
            current["text"].append(command[i:i + 2])
            i += 2
            continue
        if ch in ("'", '"'):
            quote = ch
            current["text"].append(ch)
            i += 1
            continue
        if ch == "#" and (not current["text"] or last_char().isspace()):
            newline = command.find("\n", i)
            i = n if newline < 0 else newline
            continue
        if ch == "\n":
            close()
            i += 1
            for delimiter, strip_tabs, owner in pending:
                body, i = read_heredoc(command, i, delimiter, strip_tabs)
                owner["heredocs"].append(body)
            pending = []
            continue
        if ch == ";":
            close()
            i += 1
            continue
        if ch == "&":
            if command.startswith("&&", i):
                close()
                i += 2
            elif command.startswith("&>", i) or last_char() in ("<", ">"):
                current["text"].append(ch)
                i += 1
            else:
                close()
                i += 1
            continue
        if ch == "|":
            if command.startswith("||", i) or command.startswith("|&", i):
                close()
                i += 2
            elif last_char() == ">":
                current["text"].append(ch)
                i += 1
            else:
                close()
                i += 1
            continue
        if ch in "()`":
            close()
            i += 1
            continue
        if command.startswith("<<<", i):  # here-string 不是 heredoc
            current["text"].append("<<<")
            i += 3
            continue
        if ch == "<":
            match = HEREDOC.match(command, i)
            if match:
                delimiter = match.group(2) or match.group(3) or match.group(4)
                pending.append((delimiter, bool(match.group(1)), current))
                current["text"].append(match.group(0))
                i = match.end()
                continue
        current["text"].append(ch)
        i += 1
    close()
    result = []
    for segment in segments:
        text = "".join(segment["text"]).strip()
        if text or segment["heredocs"]:
            result.append((text, segment["heredocs"]))
    return result


def scan_word(text, i):
    """返回从 i 开始的一个 shell 单词（引号感知）的结束位置。"""
    n, quote = len(text), None
    while i < n:
        ch = text[i]
        if quote:
            if ch == quote:
                quote = None
            elif ch == "\\" and quote == '"':
                i += 1
        elif ch in ("'", '"'):
            quote = ch
        elif ch == "\\":
            i += 1
        elif ch.isspace():
            break
        i += 1
    return min(i, n)


def strip_leading_words(text):
    """去掉命令段前导的 VAR=value 赋值和 shell 保留字。"""
    text = text.strip()
    while text:
        end = scan_word(text, 0)
        if ASSIGNMENT.match(text) or (text[:end] in SHELL_RESERVED and end < len(text)):
            text = text[end:].lstrip()
            continue
        break
    return text


def tokenize(segment):
    try:
        return shlex.split(segment)
    except ValueError:
        return segment.split()


def strip_quoted(segment):
    """把单引号、双引号包住的内容换成空引号占位；heavy_patterns 只匹配引号外的命令文本。"""
    out, i, n = [], 0, len(segment)
    while i < n:
        ch = segment[i]
        if ch == "\\":
            out.append(segment[i:i + 2])
            i += 2
            continue
        if ch in ("'", '"'):
            j = i + 1
            while j < n and segment[j] != ch:
                j += 2 if ch == '"' and segment[j] == "\\" else 1
            out.append(ch + ch)
            i = j + 1
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def shell_invocation(tokens):
    """识别命令段里的 bash/sh/zsh/dash 调用，也认 env、timeout、docker exec 等前缀之后的 shell。

    返回 ("inline", 脚本字符串)、("stdin", None) 或 None。
    """
    start = next((index for index, token in enumerate(tokens) if os.path.basename(token) in SHELLS), None)
    if start is None:
        return None
    inline = False
    i = start + 1
    while i < len(tokens):
        token = tokens[i]
        if token == "--":
            i += 1
            break
        if token in ("-o", "+o", "-O", "+O", "--rcfile", "--init-file"):
            i += 2
            continue
        if len(token) > 1 and token[0] in "-+":
            if token[0] == "-" and not token.startswith("--") and "c" in token[1:]:
                inline = True
            i += 1
            continue
        break
    if inline:
        return ("inline", tokens[i]) if i < len(tokens) else None
    return ("stdin", None)


def normalize_shell_text(text, home):
    """去掉引号、展开 $HOME、${HOME} 与单词开头的 ~，合并空白；用于比较包装前缀。"""
    text = text.replace('"', "").replace("'", "")
    text = re.sub(r"\$\{HOME\}|\$HOME(?![A-Za-z0-9_])", lambda _: home, text)
    text = re.sub(r"(^|\s)~(?=/|\s|$)", lambda match: match.group(1) + home, text)
    return " ".join(text.split())


def starts_with_wrapper(segment, wrapper):
    home = os.environ.get("HOME") or os.path.expanduser("~")
    normalized = normalize_shell_text(segment, home)
    prefix = normalize_shell_text(wrapper, home)
    return bool(prefix) and (normalized == prefix or normalized.startswith(prefix + " "))


def is_abbreviation(name, full, minimum):
    return len(name) >= minimum and full.startswith(name)


def git_subcommand(tokens):
    i = 1
    while i < len(tokens):
        token = tokens[i]
        if token in GIT_GLOBAL_WITH_VALUE:
            i += 2
        elif token.startswith("-"):
            i += 1
        else:
            return token, tokens[i + 1:]
    return None


def commit_skips_hooks(args):
    i = 0
    while i < len(args):
        token = args[i]
        if token == "--":
            break
        if token.startswith("--"):
            name = token.split("=", 1)[0]
            if is_abbreviation(name, "--no-verify", len("--no-veri")):
                return True
            if "=" not in token and name in COMMIT_LONG_WITH_VALUE:
                i += 1
        elif token.startswith("-") and len(token) > 1:
            for position, flag in enumerate(token[1:], 1):
                if flag == "n":
                    return True
                if flag in COMMIT_SHORT_WITH_VALUE:
                    if position == len(token) - 1:
                        i += 1
                    break
                if flag in COMMIT_SHORT_OPTIONAL_VALUE:
                    break
        i += 1
    return False


def push_flags(args):
    """返回 (是否跳过钩子, 是否强制推送)。"""
    no_verify = force = False
    positional, i, options_done = [], 0, False
    while i < len(args):
        token = args[i]
        if options_done or not token.startswith("-") or token == "-":
            positional.append(token)
        elif token == "--":
            options_done = True
        elif token.startswith("--"):
            name = token.split("=", 1)[0]
            if is_abbreviation(name, "--no-verify", len("--no-veri")):
                no_verify = True
            elif name == "--force" or is_abbreviation(name, "--force-with-lease", len("--force-w")):
                force = True
            elif "=" not in token and name in PUSH_LONG_WITH_VALUE:
                i += 1
        else:
            for position, flag in enumerate(token[1:], 1):
                if flag == "f":
                    force = True
                if flag in PUSH_SHORT_WITH_VALUE:
                    if position == len(token) - 1:
                        i += 1
                    break
        i += 1
    if any(item.startswith("+") for item in positional):
        force = True
    return no_verify, force


def git_problems(segment, tokens):
    if not tokens or os.path.basename(tokens[0]) != "git":
        return []
    parsed = git_subcommand(tokens)
    if parsed is None:
        return []
    subcommand, args = parsed
    shown = clip(" ".join(segment.split()), 300)
    no_verify = force = False
    if subcommand == "commit":
        no_verify = commit_skips_hooks(args)
    elif subcommand == "push":
        no_verify, force = push_flags(args)
    problems = []
    if no_verify:
        problems.append(
            f"`{shown}` 会跳过 Git 钩子（内置规则：git commit / git push 禁止 --no-verify，git commit 禁止 -n）。"
            "去掉该选项，按钩子输出修正问题后再提交或推送；钩子本身有误时停下向用户说明。")
    if force:
        problems.append(
            f"`{shown}` 是强制推送（内置规则：禁止 --force、--force-with-lease、-f 及以 + 开头的 refspec）。"
            "改用普通推送；确需改写远端历史时停下向用户说明，由用户决定并亲自执行。")
    return problems


def heavy_problem(policy, segment):
    command_text = strip_quoted(segment)
    for source, pattern in policy.get("heavy_patterns", []):
        if pattern.search(command_text):
            text = f"`{segment}` 是本机重任务（命中 heavy_patterns：`{source}`）。项目规定重任务交给 PR CI 验证"
            wrapper = policy.get("heavy_wrapper")
            if wrapper:
                return text + f"；用户明确要求本机运行时才改用 `{wrapper} {segment}` 串行执行。"
            return text + "，本机不运行。"
    return None


def command_problems(policy, command, depth=0):
    """逐段检查命令；heredoc 正文和引号内文字不算命令，shell 的 -c 脚本与标准输入 heredoc 递归检查。"""
    problems = []

    def add(items):
        for item in items:
            if item not in problems:
                problems.append(item)

    wrapper = policy.get("heavy_wrapper")
    for text, heredocs in split_segments(command):
        segment = strip_leading_words(text)
        if not segment:
            continue
        if wrapper and starts_with_wrapper(segment, wrapper):
            continue
        tokens = tokenize(segment)
        heavy = heavy_problem(policy, segment)
        add([heavy] if heavy else [])
        add(git_problems(segment, tokens))
        shell = shell_invocation(tokens) if depth < MAX_SHELL_DEPTH else None
        if shell is not None and shell[0] == "inline":
            add(command_problems(policy, shell[1], depth + 1))
        elif shell is not None:
            for body in heredocs:
                add(command_problems(policy, body, depth + 1))
    return problems


# ---------- pre-tool ----------


def compose_deny_reason(problems, gate, is_command):
    items = problems + ([gate] if gate else [])
    if gate and len(items) == 1:
        return gate
    header = "[agent-guard] 已拒绝：命令没有执行。" if is_command else "[agent-guard] 已拒绝：本次改动没有写入。"
    if len(items) == 1:
        body = items[0]
    else:
        body = "\n".join(f"{number}. {item}" for number, item in enumerate(items, 1))
    return f"{header}\n{body}\n\n{COMMAND_FOOTER if is_command else WRITE_FOOTER}"


def cmd_pre_tool(payload):
    cwd = payload_cwd(payload)
    root = find_git_root(cwd)
    if root is None:
        return
    policy, _ = load_policy(root)
    if policy is None:
        return
    tool = payload.get("tool_name")
    tool_input = payload.get("tool_input")
    command = shell_command(tool_input) if tool == "Bash" else ""
    entries = collect_write_entries(tool, tool_input, command)
    problems, gate = [], None
    if entries:
        problems, gate = write_checks(policy, root, cwd, entries, SessionState(payload.get("session_id")))
    if command:
        for item in command_problems(policy, command):
            if item not in problems:
                problems.append(item)
    if problems or gate:
        reason = compose_deny_reason(problems, gate, tool == "Bash")
        emit({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                     "permissionDecisionReason": reason}})


# ---------- stop ----------


def untracked_paths(status):
    entries = status.split(b"\0")
    i = 0
    while i < len(entries):
        entry = entries[i]
        if len(entry) > 3:
            code = entry[:2]
            if code == b"??":
                yield entry[3:]
            if b"R" in code or b"C" in code:
                i += 1  # -z 格式中重命名或复制的原路径单独占一项
        i += 1


def workspace_fingerprint(root):
    """sha256(HEAD + git status + git diff HEAD + 未跟踪文件 路径:大小:mtime_ns)。"""
    digest = hashlib.sha256()
    head = git_text(["rev-parse", "--verify", "-q", "HEAD"], root) or ""
    digest.update(head.encode("utf-8", "surrogateescape") + b"\0")
    code, status, err = run_git(["--no-optional-locks", "status", "--porcelain=v1", "-z",
                                 "--untracked-files=all"], root)
    if code != 0:
        raise GuardError("git status 失败：" + err.decode("utf-8", "replace").strip())
    digest.update(status + b"\0")
    if head:
        diffs = [["diff", "HEAD", "--binary", "--no-ext-diff"]]
    else:  # 还没有提交时 git diff HEAD 不可用，改用暂存区与工作区差异
        diffs = [["diff", "--cached", "--binary", "--no-ext-diff"], ["diff", "--binary", "--no-ext-diff"]]
    for args in diffs:
        _, out, _ = run_git(["--no-optional-locks", *args], root)
        digest.update(out + b"\0")
    root_bytes = os.fsencode(root)
    for path in untracked_paths(status):
        try:
            info = os.lstat(os.path.join(root_bytes, path))
        except OSError:
            continue
        digest.update(path + f":{info.st_size}:{info.st_mtime_ns}\0".encode("ascii"))
    return digest.hexdigest()


def run_check(argv, root, timeout=CHECK_TIMEOUT):
    """运行一项收尾检查，返回 (退出码, 合并输出)；超时退出码为 None；无法启动返回 None。"""
    with tempfile.TemporaryFile() as output:
        try:
            proc = subprocess.Popen(argv, cwd=root, stdin=subprocess.DEVNULL, stdout=output,
                                    stderr=subprocess.STDOUT, start_new_session=True)
        except OSError as exc:
            warn(f"收尾检查 `{shlex.join(argv)}` 无法启动（{exc}），视为策略配置问题，已跳过。")
            return None
        try:
            code = proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except OSError:
                proc.kill()
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                pass
            return None, f"超时 {timeout:g} 秒"
        output.seek(0)
        return code, output.read().decode("utf-8", "replace")


def failure_signature(argv, code, output):
    normalized = re.sub(r"[0-9]+", "#", output)
    data = json.dumps([argv, code, normalized], ensure_ascii=False)
    return hashlib.sha256(data.encode("utf-8", "replace")).hexdigest()


def stop_reason(argv, code, output):
    status = f"退出码 {code}" if code is not None else "超时"
    lines = output.splitlines()
    if len(lines) > OUTPUT_HEAD_LINES:
        title = f"--- 检查输出（共 {len(lines)} 行，以下为前 {OUTPUT_HEAD_LINES} 行）---"
    else:
        title = "--- 检查输出 ---"
    body = "\n".join(clip(line) for line in lines[:OUTPUT_HEAD_LINES]) or "（无输出）"
    return (f"[agent-guard] 收尾检查未通过：`{shlex.join(argv)}`（{status}）。按下列输出修正本次改动后再结束；"
            "确属既有问题或超出本任务范围时，在交付说明中写明原因和证据，不要删改检查或策略来绕过。\n"
            f"{title}\n{body}")


def cmd_stop(payload):
    root = find_git_root(payload_cwd(payload))
    if root is None:
        return
    policy, _ = load_policy(root)
    if not policy:
        return
    session = payload.get("session_id")
    state = SessionState(session)
    checks = []
    # 合并和清理可能只改变 Git 元数据，工作区指纹不代表收尾进度。
    if isinstance(session, str) and re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_.-]*", session):
        checks = [argv + [session] for argv in policy.get("closeout_checks", [])]
    current = None
    if policy.get("stop_checks"):
        current = workspace_fingerprint(root)
        with state.locked() as data:
            if root_state(data, root).get("last_fingerprint") != current:
                checks = policy["stop_checks"] + checks
    if not checks:
        return
    failure = None
    for argv in checks:
        result = run_check(argv, root)
        if result is not None and result[0] != 0:
            failure = (argv, result[0], result[1])
            break
    active = payload.get("stop_hook_active") is True
    with state.locked() as data:
        entry = root_state(data, root)
        entry["last_fingerprint"] = current
        if failure is None:
            entry["last_failure"] = None
            entry["blocks"] = 0
            return
        signature = failure_signature(*failure)
        blocks = entry.get("blocks") if isinstance(entry.get("blocks"), int) else 0
        if active and signature == entry.get("last_failure"):
            warn("收尾检查仍以相同结果失败；为防止循环，本次放行。")
            return
        if active and blocks >= MAX_STOP_BLOCKS:
            warn(f"收尾检查已连续阻断 {blocks} 次，达到上限，本次放行。")
            return
        entry["blocks"] = blocks + 1 if active else 1
        entry["last_failure"] = signature
    emit({"decision": "block", "reason": stop_reason(*failure)})


# ---------- session-start ----------


def describe_branch(root):
    name = git_text(["symbolic-ref", "--short", "-q", "HEAD"], root)
    if name:
        return name
    commit = git_text(["rev-parse", "--short", "HEAD"], root) or "未知"
    return f"（detached HEAD，位于提交 {commit}）"


def git_common_directory(root):
    common = git_text(["rev-parse", "--git-common-dir"], root)
    return os.path.realpath(os.path.join(root, common)) if common else None


def main_checkout(root, common):
    if not common:
        return None, "未知（无法读取 Git 公共目录）"
    if os.path.basename(common) != ".git":
        return None, f"未知（Git 公共目录 {common} 不是 .git 目录）"
    main = os.path.dirname(common)
    location = "当前就在主检出" if main == root else "当前位于另一个 worktree"
    return main, f"{main}（{location}）"


def describe_requirements_repo(path, root, main, project_common):
    candidates = [os.path.realpath(os.path.join(root, path))]
    if main and main != root and not os.path.isabs(path):
        candidates.append(os.path.realpath(os.path.join(main, path)))

    for candidate in dict.fromkeys(candidates):
        if not os.path.isdir(candidate) or find_git_root(candidate) != candidate:
            continue
        common = git_common_directory(candidate)
        if common and common != project_common:
            return candidate

    return f"未找到独立 Git 仓库（已检查：{'、'.join(candidates)}）"


def record_stop_baseline(root, session_id):
    current = workspace_fingerprint(root)
    with SessionState(session_id).locked() as data:
        entry = root_state(data, root)
        if not entry.get("last_fingerprint"):
            entry["last_fingerprint"] = current


def cmd_session_start(payload):
    root = find_git_root(payload_cwd(payload))
    if root is None:
        return
    policy, problems = load_policy(root)
    if policy is None:
        return
    common = git_common_directory(root)
    main, main_description = main_checkout(root, common)
    lines = [
        "[agent-guard] 会话环境",
        "- 当前分支：" + describe_branch(root),
        "- worktree 根目录：" + root,
        "- 主检出：" + main_description,
    ]
    requirements_repo = policy.get("requirements_repo")
    if requirements_repo:
        location = describe_requirements_repo(requirements_repo, root, main, common)
        lines.append("- 需求仓库：" + location)
    lines.append("- 本机重任务锁：" + heavy_lock_status())
    lines.extend(policy.get("session_notes", []))
    if problems:
        lines.append("策略问题：" + "；".join(problems))
    lines.append(FINAL_REMINDER)
    if policy.get("stop_checks"):
        try:
            record_stop_baseline(root, payload.get("session_id"))
        except Exception as exc:  # 基线失败不影响会话信息
            warn(f"无法记录收尾检查基线（{exc}）。")
    emit({"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": "\n".join(lines)}})


# ---------- heavy ----------


def heavy_paths():
    directory = os.path.join(os.path.expanduser("~"), ".cache", "agent-guard")
    return directory, os.path.join(directory, "heavy.lock"), os.path.join(directory, "heavy.json")


def try_flock(fd):
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except BlockingIOError:
        return False


def read_holder(info_path):
    try:
        with open(info_path, "r", encoding="utf-8") as handle:
            info = json.load(handle)
    except (OSError, ValueError):
        return None
    return info if isinstance(info, dict) else None


def describe_holder(info):
    if not info:
        return "持有者信息暂不可读"
    return "pid {}，命令 `{}`，目录 {}，开始于 {}".format(
        info.get("pid"), info.get("command"), info.get("cwd"), info.get("started"))


def heavy_lock_status():
    _, lock_path, info_path = heavy_paths()
    if not os.path.exists(lock_path):
        return "空闲"
    try:
        fd = os.open(lock_path, os.O_RDONLY)
    except OSError as exc:
        return f"未知（{exc}）"
    try:
        if try_flock(fd):
            fcntl.flock(fd, fcntl.LOCK_UN)
            return "空闲"
        return "占用中（" + describe_holder(read_holder(info_path)) + "）"
    except OSError as exc:
        return f"未知（{exc}）"
    finally:
        os.close(fd)


class HeavyLock:
    """`~/.cache/agent-guard/heavy.lock` 上的 flock 互斥锁；持有者信息写在 heavy.json。"""

    def __init__(self, display):
        directory, self.lock_path, self.info_path = heavy_paths()
        os.makedirs(directory, exist_ok=True)
        self.fd = os.open(self.lock_path, os.O_RDWR | os.O_CREAT, 0o644)
        try:
            self._acquire()
            self._write_info(display)
        except BaseException:
            os.close(self.fd)
            raise

    def _acquire(self):
        if try_flock(self.fd):
            return
        holder = read_holder(self.info_path)
        warn("排队等待，当前持有者：" + describe_holder(holder))
        last = self._key(holder)
        while not try_flock(self.fd):
            time.sleep(HEAVY_POLL_SECONDS)
            holder = read_holder(self.info_path)
            if holder and self._key(holder) != last:
                warn("仍在排队，当前持有者变为：" + describe_holder(holder))
                last = self._key(holder)
        warn("已获得本机重任务锁，开始运行。")

    @staticmethod
    def _key(holder):
        return (holder.get("pid"), holder.get("started"), holder.get("command")) if holder else None

    def _write_info(self, display):
        info = {"pid": os.getpid(), "command": display, "cwd": os.getcwd(),
                "started": time.strftime("%Y-%m-%d %H:%M:%S")}
        temp = f"{self.info_path}.{os.getpid()}.tmp"
        with open(temp, "w", encoding="utf-8") as handle:
            json.dump(info, handle, ensure_ascii=False)
        os.replace(temp, self.info_path)

    def release(self):
        try:
            os.unlink(self.info_path)
        except OSError:
            pass
        os.close(self.fd)


class Interrupted(Exception):
    """heavy 运行期间收到终止信号。"""

    def __init__(self, signum):
        super().__init__(signum)
        self.signum = signum


def stop_child(child):
    if child.poll() is not None:
        return
    try:
        child.terminate()
        child.wait(timeout=10)
    except subprocess.TimeoutExpired:
        child.kill()
        child.wait()
    except OSError:
        pass


def run_foreground(args, use_shell):
    """前台运行命令并返回退出码；收到 SIGTERM、SIGINT、SIGHUP 时终止子进程后以 128+信号号退出。

    信号处理函数只抛出异常：被打断的 Popen.wait 持有不可重入的内部锁，不能在处理函数里再次等待。
    """

    def interrupt(signum, _frame):
        raise Interrupted(signum)

    signals = (signal.SIGTERM, signal.SIGINT, signal.SIGHUP)
    previous = {sig: signal.signal(sig, interrupt) for sig in signals}
    child = None
    try:
        try:
            child = subprocess.Popen(args[0] if use_shell else args, shell=use_shell)
        except OSError as exc:
            warn(f"命令无法启动：{exc}")
            return 127 if isinstance(exc, FileNotFoundError) else 126
        code = child.wait()
        return 128 - code if code < 0 else code
    except Interrupted as exc:
        for sig in signals:  # 收尾期间忽略重复信号
            signal.signal(sig, signal.SIG_IGN)
        if child is not None:
            stop_child(child)
        warn(f"收到信号 {exc.signum}，已终止子进程。")
        return 128 + exc.signum
    finally:
        for sig, handler in previous.items():
            signal.signal(sig, handler)


def cmd_heavy(args):
    if args and args[0] == "--":
        args = args[1:]
    if not args:
        warn("用法：agent_guard.py heavy -- <命令> [参数...]；只有一个参数且含空白或 shell 元字符时交给 /bin/sh 执行。")
        return 64
    use_shell = len(args) == 1 and SHELL_META.search(args[0]) is not None
    display = args[0] if use_shell else shlex.join(args)
    lock = None
    try:
        lock = HeavyLock(display)
    except OSError as exc:
        warn(f"无法使用本机重任务锁（{exc}），不加锁直接运行。")
    except KeyboardInterrupt:
        warn("排队时收到中断，命令没有运行。")
        return 130
    try:
        return run_foreground(args, use_shell)
    finally:
        if lock is not None:
            lock.release()


# ---------- 入口 ----------

HOOKS = {"session-start": cmd_session_start, "pre-tool": cmd_pre_tool, "stop": cmd_stop}


def main(argv=None):
    args = list(sys.argv[1:] if argv is None else argv)
    if not args or args[0] in ("-h", "--help"):
        (sys.stdout if args else sys.stderr).write(__doc__)
        return 0 if args else 64
    name, rest = args[0], args[1:]
    if name == "heavy":
        return cmd_heavy(rest)
    handler = HOOKS.get(name)
    if handler is None:
        warn(f"未知子命令：{name}")
        return 64
    try:
        try:
            payload = json.loads(sys.stdin.buffer.read())
        except ValueError as exc:
            raise GuardError(f"标准输入不是合法 JSON（{exc}）") from exc
        if not isinstance(payload, dict):
            raise GuardError("标准输入不是 JSON 对象")
        handler(payload)
    except GuardError as exc:
        warn(f"{exc}；已放行。")
    except Exception as exc:  # 钩子遇到任何内部异常一律放行，避免阻断正常工作
        warn(f"内部错误，已放行：{exc!r}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
