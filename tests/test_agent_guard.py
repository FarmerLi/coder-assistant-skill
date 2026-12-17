"""护栏引擎测试：在临时 Git 仓库中按宿主钩子协议调用 agent_guard.py。"""

import importlib.util
import json
import os
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "agent_guard.py"
SPEC = importlib.util.spec_from_file_location("agent_guard", SCRIPT)
guard = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(guard)

WRAPPER = 'python3 "$HOME/.agents/skills/coder-assistant/scripts/agent_guard.py" heavy --'
WRAPPER_TILDE = "python3 ~/.agents/skills/coder-assistant/scripts/agent_guard.py heavy --"
CARD_MARK = "后端区域规则：领域层不依赖框架"
REMINDER = "编码任务用 `$coder-assistant`，按 S/M/L 分级。"

FILES = {
    "README.md": "# 项目\n",
    "app/core/service.py": "VALUE = 1\n",
    "app/core/旧说明.md": "# 旧说明\n",
    "app/legacy/utils/old.py": "OLD = 1\n",
    "backend/AGENTS.md": f"# 后端\n- {CARD_MARK}\n",
    "backend/main.py": "print('main')\n",
    "docs/standards/README.md": "# 规范索引\n- 已有主题：说明\n",
    "docs/standards/已有主题/规范.md": "# 规范\n",
    "specs/README.md": "# 需求\n",
}

# 收尾检查：每次运行在标记文件追加一行；仓库根目录有 bad-*.txt 时输出 60 行并失败
CHECK_SCRIPT = """import pathlib, sys
with open(sys.argv[1], "a") as handle:
    handle.write("run\\n")
bad = sorted(path.name for path in pathlib.Path(".").glob("bad-*.txt"))
if bad:
    print("发现违规文件：" + ", ".join(bad))
    for number in range(2, 61):
        print("明细第%03d行" % number)
    sys.exit(3)
print("ok")
"""


def base_policy():
    return {
        "version": 1,
        "session_notes": ["需求文档在 specs/ 目录。", "提交前运行 make lint。"],
        "forbidden_dir_names": ["utils", "common", "helpers"],
        "new_doc_allow": ["docs/**/*.md", "**/README.md", "**/AGENTS.md", "specs/**/*.md"],
        "doc_placement_hint": "新文档放到 docs/ 下已有主题或需求仓库。",
        "area_gates": [{"prefix": "backend/", "card": "backend/AGENTS.md"}],
        "new_dir_requires_index": [{"under": "docs/standards/", "index": "docs/standards/README.md"}],
        "require_cjk_name": [{"under": "specs/", "except": ["README.md", "AGENTS.md", "*.json"]}],
        "heavy_patterns": [r"\bmake\s+(test|e2e)\b", r"\bdocker\s+compose\s+up\b"],
        "heavy_wrapper": WRAPPER,
    }


def wait_until(predicate, timeout=10.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.02)
    raise AssertionError("等待条件超时")


class GuardCase(unittest.TestCase):
    """每个用例一个临时 Git 仓库；HOME 与 TMPDIR 指向临时目录，不碰真实 ~/.cache。"""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.home = self.base / "home"
        self.tmpdir = self.base / "tmp"
        self.repo = self.base / "repo"
        for directory in (self.home, self.tmpdir, self.repo):
            directory.mkdir()
        self.env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
        self.env.update(HOME=str(self.home), TMPDIR=str(self.tmpdir), GIT_CONFIG_NOSYSTEM="1")
        for rel, content in self.files().items():
            self.write(rel, content)
        self.write_policy(self.policy())
        self.git("init", "-q", "-b", "main")
        self.git("config", "user.name", "Guard Test")
        self.git("config", "user.email", "guard@example.com")
        self.git("add", "-A")
        self.git("-c", "commit.gpgsign=false", "commit", "-q", "-m", "init")

    def files(self):
        return dict(FILES)

    def policy(self):
        return base_policy()

    def write(self, rel, content):
        path = self.repo / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")

    def write_policy(self, policy):
        self.write(".codex/agent-policy.json", json.dumps(policy, ensure_ascii=False, indent=2))

    def git(self, *args, cwd=None):
        return subprocess.run(["git", *args], cwd=str(cwd or self.repo), env=self.env, check=True,
                              capture_output=True, text=True).stdout

    def hook(self, event, payload=None, raw=None, cwd=None, env=None):
        data = raw if raw is not None else json.dumps(payload, ensure_ascii=False)
        return subprocess.run([sys.executable, str(SCRIPT), event], input=data, capture_output=True, text=True,
                              encoding="utf-8", env=env or self.env, cwd=str(cwd or self.repo), timeout=60)

    def pre(self, tool, tool_input, session="s1", cwd=None, env=None):
        cwd = cwd or self.repo
        payload = {"session_id": session, "cwd": str(cwd), "hook_event_name": "PreToolUse",
                   "transcript_path": str(self.base / "transcript.jsonl"), "tool_name": tool,
                   "tool_input": tool_input, "tool_use_id": "call-1", "turn_id": "turn-1"}
        return self.hook("pre-tool", payload, cwd=cwd, env=env)

    def patch(self, *lines, session="s1", key="command", cwd=None):
        text = "*** Begin Patch\n" + "\n".join(lines) + "\n*** End Patch\n"
        return self.pre("apply_patch", {key: text}, session=session, cwd=cwd)

    def bash(self, command, session="s1"):
        return self.pre("Bash", {"command": command}, session=session)

    def stop(self, session="s1", active=False, cwd=None):
        payload = {"session_id": session, "cwd": str(cwd or self.repo), "hook_event_name": "Stop",
                   "transcript_path": str(self.base / "transcript.jsonl"), "turn_id": "turn-1",
                   "stop_hook_active": active, "last_assistant_message": "完成"}
        return self.hook("stop", payload, cwd=cwd)

    def session_start(self, session="s1", cwd=None):
        payload = {"session_id": session, "cwd": str(cwd or self.repo), "hook_event_name": "SessionStart",
                   "transcript_path": str(self.base / "transcript.jsonl"), "source": "startup"}
        return self.hook("session-start", payload, cwd=cwd)

    def assertDenied(self, result):
        """拒绝输出必须是单行 JSON，字段与 PreToolUse 协议完全一致，退出码 0。"""
        self.assertEqual(result.returncode, 0, result.stderr)
        lines = result.stdout.splitlines()
        self.assertEqual(len(lines), 1, f"应拒绝：{result.stdout!r} {result.stderr}")
        data = json.loads(lines[0])
        self.assertEqual(set(data), {"hookSpecificOutput"})
        output = data["hookSpecificOutput"]
        self.assertEqual(set(output), {"hookEventName", "permissionDecision", "permissionDecisionReason"})
        self.assertEqual(output["hookEventName"], "PreToolUse")
        self.assertEqual(output["permissionDecision"], "deny")
        self.assertIsInstance(output["permissionDecisionReason"], str)
        return output["permissionDecisionReason"]

    def assertAllowed(self, result):
        self.assertEqual((result.returncode, result.stdout), (0, ""), result.stderr)

    def context(self, result):
        """解析 SessionStart 输出并核对协议字段，返回 additionalContext。"""
        self.assertEqual(result.returncode, 0, result.stderr)
        lines = result.stdout.splitlines()
        self.assertEqual(len(lines), 1, result.stdout)
        data = json.loads(lines[0])
        self.assertEqual(set(data), {"hookSpecificOutput"})
        self.assertEqual(set(data["hookSpecificOutput"]), {"hookEventName", "additionalContext"})
        self.assertEqual(data["hookSpecificOutput"]["hookEventName"], "SessionStart")
        return data["hookSpecificOutput"]["additionalContext"]


class UnitTest(unittest.TestCase):
    def test_parse_patch_operations_and_added_lines(self):
        text = ("*** Begin Patch\n*** Update File: a.py\n*** Move to: b/a.py\n@@\n-x\n+y\n"
                "*** Add File: c.md\n+hi\n+there\n*** Delete File: d.py\n*** End Patch\n+outside\n")
        self.assertEqual(guard.parse_patch(text), [
            ("update", "a.py", []), ("move", "b/a.py", ["y"]), ("add", "c.md", ["hi", "there"]),
            ("delete", "d.py", []),
        ])

    def test_glob_semantics(self):
        self.assertTrue(guard.glob_match("**/README.md", "README.md"))
        self.assertTrue(guard.glob_match("**/README.md", "a/b/README.md"))
        self.assertFalse(guard.glob_match("**/README.md", "aREADME.md"))
        self.assertTrue(guard.glob_match("docs/**/*.md", "docs/x.md"))
        self.assertTrue(guard.glob_match("docs/**/*.md", "docs/a/b/x.md"))
        self.assertFalse(guard.glob_match("docs/*.md", "docs/a/x.md"))
        self.assertTrue(guard.glob_match("docs/**", "docs/a/b.txt"))
        self.assertTrue(guard.glob_match("docs/?.md", "docs/a.md"))
        self.assertFalse(guard.glob_match("docs/?.md", "docs/ab.md"))

    def test_check_timeout_counts_as_failure(self):
        started = time.monotonic()
        with tempfile.TemporaryDirectory() as folder:
            code, output = guard.run_check([sys.executable, "-c", "import time; time.sleep(10)"], folder, timeout=0.3)
        self.assertLess(time.monotonic() - started, 5)
        self.assertIsNone(code)
        self.assertEqual(output, "超时 0.3 秒")
        self.assertIn("（超时）", guard.stop_reason(["make", "check"], None, "超时 120 秒"))


class WriteTargetTest(GuardCase):
    def test_relative_and_absolute_patch_paths(self):
        reason = self.assertDenied(self.patch("*** Add File: app/core/utils/x.py", "+X = 1"))
        self.assertIn("app/core/utils/x.py", reason)
        self.assertIn("本次改动没有写入", reason)
        absolute = self.repo / "app/core/helpers/y.py"
        self.assertIn("app/core/helpers/y.py", self.assertDenied(self.patch(f"*** Add File: {absolute}", "+Y = 1")))

    def test_relative_paths_resolve_against_payload_cwd(self):
        reason = self.assertDenied(self.patch("*** Add File: core/utils/z.py", "+Z = 1", cwd=self.repo / "app"))
        self.assertIn("app/core/utils/z.py", reason)

    def test_targets_outside_repository_are_ignored(self):
        outside = self.base / "outside" / "utils" / "说明.md"
        self.assertAllowed(self.patch(f"*** Add File: {outside}", "+x"))
        self.assertAllowed(self.pre("Write", {"file_path": str(outside), "content": "x"}))

    def test_move_target_is_a_new_file(self):
        reason = self.assertDenied(self.patch(
            "*** Update File: app/core/service.py", "*** Move to: app/core/common/service.py", "@@",
            "-VALUE = 1", "+VALUE = 2"))
        self.assertIn("app/core/common/service.py", reason)

    def test_existing_targets_are_not_new_files(self):
        self.assertAllowed(self.patch("*** Update File: app/legacy/utils/old.py", "@@", "-OLD = 1", "+OLD = 2"))
        self.assertAllowed(self.patch("*** Update File: app/core/旧说明.md", "@@", "+补充"))
        self.assertAllowed(self.patch("*** Delete File: app/legacy/utils/old.py"))
        self.assertAllowed(self.patch("*** Add File: app/legacy/utils/old.py", "+OLD = 3"))

    def test_patch_text_from_input_and_patch_keys(self):
        for key in ("input", "patch"):
            with self.subTest(key=key):
                self.assertDenied(self.patch("*** Add File: app/core/utils/k.py", "+K = 1", key=key))

    def test_patch_embedded_in_bash(self):
        command = ("apply_patch <<'EOF'\n*** Begin Patch\n*** Add File: app/core/utils/b.py\n+B = 1\n"
                   "*** End Patch\nEOF")
        reason = self.assertDenied(self.bash(command))
        self.assertIn("命令没有执行", reason)
        self.assertIn("app/core/utils/b.py", reason)
        harmless = ("apply_patch <<'EOF'\n*** Begin Patch\n*** Add File: docs/运行说明.md\n+先运行 make test\n"
                    "*** End Patch\nEOF")
        self.assertAllowed(self.bash(harmless))

    def test_claude_code_tools(self):
        self.assertDenied(self.pre("Write", {"file_path": str(self.repo / "app/core/utils/w.py"), "content": "W"}))
        self.assertAllowed(self.pre("Write", {"file_path": str(self.repo / "app/legacy/utils/old.py"), "content": "O"}))
        self.assertAllowed(self.pre("Edit", {"file_path": str(self.repo / "app/legacy/utils/old.py"),
                                             "old_string": "1", "new_string": "2"}))
        reason = self.assertDenied(self.pre("MultiEdit", {"file_path": str(self.repo / "app/core/新说明.md"),
                                                         "edits": [{"old_string": "", "new_string": "x"}]}))
        self.assertIn("new_doc_allow", reason)
        self.assertDenied(self.pre("NotebookEdit", {"notebook_path": str(self.repo / "app/helpers/n.ipynb"),
                                                    "new_source": "x"}))


class WriteRuleTest(GuardCase):
    def test_forbidden_dir_names(self):
        reason = self.assertDenied(self.patch("*** Add File: app/core/utils/x.py", "+X = 1"))
        self.assertIn("forbidden_dir_names", reason)
        self.assertIn("`utils`", reason)
        self.assertDenied(self.patch("*** Add File: app/legacy/utils/new.py", "+N = 1"))
        self.assertAllowed(self.patch("*** Add File: app/core/model.py", "+M = 1"))
        self.assertAllowed(self.patch("*** Add File: app/core/utils.py", "+U = 1"))

    def test_allowed_top_level_dirs_checks_new_targets(self):
        self.write_policy({**base_policy(), "allowed_top_level_dirs": ["app"]})

        reason = self.assertDenied(self.patch("*** Add File: unexpected/nested/file.py", "+x"))
        self.assertIn("allowed_top_level_dirs", reason)
        self.assertIn("`unexpected`", reason)
        self.assertDenied(self.pre("Write", {"file_path": "docs/extra.py", "content": "x"}))
        self.assertDenied(self.patch("*** Update File: app/core/service.py",
                                     "*** Move to: unexpected/service.py"))
        self.assertAllowed(self.patch("*** Add File: app/core/extra.py", "+x"))
        self.assertAllowed(self.patch("*** Add File: root_file.py", "+x"))
        self.assertAllowed(self.patch("*** Update File: docs/standards/README.md", "+x"))

    def test_allowed_top_level_dirs_is_optional(self):
        self.assertAllowed(self.patch("*** Add File: arbitrary/file.py", "+x"))

        self.write_policy({**base_policy(), "allowed_top_level_dirs": []})
        self.assertDenied(self.patch("*** Add File: arbitrary/file.py", "+x"))
        self.assertAllowed(self.patch("*** Add File: root_file.py", "+x"))

    def test_new_doc_allow_and_placement_hint(self):
        reason = self.assertDenied(self.patch("*** Add File: app/core/设计说明.md", "+# 说明"))
        self.assertIn("新文档放到 docs/ 下已有主题或需求仓库。", reason)
        self.assertDenied(self.patch("*** Add File: app/NOTES.MD", "+x"))
        for path in ("docs/新文档.md", "docs/a/b/深层.md", "app/README.md", "app/core/AGENTS.md"):
            with self.subTest(path=path):
                self.assertAllowed(self.patch(f"*** Add File: {path}", "+x"))
        self.assertAllowed(self.patch("*** Add File: app/core/notes.txt", "+x"))

    def test_new_dir_requires_index(self):
        reason = self.assertDenied(self.patch("*** Add File: docs/standards/新主题/规范.md", "+# 新"))
        self.assertIn("docs/standards/README.md", reason)
        self.assertIn("docs/standards/新主题/", reason)
        self.assertAllowed(self.patch(
            "*** Update File: docs/standards/README.md", "@@", " # 规范索引", "+- 新主题：说明",
            "*** Add File: docs/standards/新主题/规范.md", "+# 新"))
        self.assertAllowed(self.patch("*** Add File: docs/standards/已有主题/补充.md", "+# 补充"))
        self.assertAllowed(self.patch("*** Add File: docs/standards/顶层规范.md", "+# 顶层"))

    def test_require_cjk_name(self):
        reason = self.assertDenied(self.patch("*** Add File: specs/notes.md", "+x"))
        self.assertIn("require_cjk_name", reason)
        # except 大小写敏感；放在新目录里，避免大小写不敏感的文件系统把它当成已有的 README.md
        self.assertDenied(self.patch("*** Add File: specs/新目录/readme.md", "+x"))
        for path in ("specs/需求说明.md", "specs/data.json",
                     "specs/子目录/README.md", "app/core/english.py"):
            with self.subTest(path=path):
                self.assertAllowed(self.patch(f"*** Add File: {path}", "+x"))

    def test_multiple_problems_are_numbered_in_one_reason(self):
        reason = self.assertDenied(self.patch("*** Add File: app/core/utils/说明.md", "+x",
                                              "*** Add File: specs/notes.txt", "+y"))
        self.assertIn("\n1. ", reason)
        self.assertIn("\n2. ", reason)
        self.assertIn("\n3. ", reason)
        self.assertIn("forbidden_dir_names", reason)
        self.assertIn("new_doc_allow", reason)
        self.assertIn("require_cjk_name", reason)


class AreaGateTest(GuardCase):
    SENTENCE = "本会话首次修改 `backend/`，先阅读下列区域规则，符合后重新提交同一改动："

    def update_backend(self, session="s1"):
        return self.patch("*** Update File: backend/main.py", "@@", "-print('main')", "+print('x')", session=session)

    def test_first_write_denied_once_per_session(self):
        reason = self.assertDenied(self.update_backend())
        self.assertTrue(reason.startswith(self.SENTENCE), reason)
        self.assertIn(CARD_MARK, reason)
        self.assertAllowed(self.update_backend())
        self.assertAllowed(self.pre("Edit", {"file_path": str(self.repo / "backend/main.py"),
                                             "old_string": "main", "new_string": "x"}))
        self.assertIn(CARD_MARK, self.assertDenied(self.update_backend(session="s2")))

    def test_delete_also_triggers_gate(self):
        self.assertIn(CARD_MARK, self.assertDenied(self.patch("*** Delete File: backend/main.py")))

    def test_missing_card_only_warns(self):
        policy = base_policy()
        policy["area_gates"] = [{"prefix": "frontend/", "card": "frontend/AGENTS.md"}]
        self.write_policy(policy)
        result = self.patch("*** Add File: frontend/app.ts", "+x")
        self.assertAllowed(result)
        self.assertIn("frontend/AGENTS.md", result.stderr)

    def test_long_card_is_truncated(self):
        self.write("backend/AGENTS.md", "甲" * 9000 + "尾部标记")
        reason = self.assertDenied(self.update_backend())
        self.assertIn("已截断", reason)
        self.assertIn("backend/AGENTS.md", reason)
        self.assertNotIn("尾部标记", reason)

    def test_multiple_gates_merge_into_one_reason(self):
        policy = base_policy()
        policy["area_gates"].append({"prefix": "docs/", "card": "docs/standards/README.md"})
        self.write_policy(policy)
        reason = self.assertDenied(self.patch(
            "*** Update File: backend/main.py", "@@", "+print('x')",
            "*** Update File: docs/standards/README.md", "@@", "+- 补充"))
        self.assertTrue(reason.startswith("本会话首次修改 `backend/`、`docs/`"), reason)
        self.assertIn(CARD_MARK, reason)
        self.assertIn("规范索引", reason)

    def test_gate_combined_with_other_problem_is_recorded(self):
        reason = self.assertDenied(self.patch("*** Add File: backend/utils/x.py", "+X = 1"))
        self.assertIn("1. ", reason)
        self.assertIn("2. " + self.SENTENCE, reason)
        self.assertIn(CARD_MARK, reason)
        self.assertAllowed(self.patch("*** Add File: backend/domain/x.py", "+X = 1"))


class CommandTest(GuardCase):
    def test_heavy_commands_denied(self):
        commands = ["make test", "cd backend && make e2e", "FOO=1 BAR='a b' make test", "docker compose up -d",
                    'bash -c "make test"', "sh -lc 'cd backend && make e2e'", "make lint; make test 2>&1 | tail"]
        for command in commands:
            with self.subTest(command=command):
                reason = self.assertDenied(self.bash(command))
                self.assertIn("命令没有执行", reason)
                self.assertIn("PR CI", reason)
                self.assertIn(WRAPPER, reason)
                self.assertIn("不要换写法", reason)

    def test_quoted_text_and_heredoc_bodies_are_not_commands(self):
        commands = [
            "echo 'make test'",
            'git commit -m "make test faster"',
            "git commit -m 'fix -n option'",
            'gh pr create --title "交付" --body "本机已运行 make lint；重任务交 CI：make test"',
            "gh pr create --body-file - <<'EOF'\n## 验证\n- 交 CI：make test、docker compose up\nEOF",
            'grep -n "make test" Makefile',
        ]
        for command in commands:
            with self.subTest(command=command):
                self.assertAllowed(self.bash(command))

    def test_hits_after_segment_start_are_denied(self):
        policy = base_policy()
        policy["heavy_patterns"].append(r"\bplaywright\s+test\b")
        self.write_policy(policy)
        for command in ("npx playwright test", "cd frontend && npx playwright test --project chromium",
                        "timeout 600 bash -c 'make e2e'"):
            with self.subTest(command=command):
                self.assertIn("本机重任务", self.assertDenied(self.bash(command)))

    def test_light_commands_allowed(self):
        for command in ("make lint", "make check-boundaries", "git status", "python3 -m pytest -q tests/unit"):
            with self.subTest(command=command):
                self.assertAllowed(self.bash(command))

    def test_heavy_wrapper_allowed(self):
        engine = ".agents/skills/coder-assistant/scripts/agent_guard.py"
        commands = [
            f"cd backend && {WRAPPER_TILDE} make test",
            f"{WRAPPER} make test",
            f"python3 ${{HOME}}/{engine} heavy -- make e2e",
            f"python3 '$HOME/{engine}' heavy -- docker compose up",
            f"python3 {self.home}/{engine} heavy -- make test",
            f'{WRAPPER_TILDE} bash -c "make test && make e2e"',
        ]
        for command in commands:
            with self.subTest(command=command):
                self.assertAllowed(self.bash(command))

    def test_heavy_after_wrapper_segment_denied(self):
        reason = self.assertDenied(self.bash(f"{WRAPPER_TILDE} true; make test"))
        self.assertIn(f"`{WRAPPER} make test`", reason)

    def test_without_wrapper_every_hit_is_denied(self):
        policy = base_policy()
        del policy["heavy_wrapper"]
        self.write_policy(policy)
        reason = self.assertDenied(self.bash(f"{WRAPPER} make test"))
        self.assertIn("本机不运行", reason)

    def test_no_verify_denied(self):
        for command in ("git commit --no-verify -m x", "git commit -n -m x", "git commit -nm x", "git commit -anm x",
                        "git push --no-verify", "git -c core.editor=true commit --no-verify",
                        "git commit --no-veri -m x"):
            with self.subTest(command=command):
                reason = self.assertDenied(self.bash(command))
                self.assertIn("--no-verify", reason)
                self.assertIn("命令没有执行", reason)

    def test_option_values_are_not_misjudged(self):
        for command in ('git commit -m "说明 --no-verify 的危害"', "git commit -mn", "git commit -uno -m x",
                        "git commit -F - <<'EOF'\n不要 git push --force\nEOF", "git log --format=%n"):
            with self.subTest(command=command):
                self.assertAllowed(self.bash(command))

    def test_force_push_denied(self):
        for command in ("git push --force", "git push -f", "git push -uf origin feat/x", "git push --force-with-lease",
                        "git push --force-with-lease=main:abc123 origin main", "git push origin +feat/x",
                        "git -C . push --force origin main"):
            with self.subTest(command=command):
                self.assertIn("强制推送", self.assertDenied(self.bash(command)))

    def test_plain_push_allowed(self):
        for command in ("git push -u origin feat/x", "git push origin feat/x", "git push --force-if-includes"):
            with self.subTest(command=command):
                self.assertAllowed(self.bash(command))

    def test_shell_c_inner_command_checked(self):
        self.assertIn("强制推送", self.assertDenied(self.bash('sh -c "git push --force"')))
        for command in ("sh -c 'make e2e'", 'bash -lc "docker compose up -d"', "zsh -c 'echo ok && make e2e'",
                        "bash <<'EOF'\nmake test\nEOF"):
            with self.subTest(command=command):
                self.assertIn("本机重任务", self.assertDenied(self.bash(command)))

    def test_multiple_command_problems_numbered(self):
        reason = self.assertDenied(self.bash("make test && git push --force --no-verify"))
        for marker in ("1. ", "2. ", "3. "):
            self.assertIn(marker, reason)


class FailOpenTest(GuardCase):
    def assertSilent(self, result):
        self.assertEqual((result.returncode, result.stdout), (0, ""), result.stderr)

    def test_no_policy_file_all_events_silent(self):
        (self.repo / ".codex/agent-policy.json").unlink()
        for result in (self.patch("*** Add File: app/core/utils/x.md", "+x"), self.bash("git push --force"),
                       self.stop(), self.session_start()):
            self.assertSilent(result)
            self.assertEqual(result.stderr, "")

    def test_invalid_stdin_allows(self):
        for event in ("pre-tool", "stop", "session-start"):
            for raw in ("not json", "[1, 2]", ""):
                with self.subTest(event=event, raw=raw):
                    result = self.hook(event, raw=raw)
                    self.assertSilent(result)
                    self.assertIn("[agent-guard]", result.stderr)
                    self.assertIn("JSON", result.stderr)

    def test_corrupt_policy_allows(self):
        self.write(".codex/agent-policy.json", "{not json")
        for result in (self.patch("*** Add File: app/core/utils/x.py", "+x"), self.bash("make test"),
                       self.session_start(), self.stop()):
            self.assertSilent(result)
            self.assertIn("策略文件", result.stderr)

    def test_git_unavailable_allows(self):
        env = dict(self.env, PATH=str(self.base / "empty-bin"))
        result = self.pre("Bash", {"command": "make test"}, env=env)
        self.assertSilent(result)
        self.assertIn("git", result.stderr)

    def test_outside_git_repository_silent(self):
        plain = self.base / "plain"
        plain.mkdir()
        result = self.patch("*** Add File: utils/x.md", "+x", cwd=plain)
        self.assertSilent(result)

    def test_wrong_field_type_ignores_only_that_key(self):
        policy = base_policy()
        policy["forbidden_dir_names"] = "utils"
        policy["area_gates"] = [{"prefix": "backend/"}, {"prefix": "backend/", "card": "backend/AGENTS.md"}]
        policy["typo_field"] = True
        self.write_policy(policy)
        allowed = self.patch("*** Add File: app/core/utils/x.py", "+X = 1")
        self.assertAllowed(allowed)
        self.assertIn("`forbidden_dir_names` 应为字符串数组，已忽略", allowed.stderr)
        self.assertIn("new_doc_allow", self.assertDenied(self.patch("*** Add File: app/core/说明.md", "+x")))
        self.assertIn(CARD_MARK, self.assertDenied(self.patch("*** Update File: backend/main.py", "@@", "+x")))
        context = self.context(self.session_start())
        problem_line = next(line for line in context.splitlines() if line.startswith("策略问题："))
        self.assertIn("forbidden_dir_names", problem_line)
        self.assertIn("`area_gates` 第 1 项", problem_line)
        self.assertIn("typo_field", problem_line)
        self.assertEqual(context.splitlines()[-1], REMINDER)

    def test_invalid_regex_is_skipped(self):
        policy = base_policy()
        policy["heavy_patterns"] = ["(unclosed", r"\bmake\s+test\b"]
        self.write_policy(policy)
        result = self.bash("make test")
        self.assertIn("本机重任务", self.assertDenied(result))
        self.assertIn("正则无法编译", result.stderr)


class StopTest(GuardCase):
    def setUp(self):
        super().setUp()
        self.marker = self.base / "check-runs.log"
        policy = base_policy()
        policy["stop_checks"] = [[sys.executable, "tools/check.py", str(self.marker)]]
        self.write_policy(policy)
        self.git("add", "-A")
        self.git("-c", "commit.gpgsign=false", "commit", "-q", "-m", "stop checks")

    def files(self):
        return dict(FILES, **{"tools/check.py": CHECK_SCRIPT})

    def runs(self):
        return len(self.marker.read_text().splitlines()) if self.marker.exists() else 0

    def assertBlocked(self, result):
        self.assertEqual(result.returncode, 0, result.stderr)
        lines = result.stdout.splitlines()
        self.assertEqual(len(lines), 1, f"应阻断：{result.stdout!r} {result.stderr}")
        data = json.loads(lines[0])
        self.assertEqual(set(data), {"decision", "reason"})
        self.assertEqual(data["decision"], "block")
        return data["reason"]

    def assertPassed(self, result):
        self.assertEqual((result.returncode, result.stdout), (0, ""), result.stderr)

    def bad(self, name):
        (self.repo / f"bad-{name}.txt").write_text(name, encoding="utf-8")

    def test_closeout_checked_even_when_clean_and_only_for_own_session(self):
        policy = base_policy()
        policy["closeout_checks"] = [[sys.executable, "-c",
            "import sys; print('pending'); sys.exit(2 if sys.argv[1] == 's1' else 0)"]]
        self.write_policy(policy)
        self.context(self.session_start())
        self.assertPassed(self.stop(session="other"))
        self.assertIn("pending", self.assertBlocked(self.stop()))
        self.assertPassed(self.stop(active=True))
        self.assertEqual(self.runs(), 0)

    def test_closeout_does_not_hide_failed_fast_check(self):
        policy = base_policy()
        policy["closeout_checks"] = [[sys.executable, "-c", "pass"]]
        policy["stop_checks"] = [[sys.executable, "tools/check.py", str(self.marker)]]
        self.write_policy(policy)
        self.bad("a")
        self.assertIn("tools/check.py", self.assertBlocked(self.stop()))

    def test_unchanged_workspace_does_not_run_checks(self):
        self.context(self.session_start())
        self.assertPassed(self.stop())
        self.assertEqual(self.runs(), 0)
        # 没有基线的新会话首次结束时运行一次；之后没有新变化不再运行
        self.assertPassed(self.stop(session="fresh"))
        self.assertEqual(self.runs(), 1)
        self.assertPassed(self.stop(session="fresh"))
        self.assertEqual(self.runs(), 1)

    def test_failure_blocks_with_first_40_lines(self):
        self.context(self.session_start())
        self.bad("a")
        reason = self.assertBlocked(self.stop())
        self.assertIn("tools/check.py", reason)
        self.assertIn("退出码 3", reason)
        self.assertIn("发现违规文件：bad-a.txt", reason)
        self.assertIn("明细第040行", reason)
        self.assertNotIn("明细第041行", reason)
        self.assertIn("共 60 行", reason)
        self.assertIn("交付说明", reason)
        self.assertIn("不要删改检查", reason)

    def test_same_failure_with_active_flag_allows(self):
        self.context(self.session_start())
        self.bad("a")
        self.assertBlocked(self.stop())
        (self.repo / "app/core/service.py").write_text("VALUE = 2\n", encoding="utf-8")
        result = self.stop(active=True)
        self.assertPassed(result)
        self.assertIn("防止循环", result.stderr)
        self.assertEqual(self.runs(), 2)

    def test_fixed_failure_passes_and_is_remembered(self):
        self.context(self.session_start())
        self.bad("a")
        self.assertBlocked(self.stop())
        (self.repo / "bad-a.txt").unlink()
        self.assertPassed(self.stop(active=True))
        self.assertPassed(self.stop())
        self.assertEqual(self.runs(), 2)

    def test_session_start_baseline_skips_preexisting_state(self):
        self.bad("a")
        self.context(self.session_start())
        self.assertPassed(self.stop())
        self.assertEqual(self.runs(), 0)
        (self.repo / "app/core/service.py").write_text("VALUE = 3\n", encoding="utf-8")
        self.assertBlocked(self.stop())

    def test_block_count_has_hard_cap(self):
        self.context(self.session_start())
        self.bad("a")
        self.assertBlocked(self.stop())
        for name in ("b", "c"):
            self.bad(name)
            self.assertBlocked(self.stop(active=True))
        self.bad("d")
        result = self.stop(active=True)
        self.assertPassed(result)
        self.assertIn("上限", result.stderr)
        self.bad("e")
        self.assertBlocked(self.stop())

    def test_unstartable_check_is_skipped(self):
        policy = base_policy()
        policy["stop_checks"] = [[str(self.base / "missing-tool")], [sys.executable, "tools/check.py", str(self.marker)]]
        self.write_policy(policy)
        self.bad("a")
        result = self.stop()
        self.assertIn("tools/check.py", self.assertBlocked(result))
        self.assertIn("无法启动", result.stderr)
        policy["stop_checks"] = [[str(self.base / "missing-tool")]]
        self.write_policy(policy)
        result = self.stop()
        self.assertPassed(result)
        self.assertIn("无法启动", result.stderr)


class HeavyTest(GuardCase):
    def heavy(self, *args, env=None):
        return subprocess.run([sys.executable, str(SCRIPT), "heavy", *args], capture_output=True, text=True,
                              encoding="utf-8", env=env or self.env, cwd=str(self.repo), timeout=30)

    def heavy_popen(self, *command):
        proc = subprocess.Popen([sys.executable, str(SCRIPT), "heavy", "--", *command], stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, text=True, encoding="utf-8", env=self.env, cwd=str(self.repo))
        self.addCleanup(self.reap, proc)
        return proc

    @staticmethod
    def reap(proc):
        """用例失败或超时时也回收进程，避免留下孤儿进程。"""
        if proc.poll() is None:
            proc.kill()
            proc.wait()
        for stream in (proc.stdout, proc.stderr):
            if stream is not None:
                stream.close()

    @staticmethod
    def kill_quietly(pid):
        try:
            os.kill(pid, signal.SIGKILL)
        except OSError:
            pass

    def test_concurrent_runs_do_not_overlap(self):
        log, started = self.base / "intervals.log", self.base / "first-started"
        code = ("import pathlib, sys, time; start = time.time()\n"
                "if len(sys.argv) > 2: pathlib.Path(sys.argv[2]).touch()\n"
                "time.sleep(0.6)\n"
                "open(sys.argv[1], 'a').write('%f %f\\n' % (start, time.time()))\n")
        first = self.heavy_popen(sys.executable, "-c", code, str(log), str(started))
        wait_until(started.exists)
        busy = self.context(self.session_start())
        second = self.heavy_popen(sys.executable, "-c", code, str(log))
        _, first_err = first.communicate(timeout=30)
        _, second_err = second.communicate(timeout=30)
        self.assertEqual((first.returncode, second.returncode), (0, 0), first_err + second_err)
        self.assertIn(f"本机重任务锁：占用中（pid {first.pid}", busy)
        self.assertIn("排队等待，当前持有者：", second_err)
        self.assertIn(f"pid {first.pid}", second_err)
        self.assertIn(str(log), second_err)
        intervals = sorted(tuple(map(float, line.split())) for line in log.read_text().splitlines())
        self.assertEqual(len(intervals), 2)
        self.assertLessEqual(intervals[0][1], intervals[1][0])
        self.assertFalse((self.home / ".cache/agent-guard/heavy.json").exists())
        self.assertIn("本机重任务锁：空闲", self.context(self.session_start()))

    def test_exit_code_passes_through(self):
        self.assertEqual(self.heavy("--", sys.executable, "-c", "import sys; sys.exit(7)").returncode, 7)
        killed = self.heavy("--", sys.executable, "-c", "import os, signal; os.kill(os.getpid(), signal.SIGKILL)")
        self.assertEqual(killed.returncode, 128 + signal.SIGKILL)

    def test_single_string_runs_in_shell(self):
        result = self.heavy("--", "echo one > out.txt && echo two >> out.txt")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((self.repo / "out.txt").read_text(), "one\ntwo\n")
        self.assertEqual(self.heavy("--", "exit 5").returncode, 5)

    def test_multiple_arguments_run_without_shell(self):
        code = "import sys; open('argv.txt', 'w').write(sys.argv[1])"
        self.assertEqual(self.heavy("--", sys.executable, "-c", code, "a b; c").returncode, 0)
        self.assertEqual((self.repo / "argv.txt").read_text(), "a b; c")

    def test_missing_command_prints_usage(self):
        for args in ((), ("--",)):
            with self.subTest(args=args):
                result = self.heavy(*args)
                self.assertEqual(result.returncode, 64)
                self.assertIn("用法", result.stderr)

    def test_unusable_lock_directory_runs_without_lock(self):
        fake_home = self.base / "home-file"
        fake_home.write_text("not a directory")
        result = self.heavy("--", sys.executable, "-c", "import sys; sys.exit(3)", env=dict(self.env, HOME=str(fake_home)))
        self.assertEqual(result.returncode, 3)
        self.assertIn("不加锁直接运行", result.stderr)

    def test_sigterm_stops_child_and_releases_lock(self):
        pid_file = self.base / "child.pid"
        code = "import os, sys, time; open(sys.argv[1], 'w').write(str(os.getpid())); time.sleep(30)"
        proc = self.heavy_popen(sys.executable, "-c", code, str(pid_file))
        wait_until(lambda: pid_file.exists() and pid_file.read_text().strip() != "")
        child = int(pid_file.read_text())
        self.addCleanup(self.kill_quietly, child)
        proc.send_signal(signal.SIGTERM)
        proc.communicate(timeout=20)
        self.assertEqual(proc.returncode, 128 + signal.SIGTERM)
        with self.assertRaises(ProcessLookupError):
            os.kill(child, 0)
        self.assertFalse((self.home / ".cache/agent-guard/heavy.json").exists())


class SessionStartTest(GuardCase):
    def test_context_in_main_checkout(self):
        context = self.context(self.session_start())
        lines = context.splitlines()
        self.assertIn("- 当前分支：main", lines)
        self.assertIn(f"- worktree 根目录：{self.repo}", lines)
        self.assertIn(f"- 主检出：{self.repo}（当前就在主检出）", lines)
        self.assertIn("- 本机重任务锁：空闲", lines)
        for note in base_policy()["session_notes"]:
            self.assertIn(note, lines)
        self.assertEqual(lines[-1], REMINDER)
        self.assertFalse(any(line.startswith("策略问题") for line in lines))
        self.assertFalse(any(line.startswith("- 需求仓库：") for line in lines))

    def test_linked_worktree_points_to_main_checkout(self):
        worktree = self.base / "wt"
        self.git("worktree", "add", "-q", "-b", "feat/x", str(worktree))
        lines = self.context(self.session_start(cwd=worktree / "app")).splitlines()
        self.assertIn("- 当前分支：feat/x", lines)
        self.assertIn(f"- worktree 根目录：{worktree}", lines)
        self.assertIn(f"- 主检出：{self.repo}（当前位于另一个 worktree）", lines)

    def test_requirements_repo_prefers_worktree_then_falls_back_to_main(self):
        worktree = self.base / "wt"
        self.git("worktree", "add", "-q", "-b", "feat/requirements", str(worktree))
        policy = {**base_policy(), "requirements_repo": "requirements"}
        (worktree / ".codex/agent-policy.json").write_text(json.dumps(policy), encoding="utf-8")
        main_docs = self.repo / "requirements"
        self.git("init", "-q", "-b", "main", str(main_docs))
        worktree_docs = worktree / "requirements"
        worktree_docs.mkdir()

        context = self.context(self.session_start(cwd=worktree / "app"))
        self.assertIn(f"- 需求仓库：{main_docs}", context.splitlines())

        self.git("init", "-q", "-b", "main", str(worktree_docs))
        context = self.context(self.session_start(cwd=worktree / "app"))
        self.assertIn(f"- 需求仓库：{worktree_docs}", context.splitlines())

    def test_requirements_repo_uses_real_absolute_path(self):
        docs = self.base / "documents"
        self.git("init", "-q", "-b", "main", str(docs))
        link = self.base / "docs-link"
        link.symlink_to(docs, target_is_directory=True)
        self.write_policy({**base_policy(), "requirements_repo": str(link)})

        context = self.context(self.session_start())
        self.assertIn(f"- 需求仓库：{docs}", context.splitlines())

    def test_requirements_repo_reports_missing_or_same_repository(self):
        other_checkout = self.base / "other"
        self.git("worktree", "add", "-q", "-b", "feat/same-repository", str(other_checkout))
        for path in ("missing", "app", ".", str(other_checkout)):
            with self.subTest(path=path):
                self.write_policy({**base_policy(), "requirements_repo": path})

                context = self.context(self.session_start())
                self.assertIn("- 需求仓库：未找到独立 Git 仓库", context)
                self.assertIn(str((self.repo / path).resolve()), context)
                self.assertIn(REMINDER, context)

    def test_detached_head_is_reported(self):
        self.git("checkout", "-q", "--detach")
        self.assertIn("detached HEAD", self.context(self.session_start()))


if __name__ == "__main__":
    unittest.main()
