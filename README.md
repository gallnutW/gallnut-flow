# Gallnut Flow

通过 `gnf` 将 Claude Code 的 `/dev` 多模型开发流程接入已有 Git 项目。保留完整路径和短路径、用户拍板、前后端 Worktree、验收、审查、归档和过程记录。

## 安装

使用 Linux 或 macOS、Python 3.10+、Git。记录器依赖 POSIX 的 fcntl。示例页和离线回归测试需要 Node.js。执行工作流还需要 Claude Code 和配置中使用的执行器。随附配置使用 claude、codex 和 agy，保留原工作流指定的模型 ID。请按本机可用模型调整。

在本仓库根目录执行以下命令。使用普通安装，移动源码目录不会影响已安装的命令。

```bash
uv tool install .
gnf --version
gnf illustrate
```

也可使用 `pipx install .`。移动源码后，若需要从新路径重新安装，在新目录执行 `uv tool install --reinstall .`。确保 Claude Code 启动环境中的 PATH 可以找到 gnf。

## 接入业务项目

在已有初始提交的目标 Git 仓库中执行。

```bash
gnf init --dry-run
gnf init
gnf doctor
gnf dispatch config
git diff
git status --short
```

初始化会安装 .claude/commands/dev.md，向 CLAUDE.md 添加 GNF 区域，合并 .claude/settings.json 中的权限和五个 Hook 事件，补充 .gitignore 并创建任务目录。权限包含敏感文件读取限制和部分命令的询问规则。已有的同名命令或旧工作流钩子冲突时停止。首次安装后检查并提交接入文件，便于新 Worktree 继承配置。gnf 不自动提交。

项目角色配置在 .claude/workflow/config.json，本机差异放在同目录的 config.local.json。指定模型为 null 或 "default" 可沿用对应执行器默认设置。诊断只检查本地命令和配置，不验证模型授权。缺少执行器时 init 会保留接入文件并返回非零状态，修正后重新运行 gnf doctor。

在项目根目录重新启动 Claude Code，输入 `/dev <需求>`。用以“拍板”开头的消息通过方案，用 `/dev resume` 恢复，或用 `/dev abandon` 放弃并归档。终端可用 `gnf task current` 和 `gnf task check <任务ID>` 查看进度。任务与归档保存在项目 .ai/ 下，过程日志保存在 workflow_records/ 下。

## 工作流讲解

运行 `gnf illustrate` 启动随包分发的 workflow_example/server.mjs，打开 http://127.0.0.1:4173，按 Ctrl+C 停止。支持 `--port 8080` 和 `--host 0.0.0.0`，也可通过 PORT 和 HOST 设置。指定对外监听时，网络内其他设备也能看到角色和模型配置。网页从启动目录所属项目读取配置，未接入时展示引擎默认值。无需 npm install。

## 维护与测试

交互入口在 gnf/cli.py，Claude Code 适配器在 gnf/adapters/claude，工作流引擎和角色模板在 gnf/core，项目路径、默认配置和环境检查在 gnf/project。第一版沿用前后端两个开发角色。

以下命令在独立虚拟环境测试安装包。自检使用临时 Git 仓库和模拟执行器，安装测试要求默认执行器在 PATH 中。

```bash
uv venv
source .venv/bin/activate
uv pip install .
python tests/selftest.py
python tests/test_install.py
```
