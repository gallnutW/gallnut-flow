<!-- wf-meta
{"allowed_paths": ["web/"], "test_commands": ["npm run test:web"]}
-->
<!-- wf-meta：派活脚本读取的机器可读信息。
     allowed_paths  允许修改的路径，支持 glob；写目录名表示目录下全部允许
     test_commands  验收命令，派活脚本会在 worktree 里逐条运行并记入回执；没有就写 []
     两个派活单的 allowed_paths 重叠时必须串行（用 gnf dispatch overlap 判断）
     提示：若前端由 Codex 执行，gnf dispatch 会在派发时自动注入 $frontend-design 以加载视觉设计技能。 -->

# 派活单 — 前端（任务 ID：日期-简称）

## 目标

一句话说明要做成什么，以及做到什么程度。

## 背景和要读的文件

- 已拍板的原型：`<项目根目录>/.ai/tasks/<任务ID>/03-design/index.html`（界面、配色、布局以它为准）
- 接口约定：`<项目根目录>/.ai/tasks/<任务ID>/04-contract.md`
- 要读的现有代码：`src/…`、`…`
- 项目约定：框架、目录结构、测试方式

## 允许修改的路径

- `web/**`

## 接口约定

按 04-contract.md 的相应章节：请求、响应、数据结构、错误处理。接口不要改，有疑问在回执里写明。

## 验收标准和测试命令

- 逐条写可以核对的验收标准
- 测试命令：`npm run test:web`

## 禁止事项

不提交、不推送、不改范围外的文件、不安装未列出的依赖；不改 `.ai/` 和 `.claude/` 下的文件；不改接口。

## 回执格式

```
## 回执
- 改了哪些文件：
- 跑了什么命令及结果：
- 没做完的部分：
- 拿不准的地方：
```
