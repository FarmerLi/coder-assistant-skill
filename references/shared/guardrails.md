# 护栏：钩子拒绝与项目策略

## 要点

- 护栏是项目可选接入的确定性检查：宿主钩子调用 [`scripts/agent_guard.py`](../../scripts/agent_guard.py)，按项目的 `.codex/agent-policy.json` 拦截放错位置的写入、本机重任务和危险 Git 命令，并在结束前运行快速检查。
- 收到拒绝或 Stop 阻断：读理由，按提示修正后再提交；禁止换工具、换写法或拆分写入来绕过，禁止原样重试。
- 区域闸门的首次拒绝附带区域规则：读完并核对后，重新提交同一改动即可。
- 认为规则误拦时，停止该操作，向用户说明理由与证据；禁止自行修改策略、钩子或检查。
- 没有策略文件或护栏内部出错时全部放行；“没被拦”不等于符合规则。

## 收到拒绝时

| 拒绝类型 | 处理 |
|---|---|
| 禁止目录、文档落点、中文文件名、目录索引 | 按理由和提示换到约定位置，或先在索引登记再建目录 |
| 区域闸门 | 阅读附带的区域规则，确认放置、依赖和检查方式后重新提交同一改动 |
| 本机重任务 | 交给 PR CI，交付卡写“交 CI”；用户明确要求本机调试时，改用策略给出的串行包装 |
| `--no-verify`、强推 | 去掉该参数；确需强推时先取得用户授权，由用户执行 |
| Stop 收尾检查失败 | 按输出修正本次改动后再结束；确属既有问题或超出本任务范围时，在交付说明写明证据，不删改检查 |

## 接入

项目在 `.codex/hooks.json` 注册三个事件（Claude Code 可在 `.claude/settings.json` 用同样的命令）：

```json
{
  "hooks": {
    "SessionStart": [{"hooks": [{"type": "command", "command": "python3 \"$HOME/.agents/skills/coder-assistant/scripts/agent_guard.py\" session-start || true"}]}],
    "PreToolUse": [{"matcher": "^(apply_patch|Bash|Edit|Write|MultiEdit|NotebookEdit)$", "hooks": [{"type": "command", "command": "python3 \"$HOME/.agents/skills/coder-assistant/scripts/agent_guard.py\" pre-tool || true"}]}],
    "Stop": [{"hooks": [{"type": "command", "command": "python3 \"$HOME/.agents/skills/coder-assistant/scripts/agent_guard.py\" stop || true", "timeout": 300}]}]
  }
}
```

- 命令末尾保留 `|| true`：引擎文件缺失或解释器无法启动时，`python3` 以退出码 2 结束，Codex 与 Claude Code 都把 PreToolUse／Stop 的退出码 2 当作阻断，会拦下所有工具调用。引擎自身总以退出码 0 结束，这个后缀不影响正常拒绝。
- Codex 只运行已审核并信任的项目钩子（`/hooks` 或应用设置），项目本身也要受信任；钩子定义变化后需要重新审核。
- Stop 的 `timeout` 不小于“检查项数 × 120 秒”加余量。
- 重任务包装：`python3 "$HOME/.agents/skills/coder-assistant/scripts/agent_guard.py" heavy -- <命令>`。

## 策略字段

`.codex/agent-policy.json` 放在会话 cwd 所在仓库的 git 根目录（worktree 用自己检出的那份）。文件落点按这个根目录的相对路径匹配，也适用于其中的独立仓库；缺省的键表示该规则不启用；未知键和类型不符的键或单项被忽略并在会话开始时提示；以 `_` 或 `$` 开头的键视为注释。

| 字段 | 类型 | 作用 |
|---|---|---|
| `version` | 整数 | 固定为 `1` |
| `session_notes` | 字符串数组 | 会话开始时原样输出的提示行 |
| `requirements_repo` | 路径字符串 | 会话开始时输出独立需求仓库的实际根目录。相对路径先从当前 worktree 查找，再查主检出。也支持绝对路径。找不到时列出检查过的路径 |
| `allowed_top_level_dirs` | 目录名数组 | 只允许在名单内的顶层目录新增或移入文件，即使未列出的目录已存在。空数组只允许在仓库根目录新增文件。已有文件的修改不受此规则影响 |
| `forbidden_dir_names` | 字符串数组 | 新文件路径中任一目录段等于其中的名字时拒绝 |
| `new_doc_allow` | glob 数组 | 新建 `*.md` 不匹配任一 glob 时拒绝；`**/` 匹配零或多级目录，`*` 不跨目录 |
| `doc_placement_hint` | 字符串 | 文档落点拒绝时附带的提示 |
| `area_gates` | `[{prefix, card}]` | 本会话首次写入 `prefix` 下的文件时拒绝一次，理由为 `card` 文件全文 |
| `new_dir_requires_index` | `[{under, index}]` | 在 `under` 下新建直接子目录，而 `index` 文件（含同一补丁的新增行）没有出现该目录名时拒绝 |
| `require_cjk_name` | `[{under, except}]` | `under` 下的新文件名不含中文且不匹配 `except`（文件名 glob，可省略）时拒绝 |
| `heavy_patterns` | 正则数组 | Bash 命令段（不含引号内文本和 heredoc 正文）命中、且该段不以 `heavy_wrapper` 开头时拒绝；`sh -c` 等内联脚本拆开逐段检查 |
| `heavy_wrapper` | 字符串 | 串行包装前缀；比较前展开 `$HOME` 与 `~`、去掉引号 |
| `closeout_checks` | argv 数组的数组 | 每次 Stop 追加当前会话 ID 作为末尾参数并运行项目只读检查，工作区未变也运行。仅检查本会话已进入收尾且尚可执行的事项，缺少会话 ID 时跳过。沿用 Stop 防循环限制，禁止在 Hook 内删除资源 |
| `stop_checks` | argv 数组的数组 | 结束前依次运行的快速检查，每项超时 120 秒 |

示例：

```json
{
  "version": 1,
  "session_notes": ["运行验证交给 PR CI；本机只跑定向测试与快速检查。"],
  "requirements_repo": "requirement-document",
  "allowed_top_level_dirs": [".codex", "backend", "docs", "requirement-document"],
  "forbidden_dir_names": ["utils", "helpers"],
  "new_doc_allow": ["docs/**/*.md", "**/README.md", "**/AGENTS.md"],
  "doc_placement_hint": "说明文档放在 docs/ 对应主题下；过程记录写进 PR。",
  "area_gates": [{"prefix": "backend/", "card": "backend/AGENTS.md"}],
  "new_dir_requires_index": [{"under": "docs/", "index": "docs/README.md"}],
  "require_cjk_name": [{"under": "docs/", "except": ["README.md", "AGENTS.md"]}],
  "heavy_patterns": ["\\bmake\\s+(test|e2e|build)\\b", "\\bdocker\\s+compose\\s+up\\b"],
  "heavy_wrapper": "python3 \"$HOME/.agents/skills/coder-assistant/scripts/agent_guard.py\" heavy --",
  "stop_checks": [["make", "lint"]]
}
```

## 引擎行为

- 写入检查覆盖 Codex 的 `apply_patch`（解析 `*** Add File`、`Update File`、`Delete File`、`Move to`）、Claude Code 的 `Edit`／`Write`／`MultiEdit`／`NotebookEdit`，以及 Bash 中内嵌的补丁。落点类规则只检查新建的文件；区域闸门对新建、修改和删除都生效。
- 内置命令规则（策略存在即生效）：拒绝带 `--no-verify`（含 `git commit -n`）的提交或推送；拒绝带 `--force`、`-f`、`--force-with-lease` 或 `+refspec` 的推送。
- Stop：工作区指纹（HEAD、状态、差异与未跟踪文件）与上次检查或会话开始时相同就跳过 `stop_checks`。适用的快速检查通过后运行 `closeout_checks`，前一项失败时当次短路。检查失败时阻断并附输出前 40 行。已处于 Stop 续跑（`stop_hook_active`）且失败与上次相同，或续跑中连续阻断达 3 次时放行，防止死循环。
- `heavy`：用全局锁 `~/.cache/agent-guard/heavy.lock` 串行运行，排队时打印锁的持有者，返回命令的退出码。会话状态保存在 `$TMPDIR/agent-guard/<session_id>/`。
- 输出协议：拒绝工具调用用 `hookSpecificOutput.permissionDecision: "deny"`，Stop 阻断用 `{"decision": "block", "reason": …}`，会话信息用 `additionalContext`；Codex 与 Claude Code 通用。
- 护栏只拦截能确定识别的情形，不是完整的权限边界。规则本身仍以本技能和项目规范为准。
