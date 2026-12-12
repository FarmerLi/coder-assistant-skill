# 护栏：钩子拒绝与项目策略

## 要点

- 钩子拒绝写入或命令时，补丁或命令没有执行；按提示调整后重新提交。
- 区域卡拒绝每会话每区域只出现一次：核对放置与依赖后重新提交同一补丁，不符合时调整。
- 收尾检查阻断时修正本次改动；确属既有问题或超出本任务时，在交付说明写明原因与证据。
- 禁止改用其他工具、拆分写入、包装命令、修改策略或删除检查来绕过护栏。
- 护栏只拦截可确定的问题，不代替架构判断、评审或 PR CI。

## 收到拒绝时

| 提示 | 处理 |
|---|---|
| 禁止新建某目录或顶层目录 | 按项目放置规则改放到所属模块；确需新目录时先问用户 |
| 新文档不在落点内 | 按提示的落点写入已有主题、交接、Issue 或 PR，不另起文件 |
| 新主题目录未登记 | 先在索引登记主题，或并入已有主题 |
| 新文件名须含中文 | 改用中文文件名 |
| 区域卡（本会话首次修改某区域） | 读卡核对放置、依赖方向和检查命令，再重新提交同一补丁或调整后提交 |
| 本机重任务 | 交给 PR CI；用户明确要求本机调试时，用 `heavy` 包装串行运行 |
| 禁止的命令（跳过钩子、强推等） | 不执行；向用户说明需要的操作，由用户决定 |
| 收尾检查未通过 | 修正后结束；无法在本任务修正时，在交付说明写明并保留检查 |

策略或钩子本身有误时，向用户报告具体规则和误判样例，由用户决定是否修改项目策略；不在任务中自行放宽。

## 引擎与项目策略

引擎是技能包内的 [agent_guard.py](../../scripts/agent_guard.py)，只用 Python 标准库。规则参数由项目维护在仓库根目录的 `.codex/agent-policy.json`；没有该文件时一律放行。路径相对仓库根；写入嵌套的独立仓库时，按该仓库自己的策略判断。

| 字段 | 作用 |
|---|---|
| `session_card` | 会话开始时附加的提示行 |
| `paths` | 会话卡中要定位的路径（名称 → 仓库相对路径）；worktree 中不存在时回退到主检出 |
| `lock_top_level`、`top_level_allow` | 禁止新增顶层目录及例外 |
| `forbidden_dir_names`、`forbidden_dir_scope`、`forbidden_dir_hint` | 禁止新建的目录名、适用路径前缀与改放提示；已有目录不受影响 |
| `new_doc` | 新文档落点：`allow` 为路径 glob 列表，`extensions` 默认 `.md`、`.mdx`，`hint` 给出落点表 |
| `require_cjk_names` | `under` 前缀下的新文件名须含中文，`except` 为文件名 glob 例外 |
| `new_dir_requires_index` | `parent` 下的新主题目录名须已出现在 `index` 文件中，或在同一补丁中写入该文件 |
| `area_gates` | 本会话首次写入 `prefix` 时展示 `card`；`mode` 为 `deny_once`（默认，拒绝一次）或 `context`（只附加上下文） |
| `heavy` | `patterns` 命中的命令段视为本机重任务并拒绝，`hint` 给出交 CI 和包装入口 |
| `deny_commands` | 命中 `pattern` 的命令段直接拒绝，`reason` 为拒绝原因 |
| `stop_checks` | 收尾检查，每项含 `name`、`argv`，可选 `cwd`、`timeout`（默认 120 秒） |

- glob 中 `**/` 匹配零或多级目录，`*` 不跨目录。
- 命令按 `&&`、`||`、`;`、`|`、换行和子命令切成命令段，去掉前置变量赋值及 `sudo`、`env`、`time` 等包装，并展开 `sh -c`；模式自行用 `^` 锚定，避免误伤提交说明中的文字。
- 收尾检查只在工作区相对会话开始、上次通过或上次失败有新变化时运行；同一轮最多阻断两次，检查超时或无法启动时放行并在 stderr 说明。
- `heavy -- <命令>` 用本机全局锁串行运行；排队时输出当前占用者。锁只串行经包装启动的命令，不限制已在运行的应用栈。
- 状态与锁位于 `$TMPDIR/agent-guard`，可用 `AGENT_GUARD_HOME` 覆盖。

维护策略后运行 `python3 <技能目录>/scripts/agent_guard.py check-policy <仓库根>`，确认正则、区域卡与索引文件有效。

## 接入 Codex 钩子

项目在 `.codex/hooks.json` 中调用引擎。以下示例假设技能装在个人全局目录 `~/.agents/skills/coder-assistant`；脚本不存在时直接放行，避免因安装缺失阻断工作。装在项目目录时改为相应路径。

```json
{
  "hooks": {
    "SessionStart": [{"hooks": [{"type": "command", "command": "f=\"$HOME/.agents/skills/coder-assistant/scripts/agent_guard.py\"; [ -f \"$f\" ] || exit 0; exec python3 \"$f\" session-start", "timeout": 15}]}],
    "PreToolUse": [{"matcher": "^(apply_patch|Edit|Write|Bash)$", "hooks": [{"type": "command", "command": "f=\"$HOME/.agents/skills/coder-assistant/scripts/agent_guard.py\"; [ -f \"$f\" ] || exit 0; exec python3 \"$f\" pre-tool", "timeout": 15}]}],
    "Stop": [{"hooks": [{"type": "command", "command": "f=\"$HOME/.agents/skills/coder-assistant/scripts/agent_guard.py\"; [ -f \"$f\" ] || exit 0; exec python3 \"$f\" stop", "timeout": 300}]}]
  }
}
```

- Codex 只在受信任项目中加载项目钩子，且每个钩子需在 `/hooks` 或 Settings > Hooks 中批准；钩子定义改变后需要重新批准。
- 拒绝写入与命令用退出码 2 和 stderr 说明；区域卡的 `context` 模式输出 `additionalContext`；收尾阻断输出 `{"decision": "block", "reason": ...}`。
- Claude Code 的 `Edit`、`Write`、`Bash` 钩子载荷同样可用，接入位置按其设置文件约定。

## 限制

- 钩子是护栏，不是完整的强制边界：宿主托管的工具和部分专用工具不经过钩子，并行钩子互不阻止。
- 落点规则只看路径和名称，不判断内容是否放在正确的层；层次与依赖方向仍由项目的边界检查、自审和评审负责。
- 引擎内部异常、无效策略、缺少 Git 时一律放行，并在会话卡或 stderr 告警。
