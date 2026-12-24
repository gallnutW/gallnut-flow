import { $, api, dialog, esc, icon, modal, options, toast } from "./ui.js";

export async function author(ctx) {
  const flows = ctx.project.flows.filter((f) => !f.error);
  const form = modal("对话生成工作流", `
    <div class="author-settings">
      <label>操作<select id="target"><option value="">新建工作流</option>
        ${options(flows.map((f) => [f.id, "修改 · " + f.name + " (" + f.id + ")"]))}</select></label>
      <label>本机 Agent<select id="runner" disabled><option>检测中…</option></select></label>
      <label>模型<input id="model" list="models" placeholder="默认模型或输入 ID" maxlength="256">
        <datalist id="models"></datalist></label>
    </div>
    <small>发送时，所选 Agent 会收到对话、角色名称与 ID、工作流 ID 列表及当前流程或草稿。</small>
    <div id="conversation" role="log" aria-label="工作流对话"></div>
    <textarea id="request" rows="3" required autofocus aria-label="工作流需求"></textarea>
    <div class="row author-actions">
      <div class="checks"><label><input id="spec" type="checkbox" checked>工作流生成 Skill<span></span></label>
        <label><input id="shared" type="checkbox">全局保存工作流和新增角色</label></div>
      <button type="submit" class="primary" disabled>发送</button>
    </div>`, null, null, true);
  dialog.classList.add("author");
  const find = (selector) => $(selector, form);
  const target = find("#target"), runner = find("#runner"), model = find("#model");
  const shared = find("#shared");
  const scope = () => shared.checked ? "global" : "project";
  const spec = find("#spec"), input = find("#request"), log = find("#conversation");
  const send = find('[type="submit"]'), error = find('[role="alert"]');
  let history = [], newRoles = [], draft = null, save, busy = false, agents = [];

  function reset() {
    history = [];
    newRoles = [];
    draft = save = null;
    log.replaceChildren();
    shared.checked = ctx.project.scopes.flows[target.value] === "global";
    shared.disabled = !!target.value;
    spec.checked = true;
    spec.disabled = !!target.value;
    find(".checks span").textContent = target.value ? "（修改必选）" : "";
    input.placeholder = target.value ? "例如，在交付前增加人工验收，并列出验收材料。" :
      "例如，先分析需求，再并行开发和撰写文档，最后由我验收。";
    bubble("assistant", target.value ? "想调整哪些步骤？我会保留其他部分，保存后更新原工作流。" :
      "描述交付目标和验收要求。我会按需拆分子事件、补充缺少的角色，不创建角色 Skill。");
  }

  function bubble(role, message) {
    const node = document.createElement("div");
    node.className = role;
    node.textContent = message;
    log.append(node);
    log.scrollTop = log.scrollHeight;
    return node;
  }

  function pending(value) {
    busy = value;
    runner.disabled = send.disabled = busy || !agents.length;
    model.disabled = busy;
    input.readOnly = busy;
    target.disabled = busy || history.length > 0;
    shared.disabled = target.disabled || !!target.value;
    spec.disabled = busy || !!target.value;
    if (save) save.disabled = busy;
    error.textContent = "";
  }

  function preview(flow) {
    save?.remove();
    const tree = document.createElement("ul");
    const groups = new Map();
    for (const event of Object.values(flow.events)) {
      let branch = tree;
      const path = [];
      for (const name of event.parent_path || []) {
        path.push(name);
        const key = JSON.stringify(path);
        if (!groups.has(key)) {
          const item = document.createElement("li");
          item.innerHTML = `<details open><summary>${esc(name)}</summary><ul></ul></details>`;
          branch.append(item);
          groups.set(key, $("ul", item));
        }
        branch = groups.get(key);
      }
      const leaf = document.createElement("li");
      leaf.textContent = `${event.name} · ${event.role || "人工确认"} → ${flow.states[event.to]}`;
      branch.append(leaf);
    }
    const roles = newRoles.map((role) =>
      `<li><strong>${esc(role.name)} · ${esc(role.id)}</strong>${esc(role.prompt)}</li>`).join("");
    const card = bubble("proposal", "");
    card.innerHTML = `<div class="row"><strong>${icon("flows")} ${esc(flow.name)} · ${esc(flow.id)}</strong>
      <button type="button">${icon("save")}${target.value ? "保存修改" : "创建工作流"}</button></div>
      ${roles ? `<h3>同步创建 ${newRoles.length} 个角色（不含 Skill）</h3><ul>${roles}</ul>` : ""}
      <details class="json-preview"><summary>查看 JSON</summary><pre></pre></details>`;
    $(".json-preview", card).before(tree);
    $("pre", card).textContent = JSON.stringify(newRoles.length ? { flow, new_roles: newRoles } : flow, null, 2);
    save = $("button", card);
    save.onclick = async () => {
      pending(true);
      find("#close").disabled = true;
      dialog.oncancel = (event) => event.preventDefault();
      const revision = target.value ? ctx.project.revisions.flows[target.value] : "new";
      try {
        if (newRoles.length) await api("workflow-create", "POST", { scope: scope(), flow, new_roles: newRoles });
        else await api(`flows/${flow.id}?scope=${scope()}&revision=${revision}`, "PUT", flow);
        if (!form.isConnected || !ctx.active()) return;
        dialog.close();
        await ctx.reload(flow.id);
        toast(shared.checked ? "已保存到全局" : "已保存工作流和项目 Skill");
      } catch (e) {
        pending(false);
        error.textContent = e.message;
      } finally {
        find("#close").disabled = false;
        dialog.oncancel = null;
      }
    };
    log.scrollTop = log.scrollHeight;
  }

  target.onchange = reset;
  reset();
  runner.onchange = () => {
    const agent = agents.find((a) => a.id === runner.value);
    model.value = "";
    model.placeholder = agent.default_model || "默认模型或输入 ID";
    find("#models").innerHTML = options(agent.models.map((m) => [m.id, m.label]));
  };
  input.onkeydown = (event) => {
    if (event.key === "Enter" && (event.ctrlKey || event.metaKey) && !event.isComposing) {
      event.preventDefault();
      if (!send.disabled) form.requestSubmit();
    }
  };
  form.onsubmit = async (event) => {
    event.preventDefault();
    const message = input.value.trim();
    if (!message || busy || !agents.length) return;
    pending(true);
    const mine = bubble("user", message);
    const waiting = bubble("assistant", "正在生成工作流…");
    input.value = "";
    try {
      const result = await api("workflow-chat", "POST", {
        scope: scope(), target: target.value, agent: runner.value, model: model.value,
        skill: spec.checked, message, history: history.slice(-12), draft, new_roles: newRoles,
      });
      if (!form.isConnected || !dialog.open) return;
      history.push({ role: "user", message }, { role: "assistant", message: result.message });
      waiting.textContent = result.message;
      if (result.flow) {
        draft = result.flow;
        newRoles = result.new_roles || [];
        preview(draft);
      }
      pending(false);
      log.scrollTop = log.scrollHeight;
    } catch (e) {
      mine.remove();
      waiting.remove();
      input.value = message;
      pending(false);
      error.textContent = e.message;
    }
    input.focus();
  };
  try {
    agents = await api("workflow-agents");
    if (!form.isConnected) return;
    if (!agents.length) throw new Error("未检测到可用 Agent。请安装并登录本机 CLI，或配置 GNF_WORKFLOW_AGENTS 后重启控制台。");
    runner.innerHTML = options(agents.map((a) => [a.id, a.name]));
    runner.onchange();
    pending(false);
  } catch (e) {
    runner.innerHTML = "<option>暂无可用 Agent</option>";
    error.textContent = e.message;
  }
}
