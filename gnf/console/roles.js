import { $, all, api, esc, icon, idInput, modal, options, parseSource, report } from "./ui.js";

const current = { id: "current", name: "当前会话", models: [], efforts: [] };
const fallback = [current, ...["codex", "claude", "agy"].map((id) => ({ id, name: id, models: [], efforts: [] }))];
const levels = {
  none: "无",
  minimal: "极低",
  low: "低",
  medium: "中",
  high: "高",
  xhigh: "很高",
  max: "最高",
  ultra: "超高",
  persistent: "持续",
};
const label = (value) => (levels[value] ? `${levels[value]} (${value})` : value);

export function roles(ctx, role) {
  let agents = fallback,
    probe = 0,
    source = false,
    custom = false;
  const root = $("#editor");
  const agent = () => agents.find((a) => a.id === role.runner);
  const skills = () => ctx.project.skills;

  async function discover(refresh = false) {
    const seq = ++probe;
    $("#probe").disabled = true;
    $("#agent-status").textContent = "正在检测本机 Agent…";
    try {
      const result = await api("agents" + (refresh ? "?refresh=1" : ""));
      if (!ctx.active() || seq !== probe || source) return;
      agents = result.agents.sort((a, b) => Number(b.installed) - Number(a.installed));
      agents.unshift(current);
      runnerFields();
    } catch (error) {
      if (ctx.active() && !source) $("#agent-status").textContent = "检测失败，可手动指定模型";
      report(error);
    } finally {
      if (ctx.active() && !source && seq === probe) $("#probe").disabled = false;
    }
  }

  function effortField() {
    const runner = agent();
    const model = runner.models.find((m) => m.id === (role.model || runner.default_model));
    const efforts = [...(model?.efforts ?? runner.efforts)];
    if (role.effort && !efforts.includes(role.effort)) efforts.push(role.effort);
    const current = runner.default_effort || model?.default_effort;
    const choices = [
      ["", current ? "默认 · " + label(current) : "使用 Agent 默认值"],
      ...efforts.map((v) => [v, label(v)]),
    ];
    const input = $("#effort");
    input.innerHTML = options(choices, role.effort || "");
    input.disabled = !efforts.length;
    input.onchange = () => {
      if (input.value) role.effort = input.value;
      else delete role.effort;
      ctx.change();
    };
  }

  function runnerFields() {
    const runner = agent();
    const models = runner.models.map((m) => [m.id, m.label || m.id]);
    if (role.model && !models.some(([id]) => id === role.model)) models.unshift([role.model, role.model]);
    const defaults = runner.default_model ? "默认 · " + runner.default_model : "使用 Agent 默认值";
    $("#agent-fields").innerHTML = `<label>本机 Agent<select id="runner">${options(
      agents.map((a) => [a.id, a.name + (a.installed === false ? "（未安装）" : "")]),
      role.runner,
    )}</select></label>
      <label>模型<select id="model">${options([["", defaults], ...models, ["__custom", "手动输入…"]], custom ? "__custom" : role.model)}</select></label>
      <label>思考强度<select id="effort"></select></label>
      ${custom ? `<label class="full">模型标识<input id="custom" value="${esc(role.model)}"></label>` : ""}`;
    if (runner.id === "current") {
      $("#agent-status").textContent = "使用调用工作流的 Agent 及其当前设置。";
      $("#model").disabled = true;
    } else if (runner.installed !== undefined) {
      $("#agent-status").textContent = runner.installed
        ? (runner.version || runner.name) + " · " + runner.path
        : "本机未检测到该 Agent，仍可由当前会话执行。";
    }
    $("#runner").onchange = (e) => {
      role.runner = e.target.value;
      role.model = "";
      delete role.effort;
      custom = false;
      ctx.change();
      runnerFields();
    };
    $("#model").onchange = (e) => {
      custom = e.target.value === "__custom";
      role.model = custom ? "" : e.target.value;
      delete role.effort;
      ctx.change();
      runnerFields();
      $("#custom")?.focus();
    };
    if (custom)
      $("#custom").oninput = (e) => {
        role.model = e.target.value;
        delete role.effort;
        ctx.change();
        effortField();
      };
    effortField();
  }

  async function updateSkills() {
    ctx.project.skills = await api("skills");
    if (ctx.active() && !source) renderSkills();
  }

  function renderSkills() {
    const choices = [...skills()];
    for (const id of role.skills || []) {
      if (!choices.some((s) => s.id === id))
        choices.push({ id, name: id, missing: true, description: "未找到文件，请取消挂载或重新上传" });
    }
    $("#skills").innerHTML =
      choices
        .map(
          (s) => `<div class="skill-row">
      <label><input type="checkbox" value="${esc(s.id)}" ${role.skills?.includes(s.id) ? "checked" : ""}>
        <span><strong>${esc(s.name)}</strong><small>${esc(s.description || s.path)}</small></span>
      </label>${s.missing ? "" : `<button class="plain" data-skill="${esc(s.id)}">查看</button>`}</div>`,
        )
        .join("") ||
      `<p class="blank">${icon("skill", 26)}还没有可挂载的技能，可上传文件或从项目导入。</p>`;
    for (const input of all("#skills input"))
      input.onchange = () => {
        role.skills = all("#skills input:checked").map((el) => el.value);
        ctx.change();
      };
    for (const button of all("[data-skill]")) button.onclick = () => editSkill(button.dataset.skill).catch(report);
  }

  async function editSkill(id, file = "") {
    const item = await api(`skills/${id}?file=${encodeURIComponent(file)}`);
    modal(
      item.path,
      `${
        item.kind === "dir"
          ? `<label>文件<select id="file">${options(
              item.files.map((f) => [f.path, f.path]),
              item.file,
            )}</select></label>`
          : ""
      }
      <textarea class="code" name="content" aria-label="技能内容" rows="15">${esc(item.content)}</textarea>
      <button type="button" id="drop-skill" class="plain danger">删除整个 Skill</button>`,
      "保存文件",
      async (data) => {
        await api("skills/" + id, "PUT", { ...data, file: item.file });
        await updateSkills();
      },
      true,
    );
    if ($("#file")) $("#file").onchange = (e) => editSkill(id, e.target.value).catch(report);
    $("#drop-skill").onclick = async () => {
      if (!confirm("确定删除 " + item.path + " 及其全部内容？")) return;
      try {
        await api("skills/" + id, "DELETE");
        $("dialog").close();
        await updateSkills();
      } catch (error) {
        report(error);
      }
    };
  }

  function upload(files, folder) {
    if (!files.length) return;
    const name = folder ? files[0].webkitRelativePath.split("/")[0] : files[0].name.replace(/\.[^.]+$/, "");
    const suggested = name
      .replace(/[^a-zA-Z0-9_-]+/g, "-")
      .replace(/^[-_]+|[-_]+$/g, "")
      .slice(0, 80);
    modal(
      "上传 Skill",
      `<small>${esc(name)} · ${files.length} 个文件</small>${idInput(suggested)}`,
      "上传",
      async ({ id }) => {
        if (skills().some((s) => s.id === id)) throw new Error("此 ID 已存在，请换一个标识");
        const body = folder
          ? {
              files: await Promise.all(
                files.map(async (f) => ({
                  path: f.webkitRelativePath.split("/").slice(1).join("/"),
                  content: await f.text(),
                })),
              ),
            }
          : { filename: files[0].name, content: await files[0].text() };
        await api("skills/" + encodeURIComponent(id) + "?create=1", "PUT", body);
        await updateSkills();
      },
    );
  }

  async function importSkill() {
    const data = await api("project");
    const list = data.detected_skills;
    if (!list.length) {
      modal("从项目导入", "<p>在 .agents/skills、.claude/skills 和 .codex/skills 中未发现可导入的技能。</p>");
      return;
    }
    modal(
      "从项目导入",
      `<label>项目中的 Skills<select name="source">${options(list.map((s) => [s.source, s.path]))}</select></label>
      ${idInput(list[0].id)}`,
      "导入",
      async (data) => {
        await api("skills/import?create=1", "POST", data);
        await updateSkills();
      },
    );
    $('[name="source"]').onchange = (e) => ($('[name="id"]').value = list[e.target.selectedIndex].id);
  }

  function render() {
    root.className = "role-layout";
    root.innerHTML = `<div class="role-form">
      <h2>角色配置</h2>
      <div class="split"><label>角色名称<input id="name" value="${esc(role.name)}"></label>
        <label>标识 ID<input value="${esc(role.id)}" readonly></label></div>
      <label>角色提示词<textarea rows="6" id="prompt" placeholder="描述这个角色的职责、工作方式和交付要求">${esc(role.prompt)}</textarea></label>
      <div class="row"><h2>执行偏好</h2>
        <button class="plain" id="probe">${icon("refresh", 15)}重新检测</button></div>
      <small>由当前会话执行角色职责。以下偏好随任务交给 Agent，gnf 不会启动其他 CLI。</small><div id="agent-fields"></div><small id="agent-status"></small>
      <section class="skills-panel">
        <h2>Skills</h2><small>${esc(ctx.project.skill_dir)}/</small>
        <div id="skills"></div>
        <details class="skill-actions"><summary>${icon("plus", 16)}添加 Skill</summary>
        <div class="actions">
          <button id="upload">${icon("upload", 15)}上传文件</button><button id="folder">上传文件夹</button>
          <button class="plain" id="import">从项目导入</button>
        </div></details>
        <input type="file" hidden id="single" accept=".md,.txt,.json,.yaml,.yml">
        <input type="file" hidden id="directory" webkitdirectory multiple>
      </section></div>`;
    $("#name").oninput = (e) => {
      role.name = e.target.value;
      $("h1").textContent = role.name;
      ctx.change();
    };
    $("#prompt").oninput = (e) => {
      role.prompt = e.target.value;
      ctx.change();
    };
    $("#probe").onclick = () => discover(true);
    $("#upload").onclick = () => $("#single").click();
    $("#folder").onclick = () => $("#directory").click();
    for (const input of all('input[type="file"]'))
      input.onchange = () => {
        upload([...input.files], input.id === "directory");
        input.value = "";
      };
    $("#import").onclick = () => importSkill().catch(report);
    renderSkills();
    runnerFields();
    discover();
  }

  $("#source").onclick = () => {
    if (source) {
      try {
        const value = parseSource($("#json").value, ctx.key);
        if (!agents.some((a) => a.id === value.runner) || (value.skills && !Array.isArray(value.skills))) {
          throw new Error("请检查 runner 和 skills 配置");
        }
        role = value;
        source = custom = false;
        $("h1").textContent = role.name || role.id;
        $("#source").innerHTML = icon("code") + "JSON";
        render();
      } catch (error) {
        report(error);
      }
    } else {
      source = true;
      $("#source").innerHTML = icon("edit") + "表单";
      root.className = "source";
      root.innerHTML = `<textarea id="json" aria-label="角色 JSON" spellcheck="false">${esc(JSON.stringify(role, null, 2))}</textarea>`;
      $("#json").oninput = ctx.change;
    }
  };
  ctx.commit = () => ctx.save(source ? parseSource($("#json").value, ctx.key) : role);
  render();
}
