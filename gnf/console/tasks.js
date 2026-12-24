import { $, all, api, badge, esc, icon, modal, options, report, showFile, taskBadge, tool } from "./ui.js";

const time = (stamp) => esc(stamp?.slice(5, 19).replace("T", " "));
const paths = (files) => files.map((path) => `<small class="path">${esc(path)}</small>`).join("");

export function taskForm(ctx, workflow) {
  const flows = ctx.project.flows.filter((flow) => !flow.error);
  if (!flows.length) return modal("新建任务", "请先在工作流页面保存一个有效的工作流。");
  modal(
    "新建任务",
    `<label>任务名称<input name="name" required autofocus placeholder="例如，博客文章搜索">
      <small>名称将用作 .gnf/Tasks 下的目录名，支持中文和空格，不能重名。</small></label>
    <label>工作流<select name="workflow" required>${options(
      flows.map((f) => [f.id, f.name + " · " + f.id]),
      workflow,
    )}</select></label>
    <label>任务说明<textarea name="requirement" rows="5" required placeholder="写下目标、要求或需要先读的文件路径"></textarea></label>`,
    "创建任务",
    async (data) => {
      const task = await api("tasks", "POST", { ...data, name: data.name.trim() });
      await ctx.openPage("tasks", task.id, true);
    },
  );
}

function overview(task) {
  const { flow, ready, state, data } = task;
  return `<h2>当前阶段</h2>
    ${
      ready
        .map(
          (entry) => `<button class="stage-link" data-event="${esc(entry.event)}">
      <span class="row"><strong>${esc(entry.name)}</strong>${badge(entry.status)}</span>
      <small>${esc(entry.from.map((id) => flow.states[id]).join("、"))} → ${esc(flow.states[entry.to])}</small>
      <span>${esc(entry.progress || entry.feedback || entry.prompt)}</span>
      ${entry.updated ? `<small>最后记录 · ${time(entry.updated)}</small>` : ""}
    </button>`,
        )
        .join("") ||
      `<p>${esc(task.status === "draft" ? "等待你在 Agent 会话中发起任务" : task.status === "succeeded" ? flow?.states[flow.terminal] || "已完成" : "暂无进行中的事件")}</p>`
    }
    ${state.error ? `<p class="danger">${esc(state.error)}</p>` : ""}
    <h3>任务说明</h3><p>${esc(data.requirement)}</p>
    ${
      task.status === "draft" || ready.length
        ? `<h3>在 Agent 会话中说</h3><pre>请读取「.gnf/Tasks/${esc(task.id)}/AGENTS.md」，${task.status === "draft" ? "执行" : "继续"}该任务。</pre>
      <small>任务目录中的 AGENTS.md 提供工作流和接续指引。</small>`
        : ""
    }`;
}

function nodeInfo(task, selected) {
  const { flow, state, roles, ready } = task;
  const { type, id } = selected;
  const isEvent = type === "event";
  const eid = isEvent ? id : Object.keys(flow.events).find((key) => flow.events[key].to === id);
  const event = flow.events[eid];
  const step = state.steps[eid];
  const entry = ready.find((item) => item.event === eid);
  const role = roles.find((r) => r.id === event?.role);
  const parents = (event?.parent_path || []).map((name, depth, path) => {
    const children = Object.keys(flow.events).filter((key) =>
      path.slice(0, depth + 1).every((part, i) => flow.events[key].parent_path?.[i] === part));
    const done = children.filter((key) => state.steps[key]?.status === "succeeded").length;
    return `<p>${esc(name)} · 已完成 ${done} / ${children.length} 个子事件</p>`;
  }).join("");
  const title = isEvent ? event.name : flow.states[id];
  const info = isEvent
    ? `${step ? badge(step.status) : ""} · ${esc(role?.name || event.role || "人工确认")}${step ? ` · 第 ${step.round} 轮` : ""}`
    : state.reached[id]
      ? `已到达 · ${time(state.reached[id])}`
      : "尚未到达";
  return `<div class="row"><h2>${esc(title)}</h2>${tool("task-back", "back", "返回任务详情")}</div>
    <small>${info}</small>${parents}
    ${!isEvent && event ? `<p>来源事件 · ${esc(event.name)}</p>` : ""}
    ${step?.error ? `<p class="danger">${esc(step.error)}</p>` : ""}
    ${step?.feedback ? `<h3>修改意见</h3><p>${esc(step.feedback)}</p>` : ""}
    ${entry?.progress ? `<div class="handoff"><small>最后记录 · ${time(entry.updated)}</small>${esc(entry.progress)}</div>` : ""}
    <div id="documents">读取中…</div>
    ${
      entry
        ? `<h3>接续阅读顺序</h3>${paths(entry.read_first)}
       ${entry.draft ? "<small>本轮交接稿尚未提交</small>" : ""}
       ${[...entry.missing_files, ...entry.missing_skills].map((name) => `<p class="danger">缺少 ${esc(name)}</p>`).join("")}`
        : ""
    }
    `;
}

export async function tasks(ctx, item) {
  const url = "tasks/" + encodeURIComponent(item?.id);
  let task, selected, view, timer;

  async function loadDocuments(panel, { type, id }) {
    const docs = await api(url + "/documents/" + type + "/" + encodeURIComponent(id));
    if (!panel.isConnected) return;
    const isEvent = type === "event";
    const labels = isEvent
      ? ["事件说明", ...docs.slice(1, -1).map(() => "输入 · 产物说明"), "输出 · 产物说明"]
      : ["状态说明", "产物说明"];
    panel.innerHTML = docs
      .map(({ path, content }, index) => {
        const body =
          content == null
            ? '<small class="danger">文件缺失</small>'
            : content.trim()
              ? `<pre>${esc(content)}</pre>`
              : "<small>尚未填写</small>";
        const section = `${paths([path])}${body}`;
        if (isEvent && index !== docs.length - 1)
          return `<details ${index === 0 && !task.state.steps[id]?.output ? "open" : ""}><summary>${labels[index]}${index ? " · " + esc(path.split("/").at(-2)) : ""}</summary>${section}</details>`;
        return `<h3>${labels[index]}</h3>${section}`;
      })
      .join("");
  }

  function select(value) {
    selected = value;
    render();
    if (matchMedia("(max-width: 880px)").matches) {
      $(value ? "#inspector" : ".board").scrollIntoView({ block: "start" });
    }
  }

  function render() {
    const { name, state, flow } = task;
    const done = Object.values(state.steps).filter((step) => step.status === "succeeded").length;
    const events = task.events.filter((e) => !selected || e[selected.type] === selected.id);
    ctx.workspace.innerHTML = `<header class="bar">
        <h1>${esc(name)}</h1>${taskBadge(task)}
        <small class="task-id" title=".gnf/Tasks/${esc(task.id)}">.gnf/Tasks/${esc(task.id)}</small>
        <small class="completion">已完成 ${done} / ${Object.keys(flow?.events || state.steps).length} 个事件</small>
        ${tool("delete-task", "trash", "删除任务")}
      </header>
      <div class="graph-layout task-layout" id="editor">
        <div class="board"><div id="canvas"></div><div id="zoom" class="floating"></div>
          <div class="flow-tag">${icon("flows")}${esc(flow?.name || task.workflow)}</div>
        </div>
        <aside id="inspector">${selected ? nodeInfo(task, selected) : overview(task)}
          <h3>运行事件</h3><ol class="timeline">${
            events
              .reverse()
              .map(
                (e) => `<li>
            <small>${time(e.time)}</small><div>${esc(e.message || e.type)}</div>
            ${e.artifact ? `<button class="plain" data-art="${esc(e.artifact)}">查看产物说明</button>` : ""}</li>`,
              )
              .join("") || "<small>暂无记录</small>"
          }</ol>
        </aside>
      </div>`;
    $("#delete-task").onclick = async () => {
      const { id, revision } = task;
      if (
        !confirm(
          `确定删除 .gnf/Tasks/${id}？整个任务目录及其中的说明和进度记录都会删除，无法撤销。请先确认没有 Agent 正在写入。`,
        )
      )
        return;
      try {
        await api(url + "?revision=" + revision, "DELETE");
        if (ctx.active()) await ctx.reload();
      } catch (error) {
        report(error);
      }
    };
    if (flow)
      ctx.draw({
        flow,
        mode: "task",
        taskState: state,
        roles: task.roles,
        selected,
        view,
        onViewChange: (value) => (view = value),
        onSelect: select,
      });
    else $("#canvas").textContent = "找不到工作流，请检查项目配置。";
    const panel = $("#documents");
    if (panel) loadDocuments(panel, selected).catch((error) => (panel.textContent = error.message));
    if ($("#task-back")) $("#task-back").onclick = () => select(null);
    for (const button of all("[data-event]"))
      button.onclick = () => select({ type: "event", id: button.dataset.event });
    for (const button of all("[data-art]"))
      button.onclick = () =>
        api(url + "/artifacts/" + button.dataset.art)
          .then((file) => {
            if (button.isConnected) showFile(file.meta.path, file.content);
          })
          .catch(report);
  }

  async function refresh() {
    try {
      const list = await api("tasks");
      if (!ctx.active()) return;
      const latest = list.find((t) => t.id === item?.id);
      if ((!latest && (item || list.length)) || latest?.error !== item?.error) return ctx.reload();
      if (JSON.stringify(list) !== JSON.stringify(ctx.project.tasks)) ctx.updateTasks(list);
      if (!latest || latest.error || task?.revision === latest.revision) return;
      const data = await api(url);
      if (!ctx.active()) return;
      const scroll = $("#inspector")?.scrollTop || 0;
      task = data;
      render();
      $("#inspector").scrollTop = scroll;
    } finally {
      if (ctx.active()) timer = setTimeout(() => refresh().catch(report), 2000);
    }
  }
  ctx.dispose = () => clearTimeout(timer);
  if (!item || item.error)
    ctx.workspace.innerHTML = `<div class="empty">${icon("tasks", 38)}
    <h2>${item ? "无法读取 " + esc(item.id) : "还没有任务"}</h2>
    <p>${esc(item?.error || "选择工作流并填写任务说明，创建后即可在 Agent 会话中按名称执行。")}</p>
    ${item ? "" : `<button class="primary" id="begin">${icon("plus")}新建任务</button>`}</div>`;
  if ($("#begin")) $("#begin").onclick = () => $("#create").click();
  await refresh();
}
