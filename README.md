# 编码助手 Skill

将明确的编码任务转为符合有效要求和项目架构的实现。它以测试驱动开发为核心，先核对输入、复用能力与现有边界，再完成最小实现、相关回归和交付证据；适用于功能开发、缺陷修复、重构和中断后的继续开发。

技能入口为 [SKILL.md](SKILL.md)。技能包自包含，不依赖其他技能、固定任务系统或特定文档模板，也不绑定技术栈、分层方式、测试框架或覆盖率阈值。

## 工作方式

```mermaid
flowchart LR
  I["用户请求与项目材料"] -->|仅处理 Issue| A["按请求建单、拆分或核对验收"]
  I -->|编码| G["定级 S／M／L"]
  G -->|S| Q["直接修改＋快速检查"]
  G -->|M| P["放置与复用说明"]
  P --> T["定向 RED／GREEN"]
  T --> K["快速检查与自审"]
  G -->|L| L["父 Issue 方法：子 PR→父分支→主 PR"]
  Q --> D["交付卡＋PR"]
  K --> D
  L --> D
```

级别判定、禁止项、M 级流程、独立评审触发器和资源规则只在 [SKILL.md](SKILL.md) 维护，本文件不复述。项目可用[护栏钩子](references/shared/guardrails.md)把其中可确定的部分变成写入前拦截和收尾检查。

S／M 级默认由主 agent 完成；子 agent 只在命中评审触发器、L 级或用户要求时加入：

| 角色 | 使用时机 | 主要结果 |
|---|---|---|
| [勘察](references/agents/investigation.md) | 代码陌生、调用链复杂或影响范围不清 | 带位置的架构、复用和测试入口发现 |
| [独立验证](references/agents/independent-verification.md) | 命中[独立评审触发器](SKILL.md#独立评审)或用户要求 | 基于原始要求和当前差异的缺陷判断与验收 |
| [实现（可选）](references/agents/implementation.md) | 同一任务中存在接口清楚、修改范围可分开的独立行为切片 | 完成所分配切片的测试、实现和回归 |

委派使用宿主已有能力；工具不支持时由主 agent 完成，并如实标明独立性限制。

## 适用场景

- 从明确需求起草、创建和拆分 Issue，或核对已有任务是否达到验收条件。
- 根据现有接口、代码和验收要求实现一个新功能。
- 先用回归测试复现缺陷，再定位并修复问题。
- 在保持行为的前提下整理重复逻辑、职责边界或模块结构。
- 在需求、工作区和交接记录已存在时恢复未完成的编码任务。
- 对最终差异执行自动检查、独立审查、相关回归与交付核对。

只要求计划、讨论影响或独立评审时，交付所请求的结果，不因调用本技能自动修改代码。纯需求探索、项目设计、代码讲解和技能维护不自动进入编码流程。

## 使用

技能已被宿主发现时，在目标项目中使用：

```text
$coder-assistant 按这个任务和现有架构实现功能，先写测试，优先复用已有能力。
```

也可以直接限定范围：

```text
用 $coder-assistant 修复这个问题，先建立能复现缺陷的测试，并验证相关回归。
```

```text
继续上次开发，先核对有效需求、工作区变化和最后测试，再从未完成的行为切片继续。
```

```text
只审查当前改动是否符合任务、架构和复用约束，本轮不要修改代码。
```

需要限制范围时，直接写清完成条件、必须兼容的接口、不能改动的边界和希望执行的验证。任务或规则不足时，技能会先查相关材料并补足影响当前实现的关键缺口，不要求先生成完整设计文档。

Issue 创建、拆分、开工和验收以 [Issue 规范](references/shared/issue-standard.md) 为准。执行入口与范围控制见[执行契约](references/shared/execution-contract.md#issue-用途与执行入口)，父 Issue、子 PR 与依赖 PR 见[父 Issue 执行](references/workflows/parent-issue.md)。

## 流程归属与进度

技能维护执行流程和协作约束；代码仓库提供工程规范、平台／运行配置和工具，需求仓库维护业务要求与验收，边界见[内容归属](references/shared/project-context.md#内容归属)。项目引用技能正文，不复制调度、评审或收尾步骤。

状态同步见[任务状态与进度](references/workflows/task-progress.md)，执行者分工见[协作分工](references/shared/agent-collaboration.md)，本机与 CI 的检查分工见[自动检查](references/workflows/automated-checks.md#本机与-ci-分工)。

## 持续开发

任务工作区、输入基线及已有修改按[工作区与输入](references/shared/workspace-and-baseline.md)核实；追问、调整和中断恢复复用原任务工作区。

交付路径、PR 后等待、评审反馈和本地回合并见[提交、整合与收尾](references/workflows/delivery-and-closeout.md)。

持续开发优先复用项目已有的任务、文档和交接位置。与 `project-design` 共用项目根目录的英文隐藏文件 `.project-context.json`，仅保存项目、文档、任务、原型源及设计／开发交接入口，按 [JSON 模板](assets/project-context-template.json) 补本次必需项；字段与双向交接见 [项目上下文](references/shared/project-context.md)。需要保存交接时可使用[开发交接模板](assets/development-handoff-template.md)，落点规则见[项目上下文](references/shared/project-context.md#何时保存)。业务材料写入目标项目，不写入技能包。

## 安装与更新

仓库：[FarmerLi/coder-assistant-skill](https://github.com/FarmerLi/coder-assistant-skill)。技能名称和默认安装目录名均为 `coder-assistant`。

在目标项目中把下面的提示词交给 Agent：

```text
请读取 https://github.com/FarmerLi/coder-assistant-skill 仓库中的《installation.md》，将 coder-assistant 安装到当前项目；已有安装则更新到最新可用版本。优先使用最新正式 Release；若仓库尚无正式 Release，则使用默认分支 main 的最新提交，并明确标为开发版。请完成版本检查、完整包下载、必要的备份替换和安装校验，并报告版本、提交与安装位置。
```

默认安装到目标项目 `.agents/skills/coder-assistant/`，不修改项目 `AGENTS.md`。个人全局、固定 Tag、指定分支或严格完整性检查按实际请求选择。完整流程见[安装与更新](installation.md)。

## 技能包结构

| 位置 | 职责 |
|---|---|
| [SKILL.md](SKILL.md) | 定级、硬约束、M 级流程、评审触发器、资源预算与路由 |
| `references/agents/` | 勘察、独立验证和实现切片的委派职责 |
| `references/shared/` | 输入、执行契约、项目上下文、子代理协作、工作区，以及[护栏](references/shared/guardrails.md)接入与策略格式 |
| `references/workflows/` | 架构、复用、TDD、验证、审查、自动检查、交付、状态同步与[父 Issue 执行](references/workflows/parent-issue.md) |
| `assets/` | 可选交接模板与自动检查配置示例 |
| `scripts/` | 包内引用检查 `check_links.py`、可选自动检查执行器 `run_review_checks.py`、护栏引擎 `agent_guard.py` |
| `tests/` | 行为判据、隔离夹具和验证记录，不作为安装运行依赖 |

公共规则在对应参考文件中维护，入口只保留概要与路由。不要将后续修复逐条叠加到 `SKILL.md`，也不要复制同一规则到多个文件。

## 维护与验证

[Issue 规范](references/shared/issue-standard.md)及正式任务处理全部归本技能。可直接根据用户要求工作，也可接收已有需求、故事与业务验收设计。无需安装其他技能。

维护改动至少检查技能格式、入口元数据、Markdown 引用及受影响行为：

```sh
python3 scripts/check_links.py .
python3 -m unittest discover -s tests -p 'test_*.py' -v
```

`test_*.py` 包含护栏引擎测试 `test_agent_guard.py`，覆盖落点、命令、区域闸门、收尾检查防循环和重任务锁；它不证明宿主已加载或批准钩子。

进一步验证自动检查执行器、样例项目和技能行为：

```sh
python3 -m unittest discover -s tests -p 'test_review_checks.py' -v
python3 -m unittest discover -s tests/fixtures/order_project/tests -v
```

可运行检查与模型行为验证分别记录。脚本检查通过只证明其支持的引用或确定性行为，不代表宿主已发现技能、自动选择正确，也不代表独立审查或真实项目验收已完成。场景与证据边界见[行为验证](tests/behavior-validation.md)。

## 技能文档命名

技能包的当前文档、模板及验证说明使用英文 kebab-case 文件名，标题和正文使用中文；保留 `SKILL.md`、`README.md` 等固定入口与工具约定文件名。文件名反映实际责任，例如交付与收尾包含PR、本地整合和Issue关闭，不再只称回合并；自动检查方法与可选执行器分开维护。改名同步当前引用、安装指南及模板，不保留重复完整正文。

此规则仅适用于技能包，不改变项目说明文件沿项目约定命名的规则。历史验证说明只更新现行导航，日期、基线及结果保留；`tests/验证证据/`是冻结的原始日志、补丁、演练代码、哈希快照与压缩包，保留原历史标识和字节，不用新路径改写旧执行记录。链接测试中的中文样例仍验证Unicode路径支持，不属于当前文档命名。
