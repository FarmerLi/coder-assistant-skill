# 可选的自动检查执行器

## 要点

- 仅在选择包内[执行器](../../scripts/run_review_checks.py)时读取；项目已有命令或 CI 足够时不用。
- 只用 Python 标准库顺序执行已配置命令并保存证据；不调用模型、不安装依赖、不创建宿主钩子。目标项目可以是任何技术栈。
- 退出码 0 只表示已配置的自动检查通过，不代表审查或验收通过。

## 配置

配置只有 `inputs` 与 `checks`：

- `inputs`：项目内非空路径数组，覆盖受审代码、测试、相关规则、配置、依赖锁文件等会改变结论的输入。执行器递归记录内容摘要、权限、目录存在性（含空目录）与文件符号链接目标；不推断依赖，也不追踪外部服务或环境。
- `checks`：非空数组。每项 `id` 为唯一的小写英文标识，`argv` 为参数数组；可设项目内 `cwd`（默认 `.`）、正数 `timeout_seconds`（默认 120）、布尔 `required`（默认 `true`，非必需项只用于项目允许的建议性检查）。

示例（假定项目已用 pnpm 并定义了 `typecheck` 与 `test:ci` 脚本）：

```json
{
  "inputs": ["src", "tests", "package.json", "pnpm-lock.yaml", "tsconfig.json"],
  "checks": [
    {"id": "types", "argv": ["pnpm", "run", "typecheck"]},
    {"id": "regression", "argv": ["pnpm", "run", "test:ci"], "timeout_seconds": 300}
  ]
}
```

[配置资产](../../assets/review-checks-example.json)只用于包内订单夹具的回归演练。命令直接执行、不做 shell 展开（通配符、重定向、管道、环境变量赋值都不解释），需要时复用项目任务脚本。执行器不是权限隔离机制；依赖准备与自动修复在固定输入前完成。

## 运行与结果

```sh
python3 /path/to/coder-assistant/scripts/run_review_checks.py \
  --project /path/to/project \
  --config /path/to/project-checks.json \
  --output /path/to/new-review-run
```

`--output` 必须是尚不存在的新目录（项目内输出会从输入摘要排除）。执行器先校验整份配置，再逐项运行，记录参数、工作目录、UTC 时间、退出码、耗时、合并日志、检查前后输入摘要与配置摘要，写入 `result.json` 并输出同一 JSON；不记录环境变量，配置和报告不得包含凭据。工具链版本、平台和服务状态另行补充。

| 退出码／状态 | 含义 |
|---|---|
| `0`，`passed` | 已配置的检查通过 |
| `0`，`passed_with_warnings` | 必需项通过，建议项失败／不可执行／超时 |
| `1`，`failed` | 至少一项必需检查失败、不可执行或超时 |
| `2`，`configuration_error` | 配置、路径或证据不可用 |
| `3`，`stale` | 检查期间或核实时输入／配置已变化 |

执行器只看退出码，不解析测试收集数或跳过数；仍须核实命令覆盖了预定对象。只运行有界、会退出的命令；超时结束本次命令，POSIX 上同时回收其进程组，其他平台另核查后代进程。

## 输入摘要与旧证据核实

`.git`、`node_modules`、`.venv`、`__pycache__` 与字节码不计入摘要，其余不按技术栈自动排除；输出尽量放在受验目录外。目录符号链接需改为显式选择真实目录；文件链接解析后须在项目内。核实旧结果而不重跑：

```sh
python3 /path/to/coder-assistant/scripts/run_review_checks.py \
  --project /path/to/project \
  --verify /path/to/review-run/result.json
```

核实重算输入与配置摘要，不执行命令；失效或失败结果不会变成通过。当前格式为 `schema_version: 2`，旧格式返回证据错误，须重新运行。它只核对声明的输入，不能验证 TDD 过程、模型审查、人审或未声明的依赖、工具版本与外部系统。CI 可调用同一执行器，按退出码决定作业结果并上传日志与 `result.json`，每轮用新目录。
