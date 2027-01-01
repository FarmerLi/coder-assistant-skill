---
name: coder-assistant
description: 负责研发 Issue 的起草、创建、拆分、执行和验收，以及功能开发、缺陷修复、重构与继续开发。仅整理 Issue 或判断验收时不启动编码流程。其他纯分析、讲解或评审不适用。
---

# 编码助手

主 agent 依据有效需求和项目事实完成编码任务，以本次实际运行的测试和差异判断完成。流程归本技能；工程规范、检查命令、CI 分工和资源参数归项目。

涉及 Issue 时先读 [Issue 规范](references/shared/issue-standard.md)，按原始要求核对场景、开工条件与完成证据。只请求建单、拆分或验收判断时按请求范围交付，不进入编码流程。

## 分级

编码任务开始时定级，在首条进度里写明级别和理由；拿不准时选 M。

| 级别 | 适用 | 做法 |
|---|---|---|
| S | 文档、配置、样式或单点修复，且行为与契约不变 | 直接改，跑项目快速检查，开 PR |
| M（默认） | 普通行为变更或缺陷 | 按下方 M 级流程：定向测试 RED/GREEN，自审，开 PR |
| L | 只在显式父 Issue、多子项或跨仓库时 | 读[父 Issue 执行](references/workflows/parent-issue.md)。采用集中 CI 时，子 PR 默认不跑远端 CI，全部整合后再开主 PR |

- S 和 M 由主 agent 直接实现，不额外派人勘察或实现。独立评审按下文执行。
- 用户只要分析、讲解或评审时，只交付对应结果，不改代码。
- 继续开发或中断恢复：先按[恢复顺序](references/shared/project-context.md#恢复顺序)核实工作区、提交和 PR 状态，再从未完成的步骤继续。

## 禁止

1. 禁止在没有失败测试的情况下改行为代码。
2. 禁止把未运行的检查写成通过；交给 CI 的项写“交 CI”。
3. 禁止顺手重构，禁止升级依赖。
4. 禁止绕过项目边界检查和提交钩子（含 `--no-verify`）；新增例外进项目基线，并在 PR 里写明理由。
5. 禁止新建项目禁止的目录，禁止另做第二套封装。
6. 禁止在本机运行项目交给 CI 的重任务。
7. 禁止在项目约定位置之外新建文档或记录；项目没有约定时写进 PR 或 Issue。
8. 未经授权禁止合并、关闭 Issue、强推。
9. PR 提交后禁止轮询 CI：最多读一次状态，报告后结束本轮。
10. 钩子拒绝或 Stop 阻断时按提示修正；禁止换写法绕过，禁止原样重试。见[护栏](references/shared/guardrails.md)。

## M 级流程

| 步骤 | 产出 |
|---|---|
| 1. 读最小集合 | 仓库指令、任务与验收、直接相关代码和测试；规范只读适用章节，不沿链接递归，不重读已核实且仍有效的内容 |
| 2. 放置与复用决定 | 1～3 行：改哪些位置、为什么放这里、复用或扩展了什么；新建时写明现有能力为何不够 |
| 3. RED | 定向测试因目标断言失败的实际输出；本机不能运行时写明原因并交 CI |
| 4. GREEN | 最小实现；同一测试通过，直接相关回归通过 |
| 5. 快速检查 | 项目声明的快速检查结果；没有声明时用定向测试加相关静态检查 |
| 6. 自审 | 下列 6 项逐条结论，发现问题先修复 |
| 7. PR 交付卡 | 提交、推送、开 PR，并在 PR 说明里填交付卡 |

自审 6 项：

1. 范围：每处改动对应任务或必要支撑，没有顺手重构、依赖升级或无关文件。
2. 放置：新文件和目录在项目约定位置，没有禁止目录或第二套封装。
3. 架构：依赖方向、公开接口、数据与事务符合项目规则，已运行边界检查。
4. 测试：RED 原因有效，断言能抓住目标错误，失败路径检查了副作用。
5. 证据：每个“通过”都能追溯到本次实际运行的命令和结果；未运行的写原因或“交 CI”。
6. 同步：需要同步的文档、接口契约、Seed 或记录已在约定位置更新。

PR 交付卡先用需求方能理解的语言说明已实现与待验的结果，再列目标与关联（Issue 或请求）、级别、改动摘要与放置／复用决定；本机已运行的命令与结果；交 CI 或待验证项及原因；自审结论与处置；风险、未验证影响和后续项。

采用任务平台时按[任务状态](references/workflows/task-progress.md)同步开始、待评审和完成。评审反馈、合并与收尾按[交付规则](references/workflows/delivery-and-closeout.md)。项目约定合并包含常规收尾时，按用户指令一次授权的范围执行，明确保留或暂停优先。主 agent 在合并后继续逐项处理并回读 PR、Issue、看板、主线、进程、工作区和分支。单项受阻时完成其余独立事项，报告保留理由和恢复入口。

## 独立评审

改动涉及以下任一项时，由项目注册的只读 reviewer 或独立验证者在新上下文完成首审，修复确认的问题后再交付：

- 授权或权限；
- 迁移或数据；
- 公共契约；
- 共享包或组件；
- CI 或部署配置；
- 执行隔离。

项目、子 PR 或用户另有评审要求时照办，其余情况自审。复审与发现处置见[代码审查](references/workflows/code-review.md)。

## 资源

从仓库指令或 `.project-context.json` 核实检查入口、CI 分工和预算。未声明时不启动本地应用栈，重任务（全量测试、构建、浏览器、集成）串行或交 CI，结束时停止自己启动的进程。

同一检查先核对[证据有效性](references/workflows/verification.md#证据有效性)，避免重复执行。长输出先看摘要、失败段和定位信息，按需追查原文。委派前核对下表的并发与复用规则。

## 路由

| 场景 | 读取 |
|---|---|
| 实施范围、Issue 执行入口与平台映射 | [执行契约](references/shared/execution-contract.md) |
| 要求、约束、现状分不清 | [输入与证据](references/shared/input-and-evidence.md) |
| 工作区、worktree、Seed | [工作区与输入](references/shared/workspace-and-baseline.md) |
| 恢复、交接、记录写在哪 | [项目上下文](references/shared/project-context.md) |
| 钩子拒绝、Stop 阻断、策略文件 | [护栏](references/shared/guardrails.md) |
| 架构与依赖边界 | [架构遵循](references/workflows/architecture.md) |
| 复用与重复 | [代码复用](references/workflows/reuse.md) |
| 测试设计与 RED/GREEN | [TDD](references/workflows/tdd.md) |
| 选择检查、本机与 CI 分工 | [自动检查](references/workflows/automated-checks.md) |
| 可选检查执行器 | [执行器](references/workflows/check-runner.md) |
| 独立评审与发现处置 | [代码审查](references/workflows/code-review.md) |
| 证据是否有效、完成判断 | [验证与交接](references/workflows/verification.md) |
| 提交、PR、评审反馈、合并收尾 | [交付规则](references/workflows/delivery-and-closeout.md) |
| 任务状态与进度 | [任务状态](references/workflows/task-progress.md) |
| L 级父 Issue | [父 Issue 执行](references/workflows/parent-issue.md) |
| 委派子代理或独立评审 | [子代理协作与并发预算](references/shared/agent-collaboration.md#并发与复用)，只读所选角色的说明 |
