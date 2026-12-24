import { group, inspector as createInspector } from "./inspector.js";
import { $, all, api, badge, esc, icon, report, showFile, taskBadge, tool } from "./ui.js";

const time = (stamp) => esc(stamp?.slice(5, 19).replace("T", " "));
const paths = (files) => files.map((path) => `<small class="path">${esc(path)}</small>`).join("");

function logMessage(message = "") {
  if (message.length <= 72 && !message.includes("\n")) return `<div>${esc(message)}</div>`;
  return `<details><summary>${esc(message.split("\n")[0].slice(0, 48))}…</summary><p>${esc(message)}</p></details>`;
}

function overview(task) {
  const { flow, ready, state, data } = task;
  return `<div class="panel-header">${icon("tasks")}<h2>任务详情</h2></div>
    <section class="status-summary"><h2>${task.started ? "当前状态" : "工作流入口"}</h2>
    ${task.current_states.map((item) => `
      <button class="state-link" data-state="${esc(item.id)}">
        <strong>${esc(item.name)}</strong>
        <small>${item.reached ? "到达于 <time>" + time(item.reached) + "</time>" : "等待 Agent 开始"}</small>
        ${item.missing ? '<span class="danger">状态说明缺失或为空</span>' : `<span>${esc(item.description)}</span>`}
      </button>`).join("")}
    ${ready.length ? "<h3>当前事件</h3>" : ""}
    ${
      ready
        .map(
          (entry) => `<button class="stage-link" data-event="${esc(entry.event)}">
      <span class="row"><strong>${esc(entry.name)}</strong>${badge(entry.status)}</span>
      <small>${esc(entry.from.map((id) => flow.states[id]).join("、"))} → ${esc(flow.states[entry.to])}</small>
      <span>${esc(entry.progress || entry.feedback || entry.prompt)}</span>
      ${entry.updated ? `<small>最后记录 · <time>${time(entry.updated)}</time></small>` : ""}
    </button>`,
        )
        .join("")
    }
    ${state.error ? `<p class="danger">${esc(state.error)}</p>` : ""}
    </section>
    ${group("任务说明", "file", `<p>${esc(data.requirement)}</p>
    ${
      flow && (!task.started || ready.length)
        ? `<details><summary>在 Agent 会话中说</summary><pre>请读取「.gnf/Tasks/${esc(task.id)}/AGENTS.md」，${!task.started ? "执行" : "继续"}该任务。</pre>
      <small>任务目录中的 AGENTS.md 提供工作流和接续指引。</small></details>`
        : ""
    }`)}`;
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
      ? `已到达 · <time>${time(state.reached[id])}</time>`
      : "尚未到达";
  return `<div class="panel-header"><h2>${esc(title)}</h2>${tool("task-back", "back", "返回任务详情")}</div>
    <small>${info}</small>${parents}
    ${!isEvent && event ? `<p>来源事件 · ${esc(event.name)}</p>` : ""}
    ${step?.error ? `<p class="danger">${esc(step.error)}</p>` : ""}
    ${step?.feedback ? `<h3>修改意见</h3><p>${esc(step.feedback)}</p>` : ""}
    ${entry?.progress ? `<div class="handoff"><small>最后记录 · <time>${time(entry.updated)}</time></small>${esc(entry.progress)}</div>` : ""}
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
  const side = createInspector(ctx);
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
    render(true);
    if (matchMedia("(max-width: 880px)").matches) {
      $(value ? "#inspector" : ".board").scrollIntoView({ block: "start" });
    }
  }

  function render(reveal = false) {
    const { name, state, flow } = task;
    const done = Object.values(state.steps).filter((step) => step.status === "succeeded").length;
    const events = task.events.filter((e) => !selected || e[selected.type] === selected.id);
    ctx.workspace.innerHTML = `<header class="bar">
        <h1>${esc(name)}</h1>${taskBadge(task)}
        <small class="task-id" title=".gnf/Tasks/${esc(task.id)}">.gnf/Tasks/${esc(task.id)}</small>
        <small class="completion">已完成 ${done} / ${Object.keys(flow?.events || state.steps).length} 个事件</small>
      </header>
      <div class="graph-layout task-layout" id="editor">
        <div class="board"><div id="canvas"></div><div id="zoom" class="floating"></div>
          <div class="flow-tag">${icon("flows")}<span>${esc(flow?.name || task.workflow)}</span></div>
        </div>
        <aside id="inspector">${selected ? nodeInfo(task, selected) : overview(task)}
          ${group("执行日志", "tasks", `<ol class="timeline">${
            events
              .reverse()
              .map(
                (e) => `<li>
            <time>${time(e.time)}</time>${logMessage(e.message || e.type)}
            ${e.artifact ? `<button class="plain" data-art="${esc(e.artifact)}">查看产物说明</button>` : ""}</li>`,
              )
              .join("") || "<small>暂无记录</small>"
          }</ol>`)}
        </aside>
      </div>`;
    side.mount();
    if (flow)
      ctx.draw({
        flow,
        mode: "task",
        taskState: { ...state, current: task.current_states.map((item) => item.id) },
        roles: task.roles,
        selected,
        view,
        onViewChange: (value) => (view = value),
        onSelect: select,
      });
    else $("#canvas").textContent = "找不到工作流，请检查项目配置。";
    side.bind(reveal);
    const panel = $("#documents");
    if (panel) loadDocuments(panel, selected).catch((error) => (panel.textContent = error.message));
    if ($("#task-back")) $("#task-back").onclick = () => select(null);
    for (const button of all(".state-link[data-state]"))
      button.onclick = () => select({ type: "state", id: button.dataset.state });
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
      if (!latest || latest.error) return;
      if (task?.revision === latest.revision && task.position_revision === latest.position_revision) return;
      const data = await api(url);
      if (!ctx.active()) return;
      const scroll = $("#inspector")?.scrollTop || 0;
      if (task && task.data.instance !== data.data.instance) selected = view = null;
      task = data;
      if (task.flow) {
        for (const state of task.current_states) task.flow.states[state.id] = state.name;
      }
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
    <p>${esc(item?.error || "向 Agent 描述新需求，选择工作流后即可在这里查看进展。")}</p></div>`;
  await refresh();
}
