import { author } from "./author.js";
import { $, all, api, taskBadge, esc, icon, idInput, modal, report, showFile, toast, tool } from "./ui.js";
import { workflows } from "./workflows.js";
import { roles } from "./roles.js";
import { tasks } from "./tasks.js";

const pages = { tasks, flows: workflows, roles };
const labels = { tasks: "任务", flows: "工作流", roles: "角色" };
const selected = {};
const scopeOptions = '<option value="project">仅本项目</option><option value="global">全局共享</option>';
const workspace = $("#workspace");
let current,
  project,
  generation = 0,
  resizeTimer;

function rail(tab, key) {
  const list = project[tab];
  $("#rail").innerHTML = `<div class="rail-title"><h2>${labels[tab]}</h2>
    ${tab === "tasks" ? "<small>只读</small>" : `<button class="plain" id="create" title="新建${labels[tab]}">${icon("plus")}新建</button>`}</div>
    ${tab === "flows" ? `<button id="author">${icon("bot")}对话生成工作流</button>` : ""}
    <div class="items">${list
      .map(
        (item) => `<button class="item" data-id="${esc(item.id)}"
      aria-current="${item.id === key}">
      ${icon(tab === "roles" ? "user" : tab, 16)}
      <span><strong>${esc(item.name)}</strong><small>${tab === "tasks" ? "" : project.scopes[tab][item.id] === "global" ? "全局 · " : "项目 · "}${esc(tab === "tasks" && item.id === item.name ? item.workflow : item.id)}</small></span>
      ${item.error ? '<span class="danger">!</span>' : tab === "tasks" ? taskBadge(item) : ""}
    </button>`,
      )
      .join("")}</div>
    <div class="local">${icon("lock", 16)}仅本机访问</div>`;
  all(".item").forEach((button) => (button.onclick = () => openPage(tab, button.dataset.id)));
  if (tab !== "tasks") $("#create").onclick = () => create(tab);
  if (tab === "flows") $("#author").onclick = () => {
    if (current.dirty) return toast("请先保存当前修改，再打开工作流对话", true);
    author(current);
  };
}

function create(tab) {
  if (!canLeave()) return;
  modal(
    "新建" + labels[tab],
    `<label>名称<input name="name" required autofocus></label>${idInput()}<label>保存范围<select name="scope">${scopeOptions}</select></label>`,
    "创建",
    async ({ scope, ...data }) => {
      const payload =
        tab === "flows"
          ? {
              ...data,
              schema_version: 1,
              initial: "start",
              terminal: "done",
              states: { start: "开始", done: "完成" },
              events: { confirm: { name: "人工确认", type: "human", from: "start", to: "done" } },
            }
          : { ...data, runner: "current", model: "", prompt: "" };
      await api(`${tab}/${encodeURIComponent(data.id)}?scope=${scope}&revision=new`, "PUT", payload);
      await openPage(tab, data.id, true);
    },
  );
}

function canLeave() {
  return !current?.dirty || confirm("有未保存的修改，放弃这些修改？");
}

async function openPage(tab, key = selected[tab], force = false) {
  if (!force && !canLeave()) return;
  const request = ++generation;
  try {
    const data = await api("overview?limit=0");
    if (request !== generation) return;
    current?.dispose?.();
    project = data;
    const item = data[tab].find((x) => x.id === key) || data[tab][0];
    key = selected[tab] = item?.id;
    history.replaceState(null, "", "#" + tab);
    $("#project").innerHTML = `${icon("folder")}<span>${esc(data.project)}</span>`;
    all("[data-tab]").forEach((button) => button.setAttribute("aria-current", button.dataset.tab === tab));
    rail(tab, key);
    workspace.replaceChildren();
    const original = data.scopes[tab]?.[key];
    const ctx = (current = {
      tab,
      key,
      project,
      workspace,
      openPage,
      draw,
      active: () => current === ctx,
      reload: (id) => openPage(tab, id ?? key, true),
      change() {
        ctx.dirty = true;
        $("#save").disabled = false;
        $("#saved").textContent = "未保存";
      },
      async save(value) {
        const scope = $("#scope").value;
        const promote = original === "project" && scope === "global";
        if (promote && !confirm("将此配置移到全局，供所有项目共享？当前项目将直接使用全局版本。")) return;
        const revision = original === "global" && scope === "project" ? "new" : data.revisions[tab][key];
        await api(`${tab}/${key}?scope=${scope}&revision=${revision}${promote ? "&promote=1" : ""}`, "PUT", value);
        if (!ctx.active()) return;
        toast(scope === "global" ? "已保存到全局，所有项目可用" : "已保存到当前项目");
        await ctx.reload();
      },
      updateTasks(list) {
        const { scrollLeft, scrollTop } = $(".items");
        project.tasks = list;
        rail(tab, key);
        $(".items").scrollTo(scrollLeft, scrollTop);
      },
    });
    if (tab === "tasks") {
      await tasks(ctx, item);
      return;
    }
    if (!item || item.error) {
      workspace.innerHTML = `<div class="empty">${icon(tab, 38)}
        <h2>${item ? "无法读取 " + esc(key) : "还没有" + labels[tab]}</h2>
        <p>${esc(item?.error || "新建配置或将 JSON 文件放入项目目录。")}</p>
        <button class="primary" id="begin">${icon("plus")}新建${labels[tab]}</button></div>`;
      $("#begin").onclick = () => create(tab);
      return;
    }
    workspace.innerHTML = `<header class="bar">
        <h1>${esc(item.name)}</h1><span id="saved">已保存</span>
        <div class="tools">
          <select id="scope" aria-label="保存范围" title="保存范围">${scopeOptions}</select>
          <button id="source">${icon("code")}JSON</button>
          ${tool("delete", "trash", "删除" + labels[tab])}
          <button class="primary" id="save" disabled>${icon("save")}保存</button>
        </div></header><div id="editor"></div>`;
    $("#scope").value = original;
    $("#scope").onchange = () => {
      ctx.change();
      $("#saved").textContent = $("#scope").value === original ? "未保存" :
        original === "global" ? "另存为项目副本" : "转为全局";
    };
    $("#delete").onclick = async () => {
      if (!confirm(`${original === "global" ? "删除将影响所有项目。" : ""}确定删除${labels[tab]}「${item.name}」及其配置文件？`)) return;
      try {
        await api(`${tab}/${key}?scope=${original}&revision=${data.revisions[tab][key]}`, "DELETE");
        await ctx.reload();
      } catch (error) {
        report(error);
      }
    };
    $("#save").onclick = async () => {
      try {
        await ctx.commit();
      } catch (error) {
        report(error);
      }
    };
    await pages[tab](ctx, structuredClone(item));
  } catch (error) {
    if (request === generation) report(error);
  }
}

// The editor and the read-only task view share the same geometry and controls.
function draw(opts) {
  const host = $("#canvas");
  const controls = $("#zoom");
  controls.innerHTML = `${tool("out", "minus", "缩小")}<span></span>${tool("in", "plus", "放大")}
    ${tool("fit", "fit", "适应画布")}`;
  const graph = FlowCanvas.mount(host, {
    ...opts,
    icon,
    onViewChange(view) {
      $("span", controls).textContent = Math.round(100 * view.zoom) + "%";
      opts.onViewChange?.(view);
    },
  });
  current.fit = graph.fitView;
  $("#fit").onclick = graph.fitView;
  $("#in").onclick = () => graph.setZoom(graph.getZoom() * 1.2);
  $("#out").onclick = () => graph.setZoom(graph.getZoom() / 1.2);
  if (!opts.view) graph.fitView();
  else $("span", controls).textContent = Math.round(100 * opts.view.zoom) + "%";
  return graph;
}

async function projectFiles() {
  const files = await api("project");
  const groups = [
    ["工作流与角色配置、Skills", files.workflow],
    ["项目配置", files.configs],
    ["文档", files.docs],
    [
      "项目中的 Skills",
      files.detected_skills.map((s) => ({ path: s.kind === "dir" ? s.path + "/" + s.main_file : s.path })),
    ],
  ];
  modal(
    files.root,
    groups
      .filter(([, list]) => list.length)
      .map(
        ([name, list]) =>
          `<h3>${name}</h3>${list
            .map(
              (file) => `<button type="button" class="file" data-path="${esc(file.path)}">
      ${icon("file")}${esc(file.path)}</button>`,
            )
            .join("")}`,
      )
      .join("") || "未找到可读取的项目文件",
  );
  all("[data-path]").forEach(
    (button) =>
      (button.onclick = async () => {
        try {
          const file = await api("project/file?path=" + encodeURIComponent(button.dataset.path));
          showFile(file.path, file.content);
          $(".modal-body").insertAdjacentHTML(
            "afterbegin",
            '<button type="button" id="back">返回文件列表</button>',
          );
          $("#back").onclick = () => projectFiles().catch(report);
        } catch (error) {
          report(error);
        }
      }),
  );
}

for (const button of all("[data-tab]")) {
  button.insertAdjacentHTML("afterbegin", icon(button.dataset.tab, 18));
  button.onclick = () => openPage(button.dataset.tab);
}
$("#reload").innerHTML = icon("refresh");
$("#reload").onclick = () => openPage(current?.tab || "flows");
$("#project").onclick = () => projectFiles().catch(report);
window.addEventListener("resize", () => {
  clearTimeout(resizeTimer);
  resizeTimer = setTimeout(() => {
    if ($("#canvas")) current.fit?.();
  }, 120);
});
window.addEventListener("beforeunload", (event) => {
  if (current?.dirty) {
    event.preventDefault();
    event.returnValue = "";
  }
});
window.addEventListener("keydown", (event) => {
  if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "s" && !$("dialog").open) {
    event.preventDefault();
    $("#save")?.click();
  }
});
const initial = location.hash.slice(1);
openPage(Object.hasOwn(pages, initial) ? initial : "flows");
