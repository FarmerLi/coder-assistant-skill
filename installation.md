# coder-assistant 安装与更新指引

## 默认方式：把提示词交给 Agent

在目标项目中打开 Agent，发送：

```text
请读取 https://github.com/FarmerLi/coder-assistant-skill 仓库中的《installation.md》，将 coder-assistant 安装到当前项目；已有安装则更新到最新可用版本。优先使用最新正式 Release；若仓库尚无正式 Release，则使用默认分支 main 的最新提交，并明确标为开发版。请完成版本检查、完整包下载、必要的备份替换和安装校验，并报告版本、提交与安装位置。
```

默认安装到目标项目的 `.agents/skills/coder-assistant/`。个人全局安装时补充“安装到个人全局目录”；固定版本时补充“使用 Tag vX.Y.Z”；开发期间可明确指定分支或提交；修复同一版本的安装时可要求“强制重装，保留旧目录备份”。

用户已明确要求安装或更新即可执行，除目标项目无法确定或存在实际路径冲突外，无需再次确认常规选择。安装不要求修改项目 `AGENTS.md`，也不自动提交、推送项目文件或发布新版本。

## 分发与版本约定

采用 **版本 Tag + GitHub Release + GitHub 自动生成的源码 ZIP**。本技能由 Markdown、模板和标准库脚本组成，无需编译或手工制作安装包。

| 对象 | 用途 |
|---|---|
| Tag，如 `vX.Y.Z` | 标识可分发版本，便于固定安装和回退 |
| Release | 提供发布说明及“最新正式版”入口；单独推送 Tag 不等于创建 Release |
| 提交 SHA | 固定下载的源码内容，记录本次安装的实际来源 |
| 文件或压缩包哈希 | 按需用于完整性诊断，不作为默认版本判断机制 |

默认安装 GitHub 标记的最新正式 Release，排除草稿和预发布。Release 的 Tag 应解析为完整提交 SHA，再下载该提交的归档。已发布 Tag 不移动，修订内容发布新版本。

仓库尚无正式 Release 时，若用户确认或提示词已允许开发版，则使用默认分支 `main` 的最新提交；报告中必须写明“开发版，非正式 Release”。用户要求正式版时，说明当前没有正式发布版本并停止版本选择，不把默认分支冒充正式版。

GitHub 自动源码归档的压缩字节可能变化，不把 ZIP 的 SHA-256 当作长期版本标识。参见 [GitHub Release 说明](https://docs.github.com/en/repositories/releasing-projects-on-github/about-releases)及[源码归档稳定性](https://docs.github.com/en/repositories/working-with-files/using-files/downloading-source-code-archives#stability-of-source-code-archives)。

## Agent 执行流程

### 1. 定位安装目录

- 来源仓库：`https://github.com/FarmerLi/coder-assistant-skill`。
- 技能名称及目录名：`coder-assistant`。
- 默认目录：**目标项目根目录**的 `.agents/skills/coder-assistant/`。
- 个人全局目录：`~/.agents/skills/coder-assistant/`。
- 其他宿主或自定义目录：按用户要求选择。

确定目标的绝对路径。目标不存在时按首次安装处理，已有安装时按更新处理。读取已有 `.coder-assistant-install.json` 和 `SKILL.md`；安装记录缺失时，只有确认目录属于本技能后才接管。

目标为符号链接、包含 `.git` 文件或目录、夹带其他技能内容，或明显属于其他项目时，保留现状并报告路径冲突。不要把旧克隆、子模块或未知目录自动迁移为安装目标。

### 2. 选择并固定版本

| 用户要求 | 查询方式 |
|---|---|
| 未指定版本／最新正式版 | 查询 `https://api.github.com/repos/FarmerLi/coder-assistant-skill/releases/latest`，取得 `tag_name` |
| 仓库无正式 Release 且允许开发版 | 查询仓库 API 的 `default_branch`，默认应为 `main` |
| 指定 Tag | 使用用户给定 Tag，无需先创建 Release |
| 指定分支或提交 | 使用指定 ref。开发版未给分支时先查询默认分支 |

查询 `https://api.github.com/repos/FarmerLi/coder-assistant-skill/commits/<ref>`，取得完整提交 SHA。ref 作为 URL 路径参数编码，特别注意分支名中的 `/`。只提取所需元数据，不逐个读取提交中的文件差异；不将 Release 的 `target_commitish` 直接当作实际提交 SHA。

Release 接口返回 404 可判断为没有最新正式 Release；网络失败、权限不足或限流不能解释为“没有新版本”。同一 Tag 的提交 SHA 与旧记录不同时，报告 Tag 被移动，不自动替换。

核对已有记录的仓库、技能名和提交 SHA：**同一提交、基本结构检查通过且未要求强制重装时，直接报告无需更新**，不下载归档或计算逐文件哈希。这只说明安装记录指向同一版本，不能宣称本地文件未经修改。

### 3. 下载完整包并暂存

1. 通过 HTTPS 下载 `https://api.github.com/repos/FarmerLi/coder-assistant-skill/zipball/<完整提交SHA>`，跟随归档重定向。先固定 SHA 再下载，避免分支或 Tag 在查询与下载之间变化。
2. 在临时目录接收归档，检查 HTTP 状态并用现有归档工具完成解压及完整性检查。拒绝错误响应、损坏归档、绝对路径、越界 `..`、符号链接等非常规条目。
3. 在目标所在文件系统、技能发现目录之外准备暂存目录。去掉归档最外层包装目录，将内部全部内容放入暂存目录，保留归档中的相对路径和文件名。不要只下载 `SKILL.md`，也不要额外嵌套一层仓库名。
4. 按“安装校验”检查暂存内容，写入本次安装记录。下载或检查失败时保留旧安装。

使用环境已有工具即可，不要求新的包管理器。安装目录是普通文件目录，不使用 `git clone`、`git submodule` 或嵌套 Git 仓库。

### 4. 备份并完整替换

首次安装时，移动前再次确认目标不存在或仍为空，再将暂存目录移到目标位置。更新或重装时，先将**整个旧目录**移动到唯一备份位置，再将暂存目录移到原位置。默认备份位置：

- 项目安装：`<项目根目录>/.agents/skill-backups/coder-assistant/<时间戳-唯一后缀>/`。
- 个人全局安装：`~/.agents/skill-backups/coder-assistant/<时间戳-唯一后缀>/`。
- 自定义安装：选择同一文件系统、技能发现目录之外的位置。

完整替换可以清除上游已删除的旧文件；备份包含原安装记录、本地修改和额外文件，无需先识别每个文件是否改动。本地定制默认留在备份中，不自动合并；用户已要求保留特定定制时，单独处理并说明差异。

在最终位置再次执行基本检查。替换或检查失败时，将本次新目录移出安装位置，恢复旧目录；恢复也失败时报告实际目录和备份位置，保留排查材料。只清理本次创建且不再需要的临时文件，不删除历史备份，不改动项目业务文件、开发交接或 `AGENTS.md`。

## 安装记录

安装根目录的 `.coder-assistant-install.json` 保存实际来源：

| 字段 | 内容 |
|---|---|
| `schema_version` | `1` |
| `skill_name` | `coder-assistant` |
| `repository` | `https://github.com/FarmerLi/coder-assistant-skill` |
| `channel` | `release`、`tag`、`source` 或 `commit`，对应实际选择方式 |
| `requested_ref` | 实际选用的 Tag、分支或提交 |
| `release_tag` | Release 或指定 Tag 名称；分支／提交安装时为 `null` |
| `commit_sha` | 本次归档对应的完整提交 SHA |
| `installed_at` | 包含时区的 ISO 8601 安装或更新时间 |

不要使用占位值，也不要在安装记录中保存凭据。安装记录用于版本追溯，不是技能运行依赖。

## 安装校验

本版本安装时，确认暂存目录和安装目录中的 [Issue 规范](references/shared/issue-standard.md) 可读。

默认校验聚焦“包可安装、入口可读、来源可追溯”：

- 暂存目录和最终位置直接包含可读取的 `SKILL.md`，front matter 中 `name` 为 `coder-assistant`。
- `references/`、`assets/`、`scripts/`、`tests/` 和 `agents/openai.yaml` 存在；关键入口 [SKILL.md](SKILL.md)、[开发交接模板](assets/development-handoff-template.md)与[行为验证](tests/behavior-validation.md)可读取。
- 没有 `.git`、子模块或额外仓库包装层。
- 安装记录与本次实际选择的版本、ref 和提交一致。
- 有实际下载时，归档解压及完整性检查通过；最终目录由已校验的暂存目录整体移动得到。

环境具备 Python 3 时，可进一步运行包内检查：

```sh
python3 <安装目录>/scripts/check_links.py <安装目录>
python3 -m unittest discover -s <安装目录>/tests -p 'test_*.py' -v
```

默认不逐文件比对 SHA-256，也不在每次安装时重复审查全部 Markdown 引用和行为场景。完整引用检查及相关行为验证由维护者在发布前执行；基本结构检查通过不代表所有内容均未被修改。

用户要求检测本地修改、排查缺失文件或严格审计时，再下载安装记录对应提交的干净归档，用工具一次性比较目录与内容，汇总新增、缺失和修改。不要逐文件发起工具调用或展示整张哈希表。

宿主支持列举技能时，确认是否已发现 `coder-assistant`；不支持时报告“宿主发现状态未验证”。文件安装成功与宿主发现分开报告，不自动中断会话或声称自然语言触发已验证。

## 护栏钩子

技能包含护栏引擎 `scripts/agent_guard.py`。安装或更新技能不创建、不修改项目的 `.codex/hooks.json` 与 `.codex/agent-policy.json`；项目按[护栏](references/shared/guardrails.md)自行接入并在宿主中批准钩子。项目钩子按个人全局路径调用引擎时，确认该路径指向本次安装的版本。

## 维护者发布方式

当前采用手动决定发布版本、GitHub 自动提供归档的方式：

1. 在源码仓库完成技能格式、包内引用、维护脚本测试及本次变更相关的行为验证，然后提交有效源码。
2. 为选定提交创建 `vX.Y.Z` 形式的版本 Tag 并推送。指定版本安装只需要 Tag；不要复用或移动已发布的版本 Tag。
3. 基于该 Tag 创建正式 GitHub Release，填写发布说明，并在适用时设为最新正式版。默认正式版安装入口此时才完整可用，无需额外上传 ZIP。

发布前至少执行：

```sh
python3 scripts/check_links.py .
python3 -m unittest discover -s tests -p 'test_*.py' -v
python3 -m unittest discover -s tests/fixtures/order_project/tests -v
```

需要自动化时，可采用“推送版本 Tag → GitHub Actions 校验 → 创建 Release”的流程；需要定制包时再加入打包和整包校验和生成。发布由明确的版本 Tag 触发，不绑在每次提交上。安装或更新请求不授权 Agent 创建 Tag 或发布 Release。

## 完成后的报告

简短报告：首次安装、更新、重装或无需更新；安装绝对路径；Tag（如有）、ref 与提交 SHA；使用的是正式 Release 还是开发版；基本检查及宿主发现结果；本地修改是否实际检查；备份位置。失败时说明旧版本是否保留或恢复。

成功后给出调用示例：

```text
$coder-assistant 按当前任务和现有架构完成实现，先写测试，优先复用已有能力。
```

宿主尚未发现技能时，给出包含实际绝对路径的读取 `SKILL.md` 提示词，不使用占位路径，也不自行开始项目编码。
