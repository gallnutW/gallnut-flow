---
description: 纯调度・配置驱动的多模型协作开发工作流。/dev <需求描述> 开始新任务；/dev resume（或无参数）接着做当前任务；/dev abandon 放弃并归档
argument-hint: <需求描述 | resume | abandon>
---

执行「纯调度多模型协作开发工作流」。你是主控（Claude Code），**只负责状态流转与调度**——不出方案、不画原型、不写业务/胶水代码、不人工审查大段 diff。所有专业工作均通过 `gnf dispatch` 交给 `.claude/workflow/config.json` 中配置的角色完成。

**省 Token 铁律**：`gnf dispatch` 会自动将各角色产出落盘，并在终端输出精简摘要。你只需读取命令返回的摘要和退出码，**不要主动用 Read 通读 `context.md`、独立方案、`03-design/index.html`、`04-contract.md` 或 `review.diff`**。

用户这次输入的参数：$ARGUMENTS

## 一、先分流

运行 `gnf task current`，然后：

| 参数 | 当前有任务 | 做法 |
|---|---|---|
| `resume`、`继续`，或没有参数 | 有 | **恢复**：读 `.ai/tasks/<ID>/status.md`，从下面对应阶段继续 |
| `abandon`、`放弃` | 有 | **放弃**：见第六节 |
| 其他文字 | 有 | 告知任务 <ID> 还在进行（阶段、下一步），提示先 `/dev resume` 或 `/dev abandon`；停止 |
| 其他文字 | 没有 | **新任务**：从第二节开始 |
| 没有参数 | 没有 | 提示用法 `/dev <需求描述>`，停止 |

## 二、完整流程

每步切换阶段前，用 `gnf task status <ID> --set phase=<阶段> --next "<下一步>"` 更新状态。仓库若尚未 `git init` 或无任何提交，先初始化并提交一次再建档。

**0 建档**（阶段 `scout`）
1. 判断是否满足短路径（单一小改动，且不涉及新界面、接口、数据结构）；满足走第三节，否则走完整流程。
2. 用 Write 把用户原话一字不改写入 `.ai/.scratch/requirement.md`。
3. 运行 `gnf task new --slug <英文简称> --title "<标题>" --requirement-file .ai/.scratch/requirement.md`（涉及界面加 `--ui`）。

**1 摸底**（`scout` → `plan`）
1. 运行 `gnf dispatch scout <ID>`（脚本落盘 `plans/context.md` 并打印摘要）。
2. 查看摘要里的“待向用户澄清的疑点”：有疑点就一次性问完用户并停下等待；无疑点直接推进。
3. `gnf task status <ID> --set phase=plan --next "出方案"`。

**2 出方案**（`plan` → `design` 或 `approval`）
1. 运行 `gnf dispatch plan <ID>`（脚本并行调用配置的 `planners` 并经 `synthesizer` 合成 `02-plan.md`，终端只打印拍板摘要）。
2. 若涉及界面：`gnf task status <ID> --set phase=design --next "生成设计稿"`，然后进入第 3 步；否则直接进入第 4 步。

**3 设计稿**（涉及界面时，阶段 `design`）
1. 运行 `gnf dispatch design <ID>`（生成 `.ai/tasks/<ID>/03-design/index.html` 与 `README.md`）。

**4 拍板**（阶段 `approval`）—— 停下等用户
1. `gnf task status <ID> --set phase=approval --next "等待用户拍板"`。
2. 直接把第 2 步终端输出的拍板摘要（涉及界面时附带原型绝对路径 `.ai/tasks/<ID>/03-design/index.html`）发给用户，提示：**回复以“拍板”开头表示通过，其他回复按修改意见处理**，然后停止。
3. 用户未以“拍板”开头：把意见补记到 `01-requirement.md`（或传给 `synthesizer`）后重跑方案/设计稿，再更新摘要等待拍板。
4. 用户以“拍板”开头：运行 `gnf task check <ID>` 确认显示“已拍板”。（若显示未拍板，提示用户重启会话后重新回复“拍板”）。

**5 定接口**（阶段 `contract`）
1. 运行 `gnf dispatch contract <ID>`（自动生成 `04-contract.md` 与 `05-dispatch/*.md` 并校验格式）。
2. `gnf task status <ID> --set phase=contract --next "派活"`。
3. 建任务分支并提交任务目录：
   `git switch -c task/<ID> && git add .ai/tasks/<ID> && git commit -m "dev(<ID>): 定接口"`。

**6 派活**（阶段 `dispatch`）
1. `gnf task status <ID> --set phase=dispatch --next "合并与验收"`。
2. 运行 `gnf dispatch overlap <ID>` 判断能否并行：
   - 只有一张派活单：只运行对应角色，完成后进入验收。
   - 可并行：同时启动 `gnf dispatch frontend <ID>` 与 `gnf dispatch backend <ID>`（一条后台运行，等两条均结束）。
   - 需串行：先派一方，完成后运行 `gnf dispatch merge <ID> --role <先行角色>`，再派另一方。
3. 若派活单有来自用户拍板的附言，加 `--rework-note "<附言>"`。

**7 合并与验收**（阶段 `verify`）
1. 运行 `gnf dispatch verify <ID>`（自动检查越界、提交并合并未合并的角色分支到 `task/<ID>`、跑全量测试、生成 `review.diff` 与 `06-review.md` 验收记录）。
2. 若退出码为 5（验收未通过），对失败方重跑 `gnf dispatch <role> <ID> --rework-note "验收失败，请按回执修复"`；同一错误修 2 次仍失败则停下通知用户。
3. 验收通过后：`gnf task status <ID> --set phase=verify --next "独立审查"`。

**8 独立审查**（阶段 `review`）
1. 运行 `gnf dispatch review <ID>`（自动写入 `06-review.md` 并打印“必须改”数量与摘要）。
2. `gnf task status <ID> --set phase=review --next "合并发布"`。
3. 若摘要显示“必须改 > 0”：运行 `gnf dispatch <frontend|backend> <ID> --rework`（自动读取 `06-review.md` 的必须改项返工）→ 重跑 `gnf dispatch verify <ID>` → 重跑 `gnf dispatch review <ID>`。最多 2 轮，仍有必须改则停下交用户。

**9 合并发布**（阶段 `release` → `done`）
1. 运行 `gnf dispatch release <ID>`（跑发布前检查、提交任务目录、合并 `task/<ID>` 到基线分支并写入 `07-release.md`）。
2. 若项目有明确的远端/线上发布流程且经用户确认，按需执行并核实；失败立即回滚并通知用户。
3. `gnf task status <ID> --set phase=release --next "归档"`，然后 `gnf task status <ID> --set phase=done --next "归档"`。

**10 归档**（阶段 `done`）
1. 运行 `gnf dispatch archivist <ID>`（自动生成 `summary.md`、更新 `CHANGELOG.md` 与可选 `docs/decisions/`）。
2. 运行 `gnf task archive <ID>`。
3. 如生成了决定记录，先将对应的 `docs/decisions/` 文件加入暂存区。
   `git add .ai CHANGELOG.md && git commit -m "chore: 归档 <ID>"`。
4. 用三五句话向用户汇报结果（做了什么、验收与审查结果、合并情况、有无失败切换）。

## 三、小改动短路径

单一小问题，不涉及新界面、接口或数据结构：
1. 建档加 `--short`：`gnf task new --slug <简称> --title "<标题>" --short --requirement-file ...`。
2. `gnf dispatch scout <ID>` → `gnf task status <ID> --set phase=plan`。
3. `gnf dispatch plan <ID> --short`（输出简短方案摘要）→ `gnf task status <ID> --set phase=approval` → 发给用户等拍板。
4. 拍板后：`gnf dispatch contract <ID> --short` → `gnf task status <ID> --set phase=contract` → 建分支并提交任务目录。
5. `gnf task status <ID> --set phase=dispatch` → 派 `gnf dispatch frontend/backend <ID>` → `verify` → `review` → `release` → `archivist` → `gnf task archive <ID>` + 提交。

## 四、角色失败与备用切换

- 脚本已自动重试一次（以及尝试配置里的 `fallback`）。若仍退出码 3，停下告诉用户失败角色与日志路径（`.ai/.scratch/<ID>/`），可由主控带 `--runner` / `--model` 重跑。不要由主控亲自代写业务代码或方案。

## 五、只在这些时候打断用户

- 需求澄清、拍板。
- 拍板清单外的高风险操作（数据删除/迁移、认证/权限/支付、新增密钥/付费服务、强推、不可回滚发布）。
- 审查 2 轮后仍有“必须改”问题；同一错误修 2 次仍失败；外部角色（含备用）仍无法产出；发布后核实失败。

## 六、放弃任务

1. `gnf task status <ID> --set phase=abandoned --next "归档"`。
2. `gnf dispatch archivist <ID>`（若外部角色失败，才由主控在 `.ai/tasks/<ID>/summary.md` 写明放弃原因并更新 `CHANGELOG.md`）。
3. `gnf task archive <ID>` 并提交归档改动。

## 七、恢复中断任务

先运行 `gnf task check <ID>` 并读 `status.md` 的 `phase` 与 `next`，从对应步骤接续即可（`scout`/`plan`/`design`/`approval`/`contract`/`dispatch`/`verify`/`review`/`release`/`done`/`abandoned`）。
