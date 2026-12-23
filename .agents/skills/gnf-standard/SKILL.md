---
name: gnf-standard
description: "用户要求使用「通用任务流」工作流（standard）创建或继续项目任务时使用。"
---

# 通用任务流

在项目根目录工作。由用户打开的当前会话承担各角色，遵循流程范本，及时记录进度。gnf 只读写项目记录，不会调度 Agent。runner、model 和 effort 仅为偏好。

1. 用户指定 Tasks 下的任务时，先读该目录的 AGENTS.md 和 task.md，执行 `gnf resume 任务路径`，核对 workflow 是 `standard`。所有命令的任务路径都是一个参数，使用本目录 AGENTS.md 中已转义的路径。仅当 status 为 draft 且用户要求执行时，使用 `gnf flow start 任务路径` 记录任务入口。已登记的任务直接接续，不确定时用 `gnf flow list` 核对。仅用户明确要求新建任务时才用 `gnf start standard --name "任务名" --requirement "需求"`。
2. 只处理 ready 中的事件，优先接续 in_progress。每次承担角色时必须先读 event_file 指定的事件说明，再依 read_first 顺序读状态说明、全部 inputs 中的产物说明和角色技能。按文档指向的位置读取真实资料。结合 progress、feedback 和工作区现状核对进展。draft 为真时检查 output 中的未提交稿。不要重复有副作用的操作。missing_files 或 missing_skills 非空时先报告缺失内容并确认如何继续。
3. 开始角色工作、取得关键进展、遇到阻塞或准备交接会话时，用 `gnf progress 任务路径 --event 事件ID --round 轮次 --note "已做什么、正在做什么、关键路径和下一步"` 留下断点。所有命令使用本轮返回的 event 和 round。
4. 真实产物留在所属项目的位置，无需复制到任务目录。完成后只在 output 指向的目标状态 `产物说明.md` 写自由格式 Markdown。总结结果，告诉下一位执行者要读什么、去哪里读、如何使用、验证结果及注意事项。再执行 `gnf complete 任务路径 --event 事件ID --round 轮次`，也可加 `--file 路径.md` 提交已有说明。不要改写上游状态文件。
5. human 事件向用户展示待确认内容，等待明确决定。通过后用 `gnf approve 任务路径 --event 事件ID --round 轮次 --comment "用户意见"`，退回用 `gnf reject 任务路径 --event 事件ID --round 轮次 --comment "修改要求"`。恢复时仍需确认，绝不代替用户批准。
6. 每次提交或命令失败后重新读取 `gnf next 任务路径`。旧的暂停记录须用户明确要求继续。遇到阻塞、退回到草稿或任务结束时停止，报告任务路径、结果及文件位置。不要直接改写运行记录。

此文件由 gnf 根据工作流生成。修改工作流请在控制台保存。
<!-- gnf:standard:76796dfaae7c4acc01346174f2c86dd02f7a9212ebd3f98998b30617addda97b -->
