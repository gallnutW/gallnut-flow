# Gallnut Flow

在控制台画出工作流，在任意能读写项目文件并运行命令的 Agent CLI 中执行。当前会话负责完成工作，gnf 校验状态、保存 Markdown 交接和开发记录。保存后即可关闭控制台，执行任务不需要后台服务。

## 第一次使用

需要 Python 3.10+ 和支持 `fcntl` 的系统。运行时只依赖 Python 标准库。在本仓库安装一次。

```bash
uv tool install --reinstall .
```

进入要使用工作流的项目，运行 `gnf init`。在交互终端中，gnf 会初始化项目、启动本机控制台并尝试打开浏览器。默认地址为 [http://127.0.0.1:4174/](http://127.0.0.1:4174/)。按 Ctrl+C 关闭控制台。

- 只生成文件用 `gnf init --no-console`。非交互环境默认只生成文件，可以用 `--console` 显式打开。
- 之后用 `gnf console` 重新编辑，端口可以通过 `--port` 修改。
- 项目中已有的同名配置会保留，工作流配置统一存放在 `.gnf/Flow/` 目录。
- 初始化会在项目根目录的 `.gitignore` 中添加 `/.gnf/`，已有规则会保留。工作流、角色、技能和任务记录均保存在本机。Git 已跟踪的文件不受忽略规则影响。已有项目的旧目录不会自动迁移或删除。
- 初始化会在根目录的 `AGENTS.md` 末尾追加一次带有 `<!-- GNF:START -->` 和 `<!-- GNF:END -->` 标记的简短指引，跳过符号链接。新建的入口文件会加入 Git 忽略规则。已有文件保留原来的跟踪方式，提交前请检查新增指引。

## 从控制台到 Agent

1. **角色**　填写角色职责，按需上传或导入 Skills。默认由当前会话扮演角色。本机 Agent、模型和思考强度作为偏好提供给调用者，gnf 不会启动或切换模型。
2. **工作流**　新建工作流，点击状态或事件编辑属性。点击状态旁的加号插入一步。将状态底部的圆点拖到另一状态可新建事件，拖到事件可增加前置条件，拖到空白处可创建后续事件和状态。点击标题修改入口和出口。
3. **保存**　点击「保存」或按 Ctrl/⌘ + S。每个工作流都会生成一份独立的项目 Skill。
4. **任务**　在「任务」页点击「新建」，填写名称和任务说明，选一个工作流。也可以从工作流页点击「新建任务」预选当前工作流。创建后任务处于「未开始」，可关闭控制台。多个任务可以共用同一工作流。

在支持根目录指引的 Agent 中打开项目并开始新会话，可以直接说

> 请继续「博客文章搜索」任务。

如果 Agent 没有加载根目录指引，可以指定路径。

> 请读取 `.gnf/Tasks/博客文章搜索/AGENTS.md`，执行该任务。

Agent 读取 `.gnf/Tasks/博客文章搜索/AGENTS.md`，根据其中的指引读取需求、工作流 Skill 和已有进度。创建任务时即保存工作流和角色快照，首次执行时才标记入口状态已到达。中断后只需告诉新会话「继续 .gnf/Tasks 下的博客文章搜索任务」。生成的 Skill 在 `.gnf/skills/` 中，部分 Agent 不会自动发现它。任务指引和 `gnf resume` 都会给出读取路径。

任务名就是目录名，支持中文、空格及常见标点。同一项目下不能重名，大小写和 Unicode 等价写法视为同名。请避免路径分隔符和首尾空格。控制台只能创建、删除和查看任务。点击流程图节点可查看进度、交接和产物，人工确认在会话中完成。删除会移除对应的整个任务目录，包含全部日志和产物，保留工作流及其他任务。

## 项目文件

```text
.gnf/Flow/
├── standard.json                      工作流定义
├── minimal.json                       另一条工作流
├── Roles/analyst.json                 可复用的角色
└── Skills/                            用户上传或导入的技能
.gnf/skills/
├── gnf-standard/SKILL.md              通用任务流入口
└── gnf-minimal/SKILL.md               极简确认流入口
.gnf/Tasks/blog-search/
├── AGENTS.md                          当前任务的 Agent 入口和接续指引
├── task.md                            任务需求，入口状态的产物说明指向这里
├── task.json                          任务 ID、名称和工作流引用
├── Events/analyze.md                  分析事件的说明、必读文件与输出路径
├── States/
│   ├── submitted/
│   │   ├── 状态说明.md
│   │   └── 产物说明.md                  分析事件的输入
│   ├── planned/
│   │   ├── 状态说明.md
│   │   └── 产物说明.md                  分析的输出，也是人工确认的输入
│   └── …                              其余状态的目录结构相同
├── Logs/Handoffs/                     返工前的历史产物说明
├── Logs/events.jsonl                  逐条追加的开发记录
├── Runtime/definition.json            创建任务时的工作流和角色
└── Runtime/state.json                 当前进度
```

工作流和角色都能直接编辑 JSON，文件名去掉扩展名后应与 `id` 一致。工作流定义包含 `states`、`initial`、`terminal` 和 `events`，可选 `layout` 记录节点坐标。事件的 `from` 可填写一个状态 ID 或一组 ID。全部前置状态就绪后才能完成该事件。每个非入口状态只允许一个事件产出。

直接新增或改名工作流后运行 `gnf flow sync` 生成入口。控制台保存时自动同步，删除工作流时会移除对应的生成文件。已有的用户自定义同名 Skill 或手工修改过的生成文件会触发冲突提示。不同任务使用独立目录，已启动任务沿用创建任务时的工作流和角色，挂载技能按项目内的当前路径读取。

## Markdown 交接

工作流中的状态是节点，事件是从前置状态到目标状态的有向边。编辑状态时可填写状态说明，对应 JSON 中的 `state_descriptions`，按状态 ID 保存。事件说明由事件的 `prompt`、角色职责和连线共同生成。修改模板仅影响以后创建的任务。

1. 事件开始时，角色必须先读 `gnf next` 返回的 `event_file`，例如 `Events/analyze.md`。依照 `read_first` 阅读前置状态说明、全部 `inputs` 里的产物说明、目标状态说明和技能。根据产物说明中的路径找到真正的项目资料。汇合事件要读齐每个来源的说明。
2. 完成工作后，在 `output` 指定的目标状态 `产物说明.md` 中写下结果、项目文件位置、使用方法和注意事项。产物保留在项目原位。任务目录只记录说明和历史。
3. 产物说明在提交前是草稿。提交时 gnf 检查事件说明、状态说明和上游产物说明是否存在且非空，并拒绝空交接。实际阅读和核对由当前 Agent 负责。

以状态 `planned` 的产物说明为例，正文可以自由编写。

```md
# 搜索方案已就绪

设计说明在 docs/search/design.md。
请先阅读其中的索引策略，再查看 src/search/ 下的实现。
移动端键盘操作仍需验证。
```

将文档写到 `output` 后用 `gnf complete` 提交，也可通过 `--file 路径.md` 或 `--file -` 提供内容。每次推进后重新读取 `gnf next`。人工事件需要用户明确决定。通过时自动保存包含意见与上游文档位置的 Markdown，退回后旧说明归档至 `Logs/Handoffs/`，新一轮继续使用同一个目标路径，并带回修改意见。

## 中断后继续

新会话从 `gnf resume ".gnf/Tasks/任务名"` 开始，不记得名称时先用 `gnf flow list` 查找。返回的 `workflow_skill` 指向对应工作流的 Skill。该命令与 `gnf next` 一样只读取记录。即使此前意外中断，也无需先执行暂停命令。

- 对照 `completed` 和 `handoffs` 核对已完成的事件。优先接续 `ready` 中标为 `in_progress` 的事件。每个并行分支有各自的轮次、最后进度和阅读顺序。
- 依次读取 `read_first`，核对 `progress` 提到的工作和项目实际文件。`draft` 为真表示本轮已写交接稿、尚未提交。先核实结果，避免重复执行。缺失文件或技能会列在 `missing_files` 和 `missing_skills` 中。
- 处于 `waiting` 的人工事件仍需用户明确答复。完成的任务不会重新开启。未开始的任务在会话中用 `gnf flow start ".gnf/Tasks/任务名"` 登记，旧版暂停记录在用户明确要求继续后可直接记录进度。
- 新会话只能恢复已经落盘的内容。Agent 在开始角色工作、取得关键进展或遇到阻塞时调用 `gnf progress`。控制台的“进行中”代表最近一次记录，无法判断原会话是否在线。进度快照缺失或 JSON 损坏时，gnf 从完整的日志条目重建记录。

点击任务图中的状态，查看状态说明和产物说明。点击事件，查看事件说明、输入和输出。直接修改工作流 JSON 后执行 `gnf flow sync` 更新工作流 Skill 和任务指引。

## 手动验证

假设已在控制台创建任务 `blog-search`。命令接受任务名或 `.gnf/Tasks/任务名`。如果明确要求 Agent 直接新建任务，也可以使用 `gnf start standard --name blog-search --requirement "为博客添加文章搜索"` 一次性创建任务并登记快照。

```bash
gnf resume .gnf/Tasks/blog-search
# 仅在返回 draft 且用户要求执行时记录入口
gnf flow start .gnf/Tasks/blog-search
gnf progress blog-search --event analyze --round 1 --note "已梳理文章结构，下一步核对索引策略"
# 换会话时读取断点
gnf resume blog-search
# 真实方案已写好后，提交对应的交接文档
gnf complete blog-search --event analyze --round 1 --file plan-handoff.md
# 用户确认通过后记录决定
gnf approve blog-search --event confirm --round 1 --comment "同意"
# 实现并验证后提交最终交接
gnf complete blog-search --event execute --round 1 --file result-handoff.md
gnf status blog-search
gnf flow events blog-search
```

如果用户要求返工，在审批环节用 `gnf reject blog-search --event confirm --round 1 --comment "补充移动端方案"`。随后按 `next` 返回的最新轮次执行。可以用 `gnf flow list` 查看所有任务，用 `gnf flow flows`、`gnf flow roles`、`gnf flow skills` 查看项目配置。

## 测试

```bash
python3 -m unittest discover -s tests -v
```
