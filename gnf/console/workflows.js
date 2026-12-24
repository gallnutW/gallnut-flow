import { group, inspector as createInspector } from "./inspector.js";
import { $, all, api, array, esc, icon, options, parseSource, report, tool } from "./ui.js";

function nextId(map, prefix) {
  let i = 1;
  while (Object.hasOwn(map, prefix + i)) i++;
  return prefix + i;
}

function setSources(event, sources) {
  const ids = [...new Set(sources)];
  event.from = ids.length === 1 ? ids[0] : ids;
}

export function workflows(ctx, flow) {
  const roles = ctx.project.roles.filter((r) => !r.error);
  let selected = Object.keys(flow.events).length ? { type: "event", id: Object.keys(flow.events)[0] } : null;
  let errors = [],
    view,
    timer,
    version = 0,
    source = false;
  const side = createInspector(ctx);
  const editor = $("#editor");
  const states = () => Object.entries(flow.states);
  const stateSelect = (key, label, value) => `<label>${label}<select data-prop="${key}">
    ${options(states(), value)}</select></label>`;

  function canvas() {
    ctx.draw({
      flow,
      roles,
      selected,
      errors,
      view,
      onViewChange: (next) => (view = next),
      onSelect: (value) => {
        selected = value;
        canvas();
        inspector();
      },
      onMove(kind, id, x, y) {
        flow.layout ??= {};
        (flow.layout[kind + "s"] ??= {})[id] = { x, y };
        ctx.change();
      },
      onConnect: connect,
      onQuickAddAfter: insert,
      onQuickDelete: remove,
    });
  }

  const validateFlow = (value) => api(`flows/validate?scope=${$("#scope").value}`, "POST", value);
  $("#scope").addEventListener("change", () => {
    if (!source) validate();
  });

  function validate() {
    clearTimeout(timer);
    const request = ++version;
    $("#validation").textContent = "校验中…";
    timer = setTimeout(async () => {
      try {
        const result = await validateFlow(flow);
        if (!ctx.active() || source || request !== version) return;
        errors = result.errors;
        const status = $("#validation");
        status.className = errors.length ? "plain problem" : "plain valid";
        status.textContent = errors.length ? errors[0].message : "校验通过";
        status.title = errors.map((e) => e.message).join("\n");
        all(".fc-node").forEach((el) =>
          el.classList.toggle(
            "invalid",
            errors.some((error) => error[el.dataset.kind] === el.dataset.id),
          ),
        );
      } catch (error) {
        report(error);
      }
    }, 180);
  }

  function changed(refit = false) {
    ctx.change();
    if (refit) view = undefined;
    canvas();
    inspector();
    validate();
  }

  function inspector() {
    const panel = $("#inspector");
    const id = selected?.id;
    const event = selected?.type === "event" ? flow.events[id] : null;
    const name = event ? event.name : selected ? flow.states[id] : flow.name;
    const title = event ? "事件属性" : selected ? "状态属性" : "工作流属性";
    const sources = array(event?.from);
    panel.innerHTML = `<div class="panel-header">${icon("settings")}<h2>${title}</h2>
      <small>${esc(name)}</small>
      ${selected ? tool("deselect", "close", "返回工作流属性") : ""}</div>
      ${group("基本信息", "file", `<div class="split">
      <label>名称<input id="name" value="${esc(name)}"></label>
      <label>标识 ID<input value="${esc(id ?? flow.id)}" readonly></label></div>`)}
      ${
        event
          ? `${group("执行设置", "bot", `${event.parent_path?.length ? `<small>所属事件 · ${esc(event.parent_path.join(" / "))}</small>` : ""}
        <div class="execution"><label>事件类型<select data-prop="type">${options(
              [
                ["role", "角色执行"],
                ["human", "人工确认"],
              ],
              event.type,
            )}</select></label>
        ${
          event.type === "role"
            ? `<label>执行角色<select data-prop="role">
          ${options([["", "请选择角色"], ...roles.map((r) => [r.id, r.name + (ctx.project.scopes.roles[r.id] === "global" ? "（全局）" : "（项目）")])], event.role)}</select></label>`
            : ""
        }
        </div><label>事件说明<textarea rows="4" data-prop="prompt" placeholder="写明要做什么、要查阅哪些资料、应如何交接">${esc(event.prompt)}</textarea></label>`)}
        ${group("流转关系", "flows", `<fieldset><legend>前置状态</legend><div class="checks">${states()
          .filter(([key]) => key !== event.to)
          .map(
            ([key, name]) =>
              `<label><input type="checkbox" value="${esc(key)}" ${sources.includes(key) ? "checked" : ""}>${esc(name)}</label>`,
          )
          .join("")}</div></fieldset>
        ${stateSelect("to", "目标状态", event.to)}`)}
        ${group("输入与输出", "skill", `<div class="io-paths"><small>角色先读</small><code>Events/${esc(id)}.md</code>
        <small>输入</small>${sources.map((sid) => `<code>States/${esc(sid)}/产物说明.md</code>`).join("")}
        <small>输出</small><code>States/${esc(event.to)}/产物说明.md</code></div>`, false)}
        <button class="danger plain" id="remove">${icon("trash")}删除事件</button>`
          : selected
            ? `${group("状态设置", "circle", `<label>状态说明<textarea id="state-description" rows="4" placeholder="描述到达此状态时应满足的条件">${esc(flow.state_descriptions?.[id])}</textarea></label>
          <div class="io-paths"><small>任务中的状态文件</small><code>States/${esc(id)}/状态说明.md</code><code>States/${esc(id)}/产物说明.md</code></div>`)}
          <button id="insert">${icon("plus")}插入后续步骤</button>
          ${id !== flow.initial && id !== flow.terminal ? '<button class="danger plain" id="remove">删除状态</button>' : ""}`
            : group("流转关系", "flows", `${stateSelect("initial", "入口状态", flow.initial)}${stateSelect("terminal", "出口状态", flow.terminal)}
          <small>${esc(ctx.project.scopes.flows[flow.id] === "global" ? ctx.project.global_flow_dir : ctx.project.flow_dir)}/${esc(flow.id)}.json</small>`)
      }`;
    side.bind(true);
    if (selected)
      $("#deselect").onclick = () => {
        selected = null;
        inspector();
        canvas();
      };
    if ($("#state-description"))
      $("#state-description").oninput = (e) => {
        (flow.state_descriptions ??= {})[id] = e.target.value;
        ctx.change();
      };
    $("#name").oninput = (e) => {
      const value = e.target.value;
      $(".panel-header small").textContent = value;
      if (event) event.name = value;
      else if (selected) flow.states[id] = value;
      else {
        flow.name = value;
        $("#flow-title").textContent = value || flow.id;
      }
      ctx.change();
      canvas();
    };
    for (const input of all("[data-prop]", panel)) {
      input.oninput = () => {
        const key = input.dataset.prop;
        (event || flow)[key] = input.value;
        if (key === "prompt") return ctx.change();
        if (key === "type") {
          if (event.type === "role") event.role = roles[0]?.id || "";
          else delete event.role;
        }
        changed();
      };
    }
    for (const input of all(".checks input", panel)) {
      input.onchange = () => {
        setSources(
          event,
          all(".checks input:checked", panel).map((el) => el.value),
        );
        changed(true);
      };
    }
    if ($("#remove")) $("#remove").onclick = () => remove(selected.type, id);
    if ($("#insert")) $("#insert").onclick = () => insert(id);
  }

  function addState() {
    const id = nextId(flow.states, "state");
    flow.states[id] = "新状态";
    return id;
  }

  function addEvent(from, to) {
    const id = nextId(flow.events, "event");
    flow.events[id] = { name: "新事件", type: "human", from, to };
    selected = { type: "event", id };
  }

  function insert(from) {
    const to = addState();
    const events = Object.values(flow.events);
    const parents = events.find((e) => e.to === from)?.parent_path || [];
    const next = events.filter((e) => array(e.from).includes(from));
    const shared = [];
    for (const name of parents) {
      if (!next.length || !next.every((e) => e.parent_path?.[shared.length] === name)) break;
      shared.push(name);
    }
    for (const event of Object.values(flow.events)) {
      setSources(
        event,
        array(event.from).map((s) => (s === from ? to : s)),
      );
    }
    if (flow.terminal === from) flow.terminal = to;
    addEvent(from, to);
    if (shared.length) flow.events[selected.id].parent_path = shared;
    changed(true);
  }

  function connect({ kind, from, to, eventId, x, y }) {
    if (kind === "state-to-state") addEvent(from, to);
    if (kind === "state-to-empty") {
      to = addState();
      if (flow.terminal === from) flow.terminal = to;
      flow.layout ??= {};
      (flow.layout.states ??= {})[to] = { x, y };
      addEvent(from, to);
    }
    if (eventId) {
      const event = flow.events[eventId];
      if (kind === "state-to-event") setSources(event, [...array(event.from), from]);
      if (kind === "event-to-state") event.to = to;
      selected = { type: "event", id: eventId };
    }
    changed(true);
  }

  function remove(type, id) {
    if (type === "state") {
      if (id === flow.initial || id === flow.terminal) return;
      if (!confirm("删除此状态及其入口事件，并将后续事件接到前置状态？")) return;
      delete flow.state_descriptions?.[id];
      const parents = [];
      for (const [key, event] of Object.entries(flow.events)) {
        if (event.to !== id) continue;
        parents.push(...array(event.from));
        delete flow.events[key];
        delete flow.layout?.events?.[key];
      }
      for (const event of Object.values(flow.events)) {
        setSources(
          event,
          array(event.from).flatMap((key) => (key === id ? parents : [key])),
        );
      }
    } else if (!confirm("删除此事件？两端的状态将保留。")) return;
    delete flow[type + "s"][id];
    delete flow.layout?.[type + "s"]?.[id];
    selected = null;
    changed(true);
  }

  function render() {
    editor.className = "graph-layout";
    editor.innerHTML = `<div class="board">
      <div id="canvas"></div>
      <div class="floating add">
        <button class="plain" id="state">${icon("circle")}添加状态</button>
        <button class="plain" id="event">${icon("event")}添加事件</button>
        <button class="plain" id="arrange" title="重排全部节点">${icon("layout")}自动布局</button>
      </div>
      <div class="floating" id="zoom"></div>
      <button class="plain" id="validation"></button>
      </div><aside id="inspector"></aside>`;
    side.mount();
    $("#state").onclick = () => {
      selected = { type: "state", id: addState() };
      changed(true);
    };
    $("#event").onclick = () => {
      const from = selected?.type === "state" ? selected.id : flow.initial;
      const to = Object.keys(flow.states).find(
        (id) => id !== flow.initial && id !== from && !Object.values(flow.events).some((event) => event.to === id),
      );
      if (to) {
        addEvent(from, to);
        changed(true);
      } else insert(from);
    };
    $("#arrange").onclick = () => {
      delete flow.layout;
      changed(true);
    };
    $("#validation").onclick = () => {
      const error = errors[0];
      if (!error) return;
      selected = error.event
        ? { type: "event", id: error.event }
        : error.state
          ? { type: "state", id: error.state }
          : null;
      view = undefined;
      canvas();
      inspector();
    };
    canvas();
    inspector();
    validate();
  }

  async function checked(value) {
    const result = await validateFlow(value);
    if (!result.valid) throw new Error(result.errors.map((error) => error.message).join("；"));
    return value;
  }

  $("#source").onclick = async () => {
    if (source) {
      try {
        flow = await checked(parseSource($("#json").value, ctx.key));
        if (!ctx.active()) return;
        selected = null;
        view = undefined;
        source = false;
        $("#flow-title").textContent = flow.name || flow.id;
        $("#source").innerHTML = icon("code") + "JSON";
        render();
      } catch (error) {
        report(error);
      }
    } else {
      source = true;
      $("#source").innerHTML = icon("flows") + "流程图";
      editor.className = "source";
      editor.innerHTML = `<textarea id="json" aria-label="工作流 JSON" spellcheck="false">${esc(JSON.stringify(flow, null, 2))}</textarea>`;
      $("#json").oninput = ctx.change;
    }
  };
  $("h1").innerHTML =
    `<button class="plain" id="flow-name" title="工作流属性"><span id="flow-title">${esc(flow.name)}</span>${icon("edit", 15)}</button>`;
  $("h1").onclick = () => {
    if (source) return;
    selected = null;
    inspector();
    canvas();
    $("#name").closest("details").open = true;
    $("#name").focus();
  };
  ctx.commit = async () => ctx.save(await checked(source ? parseSource($("#json").value, ctx.key) : flow));
  ctx.dispose = () => clearTimeout(timer);
  render();
}
