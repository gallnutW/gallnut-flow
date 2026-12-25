# Gallnut Flow 使用说明手册

本文档覆盖 Gallnut Flow 当前版本（`0.8.0`）的全部功能、配置格式、控制台操作、CLI 命令及安全机制。快速上手请先阅读 [README](../README.md)。

## 目录

1. [核心概念](#1-核心概念)
2. [安装、初始化与更新](#2-安装初始化与更新)
3. [目录结构与保存范围](#3-目录结构与保存范围)
4. [工作流设计与校验](#4-工作流设计与校验)
5. [角色与 Skill 管理](#5-角色与-skill-管理)
6. [任务执行与跨会话续接](#6-任务执行与跨会话续接)
7. [本机控制台](#7-本机控制台)
8. [CLI 命令速查](#8-cli-命令速查)
9. [环境变量与安全机制](#9-环境变量与安全机制)
10. [常见问题](#10-常见问题)

---

## 1. 核心概念

Gallnut Flow 采用极简的 **状态—事件有向无环图（DAG）** 描述工作流：

| 概念 | 说明 |
| --- | --- |
| **状态（State）** | 阶段性结果，例如「方案就绪」「已完成」。到达状态时产出对应的 `产物说明.md`。 |
| **事件（Event）** | 推动状态流转的动作，分为两类：`role`（由角色执行）和 `human`（由人工确认或退回）。设计草稿时还支持 `composite` 组合事件，保存前展开为可独立执行的叶事件。 |
| **工作流（Flow）** | 可复用的状态与事件定义（`schema_version: 1`），保存为 JSON 文件并同步生成执行 Skill。 |
| **角色（Role）** | 描述执行职责提示词、可选执行偏好（CLI / 模型 / 思考强度）及挂载的 Skill ID。 |
| **Skill** | 存放在项目 `.gnf/Flow/Skills/` 下的规范文档或资料，供角色执行事件时按路径阅读。 |
| **任务（Task）** | 某个工作流的一次具体执行实例，存放在 `.gnf/Tasks/<任务名>/`，运行中持有独立的工作流与角色快照。 |

**当前状态的计算规则**：任务不维护独立生命周期字段，而是根据已达成的状态（`reached`）实时推导——找出仍有后续事件未完成的已达成状态；抵达终点后只显示终点。并行分支会同时显示多个当前状态，人工退回会撤销受影响的达成记录并推进事件轮次（`round`）。

---

## 2. 安装、初始化与更新

### 环境要求

- Python 3.10+（零第三方运行时依赖）
- 支持 `fcntl` 文件锁的操作系统（Linux / macOS）
- [`uv`](https://docs.astral.sh/uv/)（用于安装命令行工具）
- 可读写项目文件并执行命令的 Agent 会话

### 安装

在 Gallnut Flow 源码仓库根目录执行：

```bash
uv tool install --reinstall .
```

> 在源码仓库内调试自身代码时，可用 `python3 -m gnf` 替代 `gnf`。

### 初始化项目

切换到目标项目根目录运行：

```bash
gnf init
```

初始化会执行以下操作（重复运行会保留已有配置）：

1. 创建 `.gnf/Flow/Roles/`、`.gnf/Flow/Skills/` 和 `.gnf/Tasks/`。
2. 在项目 `.gitignore` 中追加 `/.gnf/`（若 `AGENTS.md` 为新建，同时追加 `/AGENTS.md`）。
3. 在项目根目录 `AGENTS.md` 中写入或升级原样保留的旧版 `<!-- GNF:START --> ... <!-- GNF:END -->` 指引块（保留用户自行编辑的内容；若 `AGENTS.md` 是符号链接则跳过）。
4. 同步生成所有已保存工作流对应的执行 Skill（`.gnf/skills/gnf-<id>/SKILL.md`），并为缺少 `AGENTS.md` 的旧任务补齐入口指引。
5. 若当前是交互式终端且未指定 `--no-console`，启动本机控制台（默认端口 `4174`）并尝试打开浏览器。

### 升级与停止

- **停止控制台**：在启动控制台的终端按 `Ctrl+C`。
- **更新版本**：先停止旧控制台，在源码仓库重新运行 `uv tool install --reinstall .`，再在目标项目运行 `gnf init --no-console`（更新未改动的 `AGENTS.md` 块并重新同步 Skill）和 `gnf console`。

---

## 3. 目录结构与保存范围

### 项目与全局目录

```text
<项目根目录>/
├── AGENTS.md                        # GNF 对话使用指引
└── .gnf/
    ├── Flow/
    │   ├── <flow_id>.json           # 项目级工作流
    │   ├── Roles/
    │   │   └── <role_id>.json       # 项目级角色
    │   └── Skills/
    │       └── <skill_id>.md 或 /   # 角色可挂载的项目 Skill
    ├── skills/
    │   └── gnf-<slug>/SKILL.md      # 自动生成的工作流执行 Skill（含签名）
    └── Tasks/
        └── <任务名>/                # 见下方任务目录结构

~/.config/gnf/Flow/                  # 全局共享目录（若 XDG_CONFIG_HOME 为绝对路径则替代 ~/.config）
├── <flow_id>.json                   # 全局工作流
└── Roles/
    └── <role_id>.json               # 全局角色
```

### 任务目录结构

```text
.gnf/Tasks/<任务名>/
├── AGENTS.md                        # 该任务的 Agent 入口指引
├── task.json                        # 任务元数据（id、name、workflow、requirement、instance）
├── task.md                          # 完整需求说明
├── Runtime/
│   ├── definition.json              # 创建任务时的工作流与角色快照
│   └── state.json                   # 运行状态缓存（损坏时可从事件日志重建）
├── Events/
│   └── <event_id>.md                # 事件执行说明、必读清单与交接要求
├── States/
│   └── <state_id>/
│       ├── 状态说明.md               # 状态目标说明（一级标题用于当前状态名称）
│       └── 产物说明.md               # 交接文档（实际代码/文件保留在项目原位）
└── Logs/
    ├── events.jsonl                 # 只追加的事件日志
    └── Handoffs/                    # 人工退回时归档的旧交接文档
```

### 保存范围（`project` / `global`）

- **仅本项目（`project`，默认）**：写入 `.gnf/Flow/` 及其 `Roles/`。
- **全局共享（`global`）**：写入 `~/.config/gnf/Flow/` 及其 `Roles/`（受 `XDG_CONFIG_HOME` 影响）。
- **覆盖优先级**：项目直接读取全局配置；当两个范围存在同 ID 配置时，优先使用项目配置。
- **范围约束**：
  - 任务、工作流执行 Skill 和角色挂载的 Skill 文件始终保存在项目中。全局角色仅保存 Skill ID，其他项目需自行提供对应 Skill 文件。
  - **全局工作流只能引用全局角色**，请先将所需角色保存为全局。
  - 将项目配置**转为全局**会移走项目原件；若全局已存在同 ID 配置则拒绝转换。
  - 将全局配置**保存到项目**会创建本地副本；删除该本地副本后自动恢复使用全局版本。
  - 删除仍被工作流引用的角色、或仍被任务引用的工作流会被阻止。

---

## 4. 工作流设计与校验

### JSON Schema（`schema_version: 1`）

```json
{
  "schema_version": 1,
  "id": "standard",
  "name": "通用任务流",
  "initial": "submitted",
  "terminal": "done",
  "states": {
    "submitted": "已提交",
    "planned": "方案就绪",
    "approved": "已确认",
    "done": "已完成"
  },
  "state_descriptions": {
    "planned": "交接目标、范围、步骤与风险点。"
  },
  "events": {
    "analyze": {
      "name": "分析方案",
      "from": "submitted",
      "to": "planned",
      "type": "role",
      "role": "analyst",
      "prompt": "梳理目标、范围与执行步骤。"
    },
    "confirm": {
      "name": "人工确认",
      "from": "planned",
      "to": "approved",
      "type": "human",
      "prompt": "核对方案后通过或退回修改。"
    },
    "execute": {
      "name": "执行实现",
      "from": "approved",
      "to": "done",
      "type": "role",
      "role": "worker",
      "prompt": "按照已确认方案完成工作并汇报结果。"
    }
  }
}
```

- **并行与汇合**：多个事件可共享同一个前置状态 `from`；汇合事件可将 `from` 设为状态 ID 数组（如 `["cover_done", "summary_done"]`），全部前置状态达成后才可执行。
- **组合事件（仅对话生成草稿阶段）**：使用 `"type": "composite"` 和 `"events"` 嵌套至少两个子事件，保存前自动展开为叶事件并用 `parent_path` 记录层级名称。
- **可选布局**：控制台拖拽节点位置保存在 `layout.states` 和 `layout.events` 中。

### 校验规则

- 标识（ID）：以 ASCII 字母或数字开头，仅含字母、数字、短横线 `-` 和下划线 `_`，长度不超过 80 字符；避开 `constructor`、`__proto__`、`prototype`。
- `schema_version` 必须为 `1`。
- `initial` 与 `terminal` 必须不同且均存在于 `states` 中。
- 每个事件必须有有效的 `type`（`role` 或 `human`）、非空且不重复的 `from` 以及存在的 `to`。`role` 事件必须引用已存在的角色。
- 入口状态不能作为任何事件的 `to`；每个非入口状态必须且只能由一个事件产生。
- 整个图无环，所有状态均从 `initial` 可达且最终通向 `terminal`。
- 组合事件（通过 `parent_path` 分组）必须有唯一出口，且外部事件不能从组合事件的中间状态接出。

### 在控制台创建或修改

1. **可视化画布**：
   - 点击「新建」创建空工作流，填写名称、ID 和保存范围。
   - 使用「添加状态」「添加事件」或状态旁的快捷加号插入后续步骤。
   - 拖动状态底部连接点到另一状态、事件或空白区域以创建或修改连线。
   - 支持「自动布局」、画布缩放、点击底部校验提示定位问题节点，以及在「流程图 / JSON」视图间切换。
   - 按 `Ctrl+S` / `Cmd+S` 或点击「保存」提交；保存时自动同步生成该工作流的执行 Skill。
2. **对话生成或修改工作流**：
   - 控制台自动识别本机已安装且支持的 Agent CLI：`claude`、`codex`、`agy`、`gemini`、`opencode`、`aider`（可通过 `GNF_WORKFLOW_AGENTS` 补充）。
   - 在「工作流」页点击「对话生成工作流」，选择新建或修改目标、Agent 与模型（可从列表选择、手填或留空使用默认）。
   - 新建时默认勾选「工作流生成 Skill」（内置 `gnf-workflow-author` 规范），修改时始终启用。新建时可勾选「全局保存工作流和新增角色」。
   - 新建工作流时，AI 可在 `new_roles` 中一并提出缺少的角色（仅含 `id`、`name`、`prompt`，不自动创建或挂载 Skill）；修改已有工作流时仅复用已有角色且保持工作流 ID 不变。
   - 确认草稿并点击「创建工作流」或「保存修改」才会写入磁盘（创建失败会回滚新建角色）。关闭窗口会丢弃未保存草稿。
   - **隐私提示**：对话时会调用所选 CLI 并将需求、近期对话（最多 12 条）、角色列表、已有工作流 ID、当前草稿和启用的规范发送给对应模型服务，请勿提交敏感信息。单次等待超时为 3 分钟，回复限制 1 MiB。

---

## 5. 角色与 Skill 管理

### 角色字段

```json
{
  "id": "analyst",
  "name": "分析员",
  "runner": "current",
  "model": "",
  "effort": "high",
  "prompt": "阅读任务说明，给出简洁清晰的执行步骤与风险点。",
  "skills": ["code-style"]
}
```

- `runner`：支持 `current`（默认）、`claude`、`codex`、`agy`。
- `model`：模型 ID（空值表示默认）。
- `effort`：思考强度，支持 `none`、`minimal`、`low`、`medium`、`high`、`xhigh`、`max`、`ultra`、`persistent`。
- `skills`：挂载的 Skill ID 数组（去重保存）。

> **注意**：`runner`、`model`、`effort` 仅作为随任务传递给当前 Agent 会话的偏好提示，Gallnut Flow 不会在执行任务时自动启动其他 CLI。

### 本机 Agent 与模型发现

- 控制台和 `gnf flow agents` 会探测 `claude`、`codex`、`agy` 的安装状态、版本、默认配置、模型列表和支持的 `--effort` 级别（结果缓存 120 秒），并提示已安装但未作为执行偏好的其他 CLI（`gemini`、`opencode`、`aider`）。
- 只读取非敏感的模型标识和版本信息，不读取或暴露 API Token、URL 等密钥。

### Skill 管理

- Skill 存放在 `.gnf/Flow/Skills/`，支持单文件（`.md`、`.txt`、`.json`、`.yaml`、`.yml`）或包含文本文件的目录（最多 **50 个文件**，总大小不超过 **1 MiB**）。
- 可在控制台「角色」页：
  - **上传文件**或**上传文件夹**创建新 Skill。
  - **从项目导入**：自动扫描项目内的 `.claude/skills`、`.agents/skills`、`.codex/skills` 并导入。
  - **查看 / 编辑 / 删除**：若 Skill 仍被某个角色引用，则禁止删除。
- 控制台在读取或上传时会过滤隐藏文件和敏感文件名（如 `.env`、`credentials`、`secret`、`token`、`auth.json`、`.pem`、`.key` 等）。

---

## 6. 任务执行与跨会话续接

### 推荐的 Agent 对话流程

当项目 `AGENTS.md` 生效时，在 Agent 会话中提出独立新需求后：

1. Agent 运行 `gnf flow flows` 和 `gnf flow list`，结合工作流名称、状态、事件向你推荐选项，并提供「不使用工作流，直接处理」选项（哪怕只有一个工作流也会先询问）。
2. 你确认工作流后，Agent 按需求拟定不重名的简短任务名，运行：
   ```bash
   gnf start <工作流ID> --name "任务名" --requirement "完整需求"
   ```
   （任务名须为单个合法目录名，不能包含 `/`、`\`、控制字符或首尾空格，不能为 `.`、`..`、`.git`，长度不超过 255 字节。）
3. Agent 读取 `.gnf/Tasks/<任务名>/AGENTS.md`、`task.md` 与对应工作流 Skill（`.gnf/skills/gnf-<id>/SKILL.md`），用 `gnf resume` 核对当前进度。

### 事件推进与人工确认

Agent 仅处理 `ready`（包括优先接续的 `in_progress`）中的事件，每次操作携带当前事件的 `--event` 和 `--round`：

- **角色事件（`role`）**：
  1. 按 `read_first` 顺序阅读事件说明、前置状态说明与产物说明、目标状态说明及角色 Skill；若 `missing_files` 或 `missing_skills` 非空则停止并报告。
  2. 若 `draft` 为 `true`，先检查输出文件中的未提交草稿，避免重复操作。
  3. 开始工作、取得关键进展、阻塞或切换会话前，上报进度（`1–4000` 字符）：
     ```bash
     gnf progress "任务名" --event <事件ID> --round <轮次> --note "已做内容、相关路径与下一步"
     ```
  4. 成果留在项目原位，将交接说明写入 `output` 指向的 `States/<state_id>/产物说明.md`，然后提交：
     ```bash
     gnf complete "任务名" --event <事件ID> --round <轮次>
     # 也可使用 --file 路径.md 或 --file -（从标准输入读取）
     ```
- **人工事件（`human`）**：
  - Agent 展示待审内容并等待用户明确决定，不得代为批准。
  - 通过：`gnf approve "任务名" --event <事件ID> --round <轮次> --comment "用户意见"`
  - 退回：`gnf reject "任务名" --event <事件ID> --round <轮次> --comment "修改要求"`
  - 退回会撤销上游事件及其全部下游受影响分支的达成记录，将旧交接文档归档至 `Logs/Handoffs/`，并递增轮次 `round`。

### 跨会话续接与快照隔离

- 在新会话中说明要继续的任务名即可，Agent 会通过 `gnf resume "任务名"` 恢复 `current_states`、`ready` 事件、`progress`、`feedback` 与已记录的 `handoffs`。
- `current_states` 的名称优先读取对应 `States/<id>/状态说明.md` 的一级标题，缺失时回退到快照名称。修改状态说明不会推进工作流。
- 运行中的任务锁定 `Runtime/definition.json`；后续修改工作流或角色只影响新创建的任务。

---

## 7. 本机控制台

启动命令：

```bash
gnf console               # 默认监听 http://127.0.0.1:4174/
gnf console --port 4175   # 指定端口
```

控制台仅监听 `127.0.0.1`，包含三个导航页和顶部工具栏：

- **任务（只读）**：每 2 秒自动轮询任务状态变化；展示当前状态、就绪事件、已完成事件数、流程图节点状态、事件/状态文档（`状态说明.md`、`产物说明.md`、`Events/<id>.md`）和执行日志（点击可查看归档产物）。控制台不能创建、修改或推进任务。
- **工作流**：新建/编辑/删除、范围切换（仅本项目 / 全局共享）、画布拖拽与自动布局、JSON 源码切换、实时校验、对话生成或修改。
- **角色**：新建/编辑/删除、范围切换、执行偏好（Agent / 模型 / 思考强度）与本机探测、Skill 挂载/上传/导入/编辑/删除。
- **顶部工具栏**：
  - **项目文件（只读）**：浏览 `.gnf/Flow/`、根目录文本配置文件、`docs/` 及已探测的外部 Skill 文件。
  - **刷新**：重新读取磁盘上的最新配置。
- **快捷键与保护**：无弹窗时支持 `Ctrl+S` / `Cmd+S` 保存；存在未保存更改时离开页面或关闭标签页会提示确认；保存时通过内容摘要（`revision`）做乐观并发检测，避免覆盖外部修改。

---

## 8. CLI 命令速查

任务和工作流命令输出 JSON，便于脚本和 Agent 解析。

### Shell 自动补全

安装或更新 `gnf` 后，按当前 Shell 选择一行执行。要让新终端也生效，将同一行写入对应的启动文件。

| Shell | 启用命令 | 启动文件 |
| --- | --- | --- |
| Bash | `source <(gnf completion bash)` | `~/.bashrc` |
| Zsh | `source <(gnf completion zsh)` | `~/.zshrc`，放在 `compinit` 之后 |
| Fish | `gnf completion fish \| source` | `~/.config/fish/config.fish` |

如果 Zsh 尚未初始化补全，先运行 `autoload -Uz compinit && compinit`。生成脚本不会修改启动文件。

输入以下命令并在末尾空格后按 Tab 测试。补全只读取当前项目和全局配置，不会执行任务。

- `gnf flow ` 列出子命令，`gnf flow flows --scope ` 提示 `project` 和 `global`。
- `gnf start ` 提示工作流 ID，`gnf resume ` 提示已有任务名。
- `gnf complete 任务名 --event ` 提示当前可执行的角色事件，`gnf approve 任务名 --event ` 提示待确认的人工事件。选定事件后可用 `--round ` 补全轮次。
- `gnf flow validate `、`--file ` 和 `--requirement-file ` 使用 Shell 的路径补全。

### 顶层命令

| 命令 | 说明 |
| --- | --- |
| `gnf --version` | 查看版本号 |
| `gnf completion (bash \| zsh \| fish)` | 输出指定 Shell 的补全脚本 |
| `gnf init [--console \| --no-console] [--port 4174]` | 初始化项目，交互终端默认打开控制台 |
| `gnf console [--port 4174]` | 启动本机控制台 |
| `gnf start <flow_id> [--name 名] (--requirement 文本 \| --requirement-file 路径)` | 登记新任务、记录入口状态并返回下一步信息（等价于 `gnf flow record`） |
| `gnf resume <任务>` | 只读查看当前状态、断点、阅读顺序与已有产物 |
| `gnf next <任务>` | 读取可执行事件与交接路径（与 `resume` / `status` 同源） |
| `gnf status <任务>` | 查看任务进度（同 `resume` / `next`） |
| `gnf progress <任务> --event <id> --round <n> --note "进展"` | 上报角色事件进度 |
| `gnf complete <任务> --event <id> --round <n> [--file <x.md \| ->] [--comment "备注"]` | 提交角色事件交接 Markdown |
| `gnf approve <任务> --event <id> [--round <n>] [--comment "意见"]` | 记录人工通过 |
| `gnf reject <任务> --event <id> [--round <n>] [--comment "修改要求"]` | 记录人工退回并重置受影响分支 |

> `<任务>` 可直接传入任务名，也可传入 `.gnf/Tasks/<任务名>` 路径。

### `gnf flow` 子命令

| 命令 | 说明 |
| --- | --- |
| `gnf flow list` | 列出所有任务 |
| `gnf flow flows [--scope project \| global]` | 列出工作流 |
| `gnf flow roles [--scope project \| global]` | 列出角色 |
| `gnf flow save (flows \| roles) <file.json> [--global]` | 从 JSON 文件保存工作流或角色（`id` 决定文件名，默认项目级） |
| `gnf flow skills` | 列出项目 Skill |
| `gnf flow agents` | 刷新并探测本机可用 Agent 与模型 |
| `gnf flow show <任务>` | 查看任务详情 |
| `gnf flow events <任务>` | 查看任务事件日志 |
| `gnf flow validate <file.json>` | 校验工作流 JSON（不通过时退出码为 `1`） |
| `gnf flow sync` | 重新生成项目工作流 Skill 并为旧任务补齐 `AGENTS.md` |
| `gnf flow record ...` | 登记并启动新任务（`gnf start` 的完整写法） |
| `gnf flow start <任务>` | 为已登记但未开始的任务记录入口状态 |

---

## 9. 环境变量与安全机制

### 环境变量

| 变量 | 用途 |
| --- | --- |
| `XDG_CONFIG_HOME` | 绝对路径时覆盖全局配置根目录（默认 `~/.config`），即 `<val>/gnf/Flow/` |
| `CLAUDE_PROJECT_DIR` | 指定项目根目录探测起点（默认当前工作目录） |
| `CODEX_HOME` | 覆盖 Codex 配置目录（默认 `~/.codex`） |
| `CLAUDE_CONFIG_DIR` | 覆盖 Claude 配置目录（默认 `~/.claude`） |
| `GNF_WORKFLOW_AGENTS` | 空格分隔的额外 CLI 名称，供对话生成工作流识别 |
| `GNF_SKIP_AGY_MODELS` | 设为 `1` 时跳过执行 `agy models` 探测 |

### 安全与一致性设计

- **本机访问隔离**：控制台仅绑定 `127.0.0.1`，严格校验 `Host`、`Origin`、`Sec-Fetch-Site` 和自定义头 `X-GNF-Console: 1`，并设置严格的 `Content-Security-Policy`；对 `/api/tasks` 的非 `GET` 请求统一返回 `405`。
- **并发与写入安全**：使用 `fcntl.flock` 文件锁保护项目与全局配置读写，所有写入采用临时文件 + `fsync` + 原子替换；控制台保存携带 `revision` 校验冲突。
- **输入与路径防护**：拒绝越界路径（`..`）和符号链接；严格 JSON 解析（拒绝重复键、`NaN`/`Infinity` 与保留键）；单文件/请求体上限 `1 MiB`；只读文件浏览器屏蔽 `.git`、`.venv`、`node_modules`、`Tasks`、构建目录及常见密钥文件名。
- **Skill 签名保护**：自动生成的 `.gnf/skills/gnf-<slug>/SKILL.md` 附带 SHA-256 签名注释；若该文件被手动替换为其他内容，同步时会报错而非覆盖。

---

## 10. 常见问题

- **新项目打开控制台后工作流和角色为空？**
  新项目只继承全局配置。首次使用尚未创建全局配置时列表为空，请在控制台手动新建或用「对话生成工作流」创建。
- **提示「请先运行 `gnf flow sync` 为旧任务生成 Markdown 说明」？**
  在项目根目录运行 `gnf flow sync`，补齐任务所需的说明与入口文件。
- **提示工作流 Skill 已有其他内容？**
  `.gnf/skills/gnf-<id>/SKILL.md` 中存在非 GNF 生成的内容或签名已改动。请先备份/移走该文件，或更换工作流 ID。
- **提示「此轮次已过期」或「事件已完成」？**
  可能是状态已被推进或退回，请先运行 `gnf resume <任务>` 获取最新的 `event`、`round` 与 `ready` 列表。
- **修改工作流后，运行中的任务没有变化？**
  正常现象。每个任务在创建时保存 `Runtime/definition.json` 快照，不受后续编辑影响。
