---
name: gnf-workflow-author
description: 根据用户需求新建或修改 Gallnut Flow 工作流，设计角色分工、子事件、交接和人工确认。
---

# 设计工作流

先明确最终交付物和验收条件，再倒推必要步骤。需求足够时直接返回完整草稿。仅当缺少关键决策时追问，令 `flow` 为 `null`。只设计流程，不执行任务或代替用户批准。

## 安排步骤

- **状态**描述已取得的结果。用 `state_descriptions` 写明验收依据、交接内容和下一步需要读取的资料。实际成果保留在项目里。
- **角色事件**用 `type: role`，以 `role` 引用角色 ID。在 `prompt` 中说明读取什么、做什么、怎样验证和交接。
- **人工确认**用 `type: human`，省略 `role`。说明展示哪些材料、由用户决定什么。退回由任务机制处理，不画回边。
- **并行与汇合**允许多个事件共享同一前置状态。汇合事件的 `from` 数组要求全部输入就绪。不要添加任选分支、循环或脚本事件。
- **组合事件**用 `type: composite` 和 `events` 包含至少两个子事件，适用于跨角色、分阶段交付或中间确认的工作。可继续嵌套。父事件不分配角色，简单动作无需拆分。

## 选择角色和修改范围

新建时优先复用 `roles` 和 `pending_roles`。缺少合适角色时，把流程实际引用的新角色放在回复顶层的 `new_roles` 数组中，只填写 `id`、`name` 和 `prompt`，不创建或挂载角色 Skill。新工作流 ID 避开 `existing_ids`。

修改已保存的工作流时，只引用已有角色，保持目标 ID 不变。以最新草稿为准，保留无关节点、说明、布局和自定义字段。变更步骤时同步更新下游依赖并清理失效引用。已展开的子事件用 `parent_path` 保存从最外层到最近父事件的名称，修改时保留层级。

## 回复示例

假设项目缺少撰稿人，用户希望撰稿后亲自验收。只返回 JSON 对象，`message` 简述变更。

```json
{
  "message": "新增撰稿人，将文章交付拆成撰稿和人工验收。",
  "new_roles": [
    {"id": "writer", "name": "撰稿人", "prompt": "依据需求写稿，核实引用并交接稿件位置。"}
  ],
  "flow": {
    "schema_version": 1, "id": "article", "name": "文章发布",
    "initial": "brief", "terminal": "accepted",
    "states": {"brief": "需求明确", "draft": "初稿完成", "accepted": "验收通过"},
    "state_descriptions": {"draft": "交接稿件路径、引用核查结果和待确认项。"},
    "events": {
      "deliver": {
        "name": "交付文章", "type": "composite", "from": "brief", "to": "accepted",
        "events": {
          "write": {"name": "撰稿", "type": "role", "role": "writer", "from": "brief", "to": "draft", "prompt": "阅读需求，写稿并核对引用，交接稿件路径和核查结果。"},
          "review": {"name": "验收", "type": "human", "from": "draft", "to": "accepted", "prompt": "展示稿件和待确认项，请用户决定是否验收。"}
        }
      }
    }
  }
}
```

## 返回前检查

- 使用 `schema_version: 1`。各 ID 以 ASCII 字母或数字开头，仅含 ASCII 字母、数字、下划线和短横线，最多 80 字符，避开 `constructor` 和 `prototype`。
- 所有状态都在顶层 `states` 定义。入口和出口不同，所有状态都从入口可达并通向出口。展开后，入口没有生产者，其他状态各由一个事件产生。
- 每个事件都有名称、类型、非空且不重复的输入和一个输出。叶事件 ID 全局唯一，同级组合名称不同。
- 组合事件的输入等于子事件全部外部输入，输出是内部唯一最终产物。外部事件只能从该出口接续。
