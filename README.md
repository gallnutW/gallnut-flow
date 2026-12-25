# Gallnut Flow

**由当前 Agent 驱动的项目工作流与可视化控制台。**

把常用的协作步骤保存为可复用的工作流；向 Agent 描述需求并选定工作流后，按步骤执行、支持人工确认与退回、换会话无缝续接，并可在本机控制台实时查看进度。

- Python `>= 3.10`（零第三方运行时依赖）
- 适用于支持 `fcntl` 的系统（Linux / macOS）
- [MIT License](LICENSE) · 版本 `0.8.0`

## 核心功能

- **状态—事件 DAG 工作流**：用「状态」描述阶段结果、用「事件」描述动作（角色执行 `role` 或人工确认 `human`），支持并行分支、多前置汇合与组合事件。
- **Agent 原生驱动，无需后台调度器**：在项目根目录注入 `AGENTS.md` 并为每个工作流生成执行 Skill，由当前 Agent 会话直接按流程推进、上报进度和提交交接。
- **人工确认与分支退回**：关键环节交由用户决定，退回时自动撤销受影响分支的达成记录、归档旧交接文档并递增轮次重做。
- **文件级进度与跨会话续接**：每个任务独立存放在 `.gnf/Tasks/<任务名>/`，锁定创建时的工作流与角色快照，记录 Markdown 交接与追加式事件日志；关闭会话后可通过 `gnf resume` 恢复断点。
- **本机可视化控制台**：只读监控任务进度与产物、拖拽编辑工作流并实时校验、管理角色与 Skill、只读浏览项目文件，并支持**对话生成或修改工作流**（可识别 `claude`、`codex`、`agy`、`gemini`、`opencode`、`aider`）。
- **项目级 / 全局级共享配置**：默认保存于 `.gnf/Flow/`，也可保存到全局 `~/.config/gnf/Flow/` 跨项目复用，同 ID 时项目配置优先。

## 快速开始

### 1. 安装

在源码仓库根目录执行（需已安装 [`uv`](https://docs.astral.sh/uv/)）：

```bash
uv tool install --reinstall .
```

可选启用 [Tab 自动补全](docs/manual.md#shell-自动补全)。例如在 Bash 中运行 `source <(gnf completion bash)`，输入 `gnf fl` 后按 Tab 即可补全为 `gnf flow`。

### 2. 初始化并打开控制台

切换到**要使用工作流的项目根目录**运行：

```bash
gnf init
```

这会创建 `.gnf/`、更新 `.gitignore` 与 `AGENTS.md`，并在交互终端打开本机控制台 `http://127.0.0.1:4174/`。新项目默认只加载全局配置；可在控制台「工作流」页点击「新建」或「对话生成工作流」创建你的第一套流程。

### 3. 在 Agent 会话中使用

在读取了项目 `AGENTS.md` 的 Agent 会话里直接描述需求：

> 为博客增加按标题和正文搜索的功能。先给出方案，等我确认后再实现，并验证无结果时的提示。

Agent 会先列出可用工作流并询问你选择（也可选「不使用工作流，直接处理」）。确认后自动创建任务、按步骤执行并在人工确认环节等待你的决定。换会话时只需说：

> 请继续「博客文章搜索」任务，先核对已保存的进度和项目文件。

## 说明手册

完整功能说明、配置格式、控制台操作、CLI 命令与安全机制请查阅：

**[→ Gallnut Flow 使用说明手册](docs/manual.md)**

涵盖：
- [核心概念](docs/manual.md#1-核心概念) · [安装、初始化与更新](docs/manual.md#2-安装初始化与更新) · [目录结构与保存范围](docs/manual.md#3-目录结构与保存范围)
- [工作流设计与校验](docs/manual.md#4-工作流设计与校验) · [角色与 Skill 管理](docs/manual.md#5-角色与-skill-管理)
- [任务执行与跨会话续接](docs/manual.md#6-任务执行与跨会话续接) · [本机控制台](docs/manual.md#7-本机控制台)
- [CLI 命令速查](docs/manual.md#8-cli-命令速查) · [环境变量与安全机制](docs/manual.md#9-环境变量与安全机制) · [常见问题](docs/manual.md#10-常见问题)

## 常用命令

| 操作 | 命令 |
| --- | --- |
| 打开本机控制台 | `gnf console`（可加 `--port 4175`） |
| 仅初始化项目 | `gnf init --no-console` |
| 查看工作流 / 任务 | `gnf flow flows` / `gnf flow list` |
| 从 JSON 保存配置 | `gnf flow save (flows \| roles) file.json [--global]` |
| 查看任务断点 | `gnf resume "任务名"` |

> 前台运行控制台时按 `Ctrl+C` 停止。更新源码后，停止旧控制台，在源码仓库重新运行 `uv tool install --reinstall .`，再回到项目运行 `gnf console`。
