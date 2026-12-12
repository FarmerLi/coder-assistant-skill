"""护栏引擎的离线测试：在临时 Git 仓库中按宿主钩子协议调用脚本。"""

import importlib.util
import json
import os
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

CHECK_SCRIPT = """import pathlib, sys
bad = sorted(str(p) for p in pathlib.Path('.').rglob('bad*.txt'))
if bad:
    print('发现违规文件：' + ', '.join(bad))
    sys.exit(1)
print('ok')
"""


def base_policy():
    return {
        "version": 1,
        "session_card": ["- 编码任务用 $coder-assistant，按 S/M/L 分级。"],
        "paths": {"需求仓库": "requirement-document"},
        "lock_top_level": True,
        "forbidden_dir_names": ["utils", "common", "helpers"],
        "forbidden_dir_hint": "按模块职责放置。",
        "new_doc": {"allow": ["**/README.md", "**/AGENTS.md", "docs/standards/**", "notes/**"], "hint": "业务文档写入需求仓库。"},
        "require_cjk_names": {"under": ["notes/"], "except": ["README.md"]},
        "new_dir_requires_index": [{"parent": "notes/验证/", "index": "notes/README.md"}],
        "area_gates": [{"prefix": "backend/", "card": "backend/AGENTS.md"}],
        "heavy": {
            "patterns": [r"^make\s+(?:task-start|check|test-backend)(?![\w-])"],
            "hint": "确需本机调试时经 heavy 包装运行。",
        },
        "deny_commands": [
            {"pattern": r"^git\b.*\s--no-verify\b", "reason": "禁止跳过钩子"},
            {"pattern": r"^git\s+push\b.*\s(?:--force(?:-with-lease)?|-f)\b", "reason": "禁止强推"},
        ],
        "stop_checks": [{"name": "lint", "argv": [sys.executable, "check.py"], "timeout": 30}],
    }


class GuardTestCase(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        base = Path(self.temp.name).resolve()
        self.home = base / "home"
        self.repo = base / "repo"
        files = {
            "app/core/service.py": "VALUE = 1\n",
            "app/legacy/utils/old.py": "OLD = 1\n",
            "backend/AGENTS.md": "# 后端区域卡\n- 禁止新建 utils/\n",
            "backend/main.py": "print('main')\n",
            "docs/standards/README.md": "# 规范\n",
            "notes/README.md": "# 索引\n- 已有主题\n",
            "notes/验证/已有主题/记录.md": "# 记录\n",
            "check.py": CHECK_SCRIPT,
        }
        for rel, content in files.items():
            path = self.repo / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content, encoding="utf-8")
        self.write_policy(base_policy())
        self.git("init", "-q", "-b", "main")
        self.git("add", "-A")
        self.git("-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-q", "-m", "init")

    def tearDown(self):
        self.temp.cleanup()

    def git(self, *args):
        subprocess.run(["git", *args], cwd=self.repo, check=True, capture_output=True)

    def write_policy(self, policy):
        path = self.repo / ".codex" / "agent-policy.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(policy, ensure_ascii=False), encoding="utf-8")

    def env(self):
        return dict(os.environ, AGENT_GUARD_HOME=str(self.home), AGENT_GUARD_POLL="0.05")

    def hook(self, event, payload=None, raw=None):
        data = raw if raw is not None else json.dumps(payload or {}, ensure_ascii=False)
        return subprocess.run(
            [sys.executable, str(SCRIPT), event],
            input=data,
            capture_output=True,
            text=True,
            env=self.env(),
            cwd=self.repo,
        )

    def pre(self, tool, tool_input, session="s1"):
        payload = {"session_id": session, "cwd": str(self.repo), "hook_event_name": "PreToolUse", "tool_name": tool, "tool_input": tool_input}
        return self.hook("pre-tool", payload)

    def patch(self, *body, session="s1"):
        text = "*** Begin Patch\n" + "\n".join(body) + "\n*** End Patch\n"
        return self.pre("apply_patch", {"command": text}, session=session)

    def bash(self, command, session="s1"):
        return self.pre("Bash", {"command": command}, session=session)

    def stop(self, session="s1", turn="t1", active=False):
        payload = {"session_id": session, "turn_id": turn, "cwd": str(self.repo), "hook_event_name": "Stop", "stop_hook_active": active}
        return self.hook("stop", payload)

    def session_start(self, session="s1"):
        return self.hook("session-start", {"session_id": session, "cwd": str(self.repo), "hook_event_name": "SessionStart", "source": "startup"})


class PatchParsingTest(unittest.TestCase):
    def test_parse_operations_and_added_lines(self):
        text = (
            "*** Begin Patch\n*** Update File: a.py\n*** Move to: b/a.py\n@@\n-x\n+y\n"
            "*** Add File: c.md\n+hi\n+there\n*** Delete File: d.py\n*** End Patch\n"
        )
        self.assertEqual(
            guard.parse_patch(text),
            [("update", "a.py", ""), ("move", "b/a.py", "y"), ("add", "c.md", "hi\nthere"), ("delete", "d.py", "")],
        )

    def test_glob_semantics(self):
        self.assertTrue(guard.glob_match("**/README.md", "README.md"))
        self.assertTrue(guard.glob_match("**/README.md", "a/b/README.md"))
        self.assertTrue(guard.glob_match("docs/standards/**", "docs/standards/x/y.md"))
        self.assertFalse(guard.glob_match("docs/*.md", "docs/a/b.md"))

    def test_command_segments_unwrap_shell_and_assignments(self):
        segments = guard.command_segments('cd app && FOO=1 make check; bash -lc "make task-start"')
        self.assertIn("make check", segments)
        self.assertIn("make task-start", segments)


class PlacementTest(GuardTestCase):
    def test_new_forbidden_dir_denied(self):
        result = self.patch("*** Add File: app/core/utils/x.py", "+X = 1")
        self.assertEqual(result.returncode, 2)
        self.assertIn("app/core/utils/", result.stderr)
        self.assertIn("按模块职责放置", result.stderr)

    def test_existing_forbidden_dir_allowed(self):
        result = self.patch("*** Add File: app/legacy/utils/y.py", "+Y = 1")
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_move_target_checked(self):
        result = self.patch("*** Update File: app/core/service.py", "*** Move to: app/core/helpers/service.py", "@@", "-VALUE = 1", "+VALUE = 2")
        self.assertEqual(result.returncode, 2)
        self.assertIn("helpers", result.stderr)

    def test_new_top_level_dir_denied(self):
        result = self.patch("*** Add File: newtop/x.py", "+X = 1")
        self.assertEqual(result.returncode, 2)
        self.assertIn("顶层目录", result.stderr)

    def test_doc_outside_allowed_locations_denied(self):
        result = self.patch("*** Add File: app/core/设计说明.md", "+# 说明")
        self.assertEqual(result.returncode, 2)
        self.assertIn("业务文档写入需求仓库", result.stderr)

    def test_doc_in_allowed_locations(self):
        self.assertEqual(self.patch("*** Add File: docs/standards/新规范.md", "+# 新").returncode, 0)
        self.assertEqual(self.patch("*** Add File: app/core/README.md", "+# 说明").returncode, 0)

    def test_update_existing_doc_allowed(self):
        result = self.patch("*** Update File: notes/README.md", "@@", "+- 补充")
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_new_topic_requires_index(self):
        denied = self.patch("*** Add File: notes/验证/新主题/记录.md", "+# 记录")
        self.assertEqual(denied.returncode, 2)
        self.assertIn("notes/README.md", denied.stderr)
        allowed = self.patch("*** Update File: notes/README.md", "@@", "+- 新主题", "*** Add File: notes/验证/新主题/记录.md", "+# 记录")
        self.assertEqual(allowed.returncode, 0, allowed.stderr)
        existing = self.patch("*** Add File: notes/验证/已有主题/补充.md", "+# 补充")
        self.assertEqual(existing.returncode, 0, existing.stderr)

    def test_new_file_name_requires_cjk(self):
        denied = self.patch("*** Add File: notes/验证/已有主题/notes.md", "+x")
        self.assertEqual(denied.returncode, 2)
        self.assertIn("中文", denied.stderr)
        self.assertEqual(self.patch("*** Add File: notes/验证/已有主题/README.md", "+x").returncode, 0)

    def test_all_problems_reported_together(self):
        result = self.patch("*** Add File: app/core/utils/x.py", "+X = 1", "*** Add File: app/core/说明.md", "+x")
        self.assertEqual(result.returncode, 2)
        self.assertIn("1. ", result.stderr)
        self.assertIn("2. ", result.stderr)

    def test_patch_through_bash_heredoc_checked(self):
        command = "apply_patch <<'EOF'\n*** Begin Patch\n*** Add File: app/core/utils/z.py\n+Z = 1\n*** End Patch\nEOF"
        self.assertEqual(self.bash(command).returncode, 2)

    def test_claude_code_payloads(self):
        denied = self.pre("Write", {"file_path": str(self.repo / "app/core/utils/w.py"), "content": "W = 1\n"})
        self.assertEqual(denied.returncode, 2)
        allowed = self.pre("Edit", {"file_path": str(self.repo / "app/core/service.py"), "old_string": "1", "new_string": "2"})
        self.assertEqual(allowed.returncode, 0, allowed.stderr)

    def test_outside_repository_ignored(self):
        outside = Path(self.temp.name).resolve() / "outside" / "utils" / "x.py"
        result = self.pre("Write", {"file_path": str(outside), "content": "x"})
        self.assertEqual(result.returncode, 0, result.stderr)


class AreaGateTest(GuardTestCase):
    def test_gate_denies_once_per_session(self):
        first = self.patch("*** Update File: backend/main.py", "@@", "+print('x')")
        self.assertEqual(first.returncode, 2)
        self.assertIn("后端区域卡", first.stderr)
        self.assertIn("重新提交同一补丁", first.stderr)
        again = self.patch("*** Update File: backend/main.py", "@@", "+print('x')")
        self.assertEqual(again.returncode, 0, again.stderr)
        other = self.patch("*** Update File: backend/main.py", "@@", "+print('x')", session="s2")
        self.assertEqual(other.returncode, 2)

    def test_gate_skipped_without_session(self):
        result = self.patch("*** Update File: backend/main.py", "@@", "+print('x')", session="")
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_context_mode_adds_context_without_blocking(self):
        policy = base_policy()
        policy["area_gates"] = [{"prefix": "backend/", "card": "backend/AGENTS.md", "mode": "context"}]
        self.write_policy(policy)
        result = self.patch("*** Update File: backend/main.py", "@@", "+print('x')")
        self.assertEqual(result.returncode, 0, result.stderr)
        output = json.loads(result.stdout)
        self.assertEqual(output["hookSpecificOutput"]["hookEventName"], "PreToolUse")
        self.assertIn("后端区域卡", output["hookSpecificOutput"]["additionalContext"])


class CommandTest(GuardTestCase):
    def assertDenied(self, command):
        result = self.bash(command)
        self.assertEqual(result.returncode, 2, f"{command!r} 应被拒绝")
        return result

    def assertAllowed(self, command):
        result = self.bash(command)
        self.assertEqual(result.returncode, 0, f"{command!r} 应放行：{result.stderr}")

    def test_heavy_commands_denied(self):
        result = self.assertDenied("make task-start")
        self.assertIn("PR CI", result.stderr)
        self.assertIn("heavy", result.stderr)
        for command in ("make check", "cd app && make test-backend", "FOO=1 make check", 'bash -lc "make task-start"'):
            self.assertDenied(command)

    def test_similar_light_commands_allowed(self):
        for command in ("make check-fast", "make check-architecture", 'git commit -m "运行 make check 之前"', "rg 'make check' docs"):
            self.assertAllowed(command)

    def test_heavy_wrapper_allowed(self):
        self.assertAllowed("python3 /x/scripts/agent_guard.py heavy -- make task-start")
        self.assertAllowed('python3 "$HOME/.agents/skills/coder-assistant/scripts/agent_guard.py" heavy -- "make check && make task-start"')

    def test_deny_commands(self):
        self.assertIn("禁止跳过钩子", self.assertDenied("git commit --no-verify -m x").stderr)
        self.assertIn("禁止强推", self.assertDenied("git push --force origin feat/x").stderr)
        self.assertDenied("git push -f")
        self.assertAllowed("git push origin feat/x")
        self.assertAllowed("git push -u origin feat/x")


class FailOpenTest(GuardTestCase):
    def test_no_policy_allows_everything(self):
        (self.repo / ".codex" / "agent-policy.json").unlink()
        result = self.patch("*** Add File: app/core/utils/x.py", "+X = 1")
        self.assertEqual((result.returncode, result.stdout, result.stderr), (0, "", ""))

    def test_invalid_policy_fails_open(self):
        (self.repo / ".codex" / "agent-policy.json").write_text("{", encoding="utf-8")
        result = self.patch("*** Add File: app/core/utils/x.py", "+X = 1")
        self.assertEqual(result.returncode, 0)
        self.assertIn("策略无效", result.stderr)
        card = self.session_start()
        self.assertIn("护栏策略无效", card.stdout)

    def test_invalid_stdin_fails_open(self):
        result = self.hook("pre-tool", raw="not json")
        self.assertEqual(result.returncode, 0)
        self.assertIn("内部错误", result.stderr)

    def test_check_policy_reports_missing_card(self):
        policy = base_policy()
        policy["area_gates"] = [{"prefix": "frontend/", "card": "frontend/AGENTS.md"}]
        self.write_policy(policy)
        result = subprocess.run([sys.executable, str(SCRIPT), "check-policy", str(self.repo)], capture_output=True, text=True, env=self.env())
        self.assertEqual(result.returncode, 1)
        self.assertIn("区域卡不存在", result.stdout)


class StopTest(GuardTestCase):
    def test_no_changes_since_session_start_skips_checks(self):
        (self.repo / "bad.txt").write_text("x", encoding="utf-8")
        self.session_start()
        self.assertEqual(self.stop().stdout, "")

    def test_failing_check_blocks_once_then_guards_loop(self):
        self.session_start()
        (self.repo / "bad.txt").write_text("x", encoding="utf-8")
        first = self.stop()
        decision = json.loads(first.stdout)
        self.assertEqual(decision["decision"], "block")
        self.assertIn("发现违规文件", decision["reason"])
        self.assertIn("lint", decision["reason"])
        self.assertEqual(self.stop(active=True).stdout, "")

    def test_fix_passes_and_is_remembered(self):
        self.session_start()
        (self.repo / "bad.txt").write_text("x", encoding="utf-8")
        self.assertIn("block", self.stop().stdout)
        (self.repo / "bad.txt").unlink()
        (self.repo / "app/core/service.py").write_text("VALUE = 2\n", encoding="utf-8")
        self.assertEqual(self.stop(active=True).stdout, "")
        self.assertEqual(self.stop(turn="t2").stdout, "")

    def test_block_count_capped_per_turn(self):
        self.session_start()
        for name in ("bad1.txt", "bad2.txt"):
            (self.repo / name).write_text("x", encoding="utf-8")
            self.assertIn("block", self.stop(active=name != "bad1.txt").stdout)
        (self.repo / "bad3.txt").write_text("x", encoding="utf-8")
        self.assertEqual(self.stop(active=True).stdout, "")

    def test_check_timeout_does_not_block(self):
        policy = base_policy()
        policy["stop_checks"] = [{"name": "slow", "argv": [sys.executable, "-c", "import time; time.sleep(5)"], "timeout": 0.5}]
        self.write_policy(policy)
        self.session_start()
        (self.repo / "app/core/service.py").write_text("VALUE = 3\n", encoding="utf-8")
        result = self.stop()
        self.assertEqual(result.stdout, "")
        self.assertIn("未运行", result.stderr)


class SessionStartTest(GuardTestCase):
    def test_session_card(self):
        card = self.session_start().stdout
        self.assertIn("会话卡", card)
        self.assertIn("分支 main", card)
        self.assertIn("本机重任务锁：空闲", card)
        self.assertIn("需求仓库：未找到", card)
        self.assertIn("$coder-assistant", card)

    def test_silent_without_policy(self):
        (self.repo / ".codex" / "agent-policy.json").unlink()
        result = self.session_start()
        self.assertEqual((result.returncode, result.stdout), (0, ""))

    def test_worktree_points_to_main_checkout(self):
        worktree = Path(self.temp.name).resolve() / "wt"
        self.git("worktree", "add", "-q", "-b", "feat/x", str(worktree))
        payload = {"session_id": "w", "cwd": str(worktree), "hook_event_name": "SessionStart", "source": "startup"}
        card = self.hook("session-start", payload).stdout
        self.assertIn("分支 feat/x", card)
        self.assertIn(f"主检出：{self.repo}", card)


class HeavyTest(GuardTestCase):
    def heavy(self, *command):
        return subprocess.Popen(
            [sys.executable, str(SCRIPT), "heavy", "--", *command],
            env=self.env(),
            cwd=self.repo,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )

    def test_exit_code_propagates(self):
        proc = self.heavy(sys.executable, "-c", "import sys; sys.exit(3)")
        proc.communicate(timeout=30)
        self.assertEqual(proc.returncode, 3)

    def test_runs_serialize_and_report_queue(self):
        log = Path(self.temp.name).resolve() / "intervals.txt"
        snippet = (
            "import sys, time; start = time.time(); time.sleep(0.6); "
            f"open({str(log)!r}, 'a').write(f'{{start}} {{time.time()}}\\n')"
        )
        first = self.heavy(sys.executable, "-c", snippet)
        time.sleep(0.2)
        busy = self.session_start().stdout
        second = self.heavy(sys.executable, "-c", snippet)
        _, first_err = first.communicate(timeout=30)
        _, second_err = second.communicate(timeout=30)
        self.assertIn("本机重任务锁：占用中", busy)
        self.assertIn("排队中", second_err)
        intervals = sorted(tuple(map(float, line.split())) for line in log.read_text().splitlines())
        self.assertEqual(len(intervals), 2)
        self.assertLessEqual(intervals[0][1], intervals[1][0])


if __name__ == "__main__":
    unittest.main()
