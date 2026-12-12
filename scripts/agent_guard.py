#!/usr/bin/env python3
"""coder-assistant 护栏引擎：由宿主钩子调用，按项目策略拦截放错位置的写入和本机重任务。

子命令（钩子子命令从标准输入读取宿主钩子的 JSON）：
  session-start        输出会话卡并记录工作区基线
  pre-tool             检查写入落点与 Bash 命令；拒绝时退出码 2，原因写入 stderr
  stop                 工作区有新变化时运行收尾检查；失败时输出 {"decision": "block", ...}
  heavy -- CMD [ARG]   以本机全局锁串行运行重任务，排队时输出等待状态
  check-policy [ROOT]  校验策略文件并打印摘要（维护用）

策略文件为仓库根目录的 `.codex/agent-policy.json`；没有策略文件时一律放行。
钩子子命令遇到内部异常或无效策略时放行（退出码 0），错误写入 stderr。
仅使用 Python 标准库，兼容 Python 3.9 及以上版本。字段说明见 references/shared/guardrails.md。
"""

from __future__ import annotations

import fcntl
import fnmatch
import hashlib
import json
import os
import re
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path

POLICY_PATH = Path(".codex") / "agent-policy.json"
DEFAULT_DOC_EXTENSIONS = (".md", ".mdx")
CARD_MAX_LINES = 60
OUTPUT_TAIL_LINES = 40
MAX_STOP_BLOCKS_PER_TURN = 2
WRITE_TOOLS = {"apply_patch", "Edit", "Write", "MultiEdit", "NotebookEdit"}
SHELL_TOOLS = {"Bash", "exec_command", "shell"}

CJK = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")
PATCH_HEADER = re.compile(r"^\*\*\* (Add File|Update File|Delete File|Move to): (.+?)\s*$")
PATCH_OPS = {"Add File": "add", "Update File": "update", "Delete File": "delete", "Move to": "move"}
SEPARATORS = re.compile(r"&&|\|\||\$\(|[;|\n()`]")
LEADING_ASSIGN = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=\S*\s+")
LEADING_WRAPPER = re.compile(r"^(?:sudo|time|nohup|env|command|exec|nice)\s+")
SHELL_INLINE = re.compile(r"^(?:ba|z)?sh\s+-l?c\s+(.+)$", re.S)
HEAVY_WRAPPER = re.compile(r"agent_guard\.py[\"']?\s+heavy\b")

POLICY_TYPES = {
    "version": int,
    "session_card": list,
    "paths": dict,
    "lock_top_level": bool,
    "top_level_allow": list,
    "forbidden_dir_names": list,
    "forbidden_dir_scope": list,
    "forbidden_dir_hint": str,
    "new_doc": dict,
    "require_cjk_names": dict,
    "new_dir_requires_index": list,
    "area_gates": list,
    "heavy": dict,
    "deny_commands": list,
    "stop_checks": list,
}


class PolicyError(ValueError):
    """策略文件不可用。"""


# ---------- 基础工具 ----------


def guard_home() -> Path:
    """状态与锁目录；同一用户的所有会话共享，便于串行重任务。"""
    custom = os.environ.get("AGENT_GUARD_HOME")
    base = Path(custom) if custom else Path(os.environ.get("TMPDIR") or "/tmp") / "agent-guard"
    base.mkdir(parents=True, exist_ok=True)
    return base


def git(args, cwd, binary=False, timeout=15):
    options = {} if binary else {"encoding": "utf-8", "errors": "replace"}
    try:
        proc = subprocess.run(["git", *args], cwd=str(cwd), capture_output=True, timeout=timeout, **options)
    except (OSError, subprocess.SubprocessError):
        return None
    return proc.stdout if proc.returncode == 0 else None


def existing_dir(path: Path):
    probe = path
    while not probe.exists():
        if probe.parent == probe:
            return None
        probe = probe.parent
    return probe if probe.is_dir() else probe.parent


def repo_root(path: Path):
    """返回包含该路径的最近 Git 仓库根；嵌套的独立仓库按自身策略处理。"""
    base = existing_dir(path)
    if base is None:
        return None
    out = git(["rev-parse", "--show-toplevel"], base)
    return Path(out.strip()).resolve() if out and out.strip() else None


def main_checkout(root: Path):
    out = git(["rev-parse", "--git-common-dir"], root)
    if not out or not out.strip():
        return None
    common = Path(out.strip())
    common = common if common.is_absolute() else (root / common)
    common = common.resolve()
    return common.parent if common.name == ".git" else None


def relative(path: Path, root: Path):
    try:
        return path.resolve().relative_to(root).as_posix()
    except ValueError:
        return None


def to_abs(raw, cwd: Path) -> Path:
    path = Path(os.path.expanduser(str(raw).strip()))
    if not path.is_absolute():
        path = cwd / path
    return Path(os.path.normpath(str(path)))


def glob_regex(pattern: str):
    """`**/` 匹配零或多级目录，`*` 不跨目录。"""
    out, i = [], 0
    while i < len(pattern):
        if pattern.startswith("**/", i):
            out.append("(?:.*/)?")
            i += 3
        elif pattern.startswith("**", i):
            out.append(".*")
            i += 2
        elif pattern[i] == "*":
            out.append("[^/]*")
            i += 1
        elif pattern[i] == "?":
            out.append("[^/]")
            i += 1
        else:
            out.append(re.escape(pattern[i]))
            i += 1
    return re.compile("^" + "".join(out) + "$")


def glob_match(pattern: str, rel: str) -> bool:
    return bool(glob_regex(pattern).match(rel))


def shorten(text: str, limit: int = 100) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


# ---------- 策略 ----------

_POLICY_CACHE = {}


def load_policy(root: Path):
    """读取并校验策略；文件不存在返回 None，无效时抛出 PolicyError。"""
    if root in _POLICY_CACHE:
        return _POLICY_CACHE[root]
    file = root / POLICY_PATH
    if not file.is_file():
        _POLICY_CACHE[root] = None
        return None
    try:
        data = json.loads(file.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise PolicyError(f"{file}：无法解析（{exc}）") from exc
    validate_policy(data, file)
    _POLICY_CACHE[root] = data
    return data


def validate_policy(data, file):
    if not isinstance(data, dict):
        raise PolicyError(f"{file}：顶层必须是 JSON 对象")
    for key, expected in POLICY_TYPES.items():
        if key in data and not isinstance(data[key], expected):
            raise PolicyError(f"{file}：`{key}` 应为 {expected.__name__}")
    patterns = [rule.get("pattern") for rule in data.get("deny_commands", []) if isinstance(rule, dict)]
    if len(patterns) != len(data.get("deny_commands", [])):
        raise PolicyError(f"{file}：deny_commands 每项必须是含 pattern 的对象")
    patterns += list((data.get("heavy") or {}).get("patterns", []))
    for pattern in patterns:
        try:
            re.compile(pattern)
        except (re.error, TypeError) as exc:
            raise PolicyError(f"{file}：正则无效 {pattern!r}（{exc}）") from exc
    for check in data.get("stop_checks", []):
        if not isinstance(check, dict) or not isinstance(check.get("argv"), list) or not check["argv"]:
            raise PolicyError(f"{file}：stop_checks 每项需要非空 argv 数组")
    for gate in data.get("area_gates", []):
        if not isinstance(gate, dict) or not gate.get("prefix") or not gate.get("card"):
            raise PolicyError(f"{file}：area_gates 每项需要 prefix 与 card")
        if gate.get("mode", "deny_once") not in ("deny_once", "context"):
            raise PolicyError(f"{file}：area_gates.mode 只能是 deny_once 或 context")
    for entry in data.get("new_dir_requires_index", []):
        if not isinstance(entry, dict) or not entry.get("parent") or not entry.get("index"):
            raise PolicyError(f"{file}：new_dir_requires_index 每项需要 parent 与 index")


def unknown_keys(data):
    return sorted(key for key in data if key not in POLICY_TYPES and not key.startswith(("_", "$")))


def policy_or_none(root: Path):
    """钩子路径：策略无效时放行并告警，不阻断工作。"""
    try:
        return load_policy(root)
    except PolicyError as exc:
        print(f"[agent-guard] 策略无效，已放行：{exc}", file=sys.stderr)
        return None


# ---------- 会话状态 ----------


@contextmanager
def session_state(session_id: str):
    digest = hashlib.sha256((session_id or "no-session").encode("utf-8")).hexdigest()[:16]
    folder = guard_home() / "sessions" / digest
    folder.mkdir(parents=True, exist_ok=True)
    handle = open(folder / ".lock", "a+")
    try:
        fcntl.flock(handle, fcntl.LOCK_EX)
        file = folder / "state.json"
        try:
            data = json.loads(file.read_text(encoding="utf-8"))
            data = data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            data = {}
        yield data
        temp = file.with_suffix(".tmp")
        temp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        temp.replace(file)
    finally:
        fcntl.flock(handle, fcntl.LOCK_UN)
        handle.close()


# ---------- 写入检查 ----------


def parse_patch(text: str):
    """解析 apply_patch 文本，返回 (操作, 路径, 新增行文本) 列表；操作为 add/update/delete/move。"""
    ops = []
    for line in text.splitlines():
        match = PATCH_HEADER.match(line)
        if match:
            ops.append([PATCH_OPS[match.group(1)], match.group(2).strip(), []])
        elif ops and line.startswith("+"):
            ops[-1][2].append(line[1:])
    return [(op, path, "\n".join(added)) for op, path, added in ops]


def collect_writes(tool: str, tool_input: dict, cwd: Path):
    if tool == "apply_patch":
        text = tool_input.get("command") or tool_input.get("patch") or tool_input.get("input") or ""
        if isinstance(text, list):
            text = "\n".join(str(part) for part in text)
        return [(op, to_abs(path, cwd), added) for op, path, added in parse_patch(str(text))]
    path = tool_input.get("file_path") or tool_input.get("notebook_path")
    if not path:
        return []
    target = to_abs(path, cwd)
    if tool == "Write":
        return [("update" if target.exists() else "add", target, str(tool_input.get("content") or ""))]
    if tool == "MultiEdit":
        edits = tool_input.get("edits") or []
        added = "\n".join(str(edit.get("new_string", "")) for edit in edits if isinstance(edit, dict))
    else:
        added = str(tool_input.get("new_string") or "")
    return [("update", target, added)]


def placement_problems(root: Path, rel: str, policy: dict, added_by_rel: dict):
    """只检查新增文件（含移动目标）的落点。"""
    problems = []
    parts = rel.split("/")
    dirs, name = parts[:-1], parts[-1]

    if policy.get("lock_top_level") and dirs:
        top = dirs[0]
        if top not in policy.get("top_level_allow", []) and not (root / top).exists():
            problems.append(f"`{rel}`：禁止新建顶层目录 `{top}/`；放入已有目录，确需新增时先由用户确认并更新项目规则。")

    forbidden = set(policy.get("forbidden_dir_names", []))
    scopes = policy.get("forbidden_dir_scope") or [""]
    if forbidden and any(rel.startswith(scope) for scope in scopes):
        for index, part in enumerate(dirs):
            if part in forbidden and not root.joinpath(*dirs[: index + 1]).exists():
                created = "/".join(dirs[: index + 1])
                hint = policy.get("forbidden_dir_hint", "")
                problems.append(f"`{rel}`：禁止新建 `{created}/`，`{part}` 是项目禁止的目录名。{hint}".rstrip())
                break

    for entry in policy.get("new_dir_requires_index", []):
        parent = entry["parent"].rstrip("/") + "/"
        if not rel.startswith(parent):
            continue
        rest = rel[len(parent):].split("/")
        if len(rest) < 2 or (root / parent / rest[0]).exists():
            continue
        index_rel = entry["index"]
        try:
            text = (root / index_rel).read_text(encoding="utf-8")
        except OSError:
            text = ""
        text += "\n" + added_by_rel.get(index_rel, "")
        if rest[0] not in text:
            problems.append(
                f"`{rel}`：新主题目录 `{parent}{rest[0]}/` 未在 `{index_rel}` 登记；"
                "先在索引登记主题再建目录，或把内容并入已有主题。"
            )

    doc = policy.get("new_doc")
    if isinstance(doc, dict):
        extensions = tuple(ext.lower() for ext in doc.get("extensions") or DEFAULT_DOC_EXTENSIONS)
        if name.lower().endswith(extensions) and not any(glob_match(pattern, rel) for pattern in doc.get("allow", [])):
            problems.append(f"`{rel}`：新文档不在项目约定的落点内。{doc.get('hint', '')}".rstrip())

    cjk = policy.get("require_cjk_names")
    if isinstance(cjk, dict) and any(rel.startswith(prefix) for prefix in cjk.get("under", [])):
        exempt = any(fnmatch.fnmatchcase(name, pattern) for pattern in cjk.get("except", []))
        if not exempt and not CJK.search(name):
            allowed = "、".join(cjk.get("except", [])) or "无"
            problems.append(f"`{rel}`：新文件名须包含中文（例外：{allowed}）。")
    return problems


def read_card(path: Path, max_lines: int) -> str:
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return f"（区域卡 {path} 不可读）"
    if len(lines) > max_lines:
        lines = lines[:max_lines] + [f"……（共 {len(lines)} 行，其余见原文件）"]
    return "\n".join(lines)


def gate_cards(root: Path, rels, policy: dict, session_id: str):
    """返回本会话首次进入的区域卡：(拒绝一次的卡, 仅附加上下文的卡)。"""
    gates = [gate for gate in policy.get("area_gates", []) if any(rel.startswith(gate["prefix"]) for rel in rels)]
    if not gates or not session_id:
        return [], []
    deny, context = [], []
    with session_state(session_id) as state:
        shown = state.setdefault("gates", [])
        for gate in gates:
            key = f"{root}::{gate['prefix']}"
            if key in shown:
                continue
            shown.append(key)
            card = read_card(root / gate["card"], int(gate.get("max_lines", CARD_MAX_LINES)))
            text = (
                f"本会话首次修改 `{gate['prefix']}`，先对照下列区域规则核对放置、依赖方向与检查命令"
                f"（来源 `{gate['card']}`，每会话每区域只提示一次）：\n{card}"
            )
            (context if gate.get("mode") == "context" else deny).append(text)
    return deny, context


# ---------- 命令检查 ----------


def command_segments(command: str):
    """按 shell 分隔符切成命令段，去掉前置变量赋值和常见包装，展开 `sh -c`。"""
    queue, result = [command], []
    while queue and len(result) < 500:
        text = queue.pop(0)
        for part in SEPARATORS.split(text):
            segment = part.strip().lstrip("{").strip()
            while True:
                match = LEADING_ASSIGN.match(segment) or LEADING_WRAPPER.match(segment)
                if not match:
                    break
                segment = segment[match.end():]
            inline = SHELL_INLINE.match(segment)
            if inline:
                inner = inline.group(1).strip()
                if inner[:1] in ("'", '"'):
                    inner = inner[1:]
                    if inner.endswith(("'", '"')):
                        inner = inner[:-1]
                queue.append(inner)
                continue
            if segment:
                result.append(segment)
    return result


def command_problems(command: str, policy: dict):
    segments = command_segments(command)
    problems = []
    for rule in policy.get("deny_commands", []):
        pattern = re.compile(rule["pattern"])
        hit = next((segment for segment in segments if pattern.search(segment)), None)
        if hit:
            problems.append(f"`{shorten(hit)}`：{rule.get('reason') or '命中项目禁止的命令'}")
    heavy = policy.get("heavy") or {}
    if heavy.get("patterns") and not HEAVY_WRAPPER.search(command):
        for raw in heavy["patterns"]:
            pattern = re.compile(raw)
            hit = next((segment for segment in segments if pattern.search(segment)), None)
            if hit:
                problems.append(f"`{shorten(hit)}` 是本机重任务，项目规定交给 PR CI。{heavy.get('hint', '')}".rstrip())
                break
    return problems


# ---------- 钩子子命令 ----------


def cmd_pre_tool(payload: dict) -> int:
    tool = str(payload.get("tool_name") or "")
    tool_input = payload.get("tool_input")
    tool_input = tool_input if isinstance(tool_input, dict) else {"command": tool_input or ""}
    cwd = Path(str(payload.get("cwd") or os.getcwd()))
    session_id = str(payload.get("session_id") or "")

    writes, command = [], ""
    if tool in WRITE_TOOLS:
        writes = collect_writes(tool, tool_input, cwd)
    elif tool in SHELL_TOOLS:
        raw = tool_input.get("command") or tool_input.get("cmd") or ""
        command = " ".join(str(part) for part in raw) if isinstance(raw, list) else str(raw)
        if "*** Begin Patch" in command:
            writes = collect_writes("apply_patch", {"command": command}, cwd)

    problems, deny_cards, context_cards = [], [], []
    by_root = {}
    for op, path, added in writes:
        root = repo_root(path)
        if root is not None:
            by_root.setdefault(root, []).append((op, path, added))
    for root, items in by_root.items():
        policy = policy_or_none(root)
        if not policy:
            continue
        added_by_rel, touched = {}, []
        for op, path, added in items:
            rel = relative(path, root)
            if rel is None:
                continue
            added_by_rel[rel] = added_by_rel.get(rel, "") + "\n" + added
            if op != "delete":
                touched.append(rel)
        for op, path, _ in items:
            rel = relative(path, root)
            if rel is not None and op in ("add", "move"):
                problems.extend(placement_problems(root, rel, policy, added_by_rel))
        deny, context = gate_cards(root, touched, policy, session_id)
        deny_cards.extend(deny)
        context_cards.extend(context)

    if command:
        root = repo_root(cwd)
        policy = policy_or_none(root) if root else None
        if policy:
            problems.extend(command_problems(command, policy))

    if problems or deny_cards:
        lines = []
        if problems:
            lines.append("[agent-guard] 已拒绝本次操作，补丁或命令没有执行：")
            lines.extend(f"{number}. {problem}" for number, problem in enumerate(problems, 1))
            lines.append("按提示调整后重新提交；不要改用其他工具、命令或拆分写入来绕过。")
        if deny_cards:
            if not problems:
                lines.append("[agent-guard] 补丁尚未应用：核对下列区域规则，符合时重新提交同一补丁，不符合时调整后提交。")
            lines.extend(deny_cards)
        print("\n".join(lines), file=sys.stderr)
        return 2
    if context_cards:
        output = {"hookSpecificOutput": {"hookEventName": "PreToolUse", "additionalContext": "\n\n".join(context_cards)}}
        print(json.dumps(output, ensure_ascii=False))
    return 0


def fingerprint(root: Path):
    """HEAD、状态、相对 HEAD 的差异及未跟踪文件元数据的摘要；用于判断工作区是否有新变化。"""
    status = git(["status", "--porcelain=v1", "-z", "--untracked-files=all"], root)
    if status is None:
        return None
    digest = hashlib.sha256()
    digest.update((git(["rev-parse", "HEAD"], root) or "").encode("utf-8"))
    digest.update(status.encode("utf-8", "replace"))
    digest.update(git(["diff", "HEAD", "--no-ext-diff", "--binary"], root, binary=True) or b"")
    for entry in status.split("\0")[:5000]:
        if entry.startswith("?? "):
            try:
                info = (root / entry[3:]).stat()
            except OSError:
                continue
            digest.update(f"{entry[3:]}:{info.st_size}:{info.st_mtime_ns}".encode("utf-8", "replace"))
    return digest.hexdigest()


def run_check(check: dict, root: Path):
    try:
        proc = subprocess.run(
            [str(arg) for arg in check["argv"]],
            cwd=str(root / check.get("cwd", ".")),
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            timeout=float(check.get("timeout", 120)),
        )
    except (OSError, subprocess.SubprocessError) as exc:
        print(f"[agent-guard] 收尾检查未运行（{exc}），已放行。", file=sys.stderr)
        return None
    return proc.returncode, (proc.stdout or "") + (proc.stderr or "")


def cmd_stop(payload: dict) -> int:
    cwd = Path(str(payload.get("cwd") or os.getcwd()))
    root = repo_root(cwd)
    if root is None:
        return 0
    checks = (policy_or_none(root) or {}).get("stop_checks") or []
    if not checks:
        return 0
    current = fingerprint(root)
    if current is None:
        return 0
    session_id = str(payload.get("session_id") or "")
    turn = str(payload.get("turn_id") or "")
    key = str(root)
    with session_state(session_id) as state:
        known = {state.get(name, {}).get(key) for name in ("baseline", "passed", "failed")}
        if current in known:
            return 0
        if payload.get("stop_hook_active") and state.get("blocks", {}).get(turn, 0) >= MAX_STOP_BLOCKS_PER_TURN:
            return 0
    for check in checks:
        result = run_check(check, root)
        if result is None:
            continue
        code, output = result
        if code != 0:
            with session_state(session_id) as state:
                state.setdefault("failed", {})[key] = current
                blocks = state.setdefault("blocks", {})
                blocks[turn] = blocks.get(turn, 0) + 1
            tail = "\n".join(output.strip().splitlines()[-OUTPUT_TAIL_LINES:])
            name = check.get("name") or " ".join(str(arg) for arg in check["argv"])
            reason = (
                f"[agent-guard] 收尾检查未通过：{name}（退出码 {code}）。按输出修正本次改动后再结束；"
                "确属既有问题或超出本任务范围时，在交付说明中写明原因与证据，不要绕过或删除检查。\n"
                f"--- 输出末尾 ---\n{tail}"
            )
            print(json.dumps({"decision": "block", "reason": reason}, ensure_ascii=False))
            return 0
    with session_state(session_id) as state:
        state.setdefault("passed", {})[key] = current
    return 0


def lock_files():
    home = guard_home()
    return home / "heavy.lock", home / "heavy.json"


def describe_holder(info_path: Path) -> str:
    try:
        info = json.loads(info_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return "持有者信息不可读"
    return f"pid {info.get('pid')}，{info.get('command')}，目录 {info.get('cwd')}，开始于 {info.get('started')}"


def lock_status() -> str:
    lock_path, info_path = lock_files()
    with open(lock_path, "a+") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return "占用中（" + describe_holder(info_path) + "）"
        fcntl.flock(handle, fcntl.LOCK_UN)
    return "空闲"


def locate(root: Path, main, rel: str) -> str:
    here = root / rel
    if here.exists():
        return str(here)
    if main is not None and (main / rel).exists():
        return f"{main / rel}（本工作区没有，位于主检出；写入前核对其分支与状态）"
    return "未找到"


def cmd_session_start(payload: dict) -> int:
    cwd = Path(str(payload.get("cwd") or os.getcwd()))
    root = repo_root(cwd)
    if root is None:
        return 0
    warning = None
    try:
        policy = load_policy(root)
    except PolicyError as exc:
        policy, warning = None, str(exc)
    if policy is None and warning is None:
        return 0
    branch = (git(["branch", "--show-current"], root) or "").strip() or "（detached HEAD）"
    head = (git(["rev-parse", "--short", "HEAD"], root) or "").strip() or "（无提交）"
    main = main_checkout(root)
    lines = ["[agent-guard 会话卡]", f"- 仓库：{root}；分支 {branch}；HEAD {head}"]
    if main is not None and main != root:
        lines.append(f"- 当前在 worktree；主检出：{main}")
    if warning:
        lines.append(f"- 护栏策略无效，本会话不拦截：{warning}")
    if policy:
        for name, rel in (policy.get("paths") or {}).items():
            lines.append(f"- {name}：{locate(root, main, str(rel))}")
        lines.append(f"- 本机重任务锁：{lock_status()}")
        lines.extend(str(item) for item in policy.get("session_card", []))
        extra = unknown_keys(policy)
        if extra:
            lines.append(f"- 策略中有本引擎不认识的键，已忽略：{', '.join(extra)}")
        if policy.get("stop_checks"):
            current = fingerprint(root)
            if current:
                with session_state(str(payload.get("session_id") or "")) as state:
                    state.setdefault("baseline", {}).setdefault(str(root), current)
    print("\n".join(lines))
    return 0


# ---------- 非钩子子命令 ----------


def cmd_heavy(argv) -> int:
    command = argv[argv.index("--") + 1:] if "--" in argv else list(argv)
    if not command:
        print("用法：agent_guard.py heavy -- <命令> [参数...]", file=sys.stderr)
        return 64
    poll = float(os.environ.get("AGENT_GUARD_POLL", "1"))
    lock_path, info_path = lock_files()
    handle = open(lock_path, "a+")
    try:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print(f"[agent-guard] 本机重任务排队中，当前占用：{describe_holder(info_path)}", file=sys.stderr, flush=True)
            notice = time.monotonic()
            while True:
                try:
                    fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    time.sleep(poll)
                    if time.monotonic() - notice >= 30:
                        print("[agent-guard] 仍在排队……", file=sys.stderr, flush=True)
                        notice = time.monotonic()
        text = " ".join(command)
        info = {"pid": os.getpid(), "cwd": os.getcwd(), "command": shorten(text, 200), "started": time.strftime("%Y-%m-%d %H:%M:%S")}
        info_path.write_text(json.dumps(info, ensure_ascii=False), encoding="utf-8")
        print(f"[agent-guard] 已获得本机重任务锁：{shorten(text, 200)}", file=sys.stderr, flush=True)
        try:
            proc = subprocess.run(command[0], shell=True) if len(command) == 1 else subprocess.run(command)
            return proc.returncode
        except OSError as exc:
            print(f"[agent-guard] 命令无法启动：{exc}", file=sys.stderr)
            return 127
        finally:
            try:
                info_path.unlink()
            except OSError:
                pass
    finally:
        fcntl.flock(handle, fcntl.LOCK_UN)
        handle.close()


def cmd_check_policy(argv) -> int:
    root = Path(argv[0]).resolve() if argv else (repo_root(Path.cwd()) or Path.cwd())
    try:
        policy = load_policy(root)
    except PolicyError as exc:
        print(f"策略无效：{exc}")
        return 1
    if policy is None:
        print(f"未找到策略文件：{root / POLICY_PATH}")
        return 1
    errors = []
    for gate in policy.get("area_gates", []):
        if not (root / gate["card"]).is_file():
            errors.append(f"区域卡不存在：{gate['card']}")
    for entry in policy.get("new_dir_requires_index", []):
        if not (root / entry["index"]).is_file():
            errors.append(f"索引文件不存在：{entry['index']}")
    for error in errors:
        print(error)
    for key in unknown_keys(policy):
        print(f"提示：未识别的键 {key}")
    if errors:
        return 1
    summary = [
        f"区域闸门 {len(policy.get('area_gates', []))}",
        f"重任务模式 {len((policy.get('heavy') or {}).get('patterns', []))}",
        f"禁止命令 {len(policy.get('deny_commands', []))}",
        f"收尾检查 {len(policy.get('stop_checks', []))}",
    ]
    print(f"策略有效：{root / POLICY_PATH}（{'，'.join(summary)}）")
    return 0


HOOKS = {"session-start": cmd_session_start, "pre-tool": cmd_pre_tool, "stop": cmd_stop}


def read_payload() -> dict:
    raw = sys.stdin.read()
    if not raw.strip():
        return {}
    data = json.loads(raw)
    return data if isinstance(data, dict) else {}


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv or argv[0] in ("-h", "--help"):
        print(__doc__)
        return 0
    name, rest = argv[0], argv[1:]
    if name == "heavy":
        return cmd_heavy(rest)
    if name == "check-policy":
        return cmd_check_policy(rest)
    handler = HOOKS.get(name)
    if handler is None:
        print(f"未知子命令：{name}", file=sys.stderr)
        return 64
    try:
        return handler(read_payload())
    except Exception as exc:  # 钩子遇到内部异常一律放行，避免阻断正常工作
        print(f"[agent-guard] 内部错误，已放行：{exc!r}", file=sys.stderr)
        return 0


if __name__ == "__main__":
    sys.exit(main())
