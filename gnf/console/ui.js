export const $ = (selector, root = document) => root.querySelector(selector);
export const all = (selector, root = document) => [...root.querySelectorAll(selector)];
export const esc = (value) =>
  String(value ?? "").replace(
    /[&<>"']/g,
    (c) =>
      ({
        "&": "&amp;",
        "<": "&lt;",
        ">": "&gt;",
        '"': "&quot;",
        "'": "&#39;",
      })[c],
  );
export const array = (value) => (Array.isArray(value) ? value : value ? [value] : []);
export const statuses = {
  draft: "未开始",
  pending: "待执行",
  waiting: "待确认",
  running: "待处理",
  ready: "待处理",
  in_progress: "进行中",
  paused: "已暂停",
  failed: "失败",
  cancelled: "已取消",
  succeeded: "已完成",
};
export const badge = (value) => `<span class="badge ${esc(value)}">${esc(statuses[value] || value)}</span>`;
export function taskBadge(task) {
  const label = task.current_states.map((state) => state.name).join("、") || "状态不可用";
  const title = task.started || !task.current_states.length ? label : "入口 · " + label;
  return `<span class="badge position ${esc(task.status)}" title="${esc(title)}"><span>${esc(title)}</span></span>`;
}
export const options = (pairs, current) =>
  pairs
    .map(([id, name]) => `<option value="${esc(id)}" ${current === id ? "selected" : ""}>${esc(name)}</option>`)
    .join("");
export const idInput = (id = "") => `<label>标识 ID<input name="id" value="${esc(id)}" required maxlength="80"
  pattern="[a-zA-Z0-9][a-zA-Z0-9_\\-]*" placeholder="使用字母、数字、短横线或下划线"></label>`;

const icons = {
  panel: "M3 4h18v16H3zM15 4v16",
  down: "m6 9 6 6 6-6",
  lock: "M5 10h14v11H5zM8 10V7a4 4 0 0 1 8 0v3",
  settings: "M3 7h5m4 0h9M3 17h10m4 0h4M8 5h4v4H8zM13 15h4v4h-4z",
  tasks: "M8 5H5v16h14V5h-3M9 3h6v4H9zM8 13l3 3 5-6",
  flows: "M9 2h6v5H9zM3 16h6v5H3zM15 16h6v5h-6zM12 7v4M6 16v-5h12v5",
  roles:
    "M16 21v-2a4 4 0 0 0-4-4H7a4 4 0 0 0-4 4v2M13.5 7a4 4 0 1 1-8 0 4 4 0 0 1 8 0M17 4a4 4 0 0 1 0 7.5M21 21v-2a4 4 0 0 0-3-4",
  user: "M20 21v-2a5 5 0 0 0-5-5H9a5 5 0 0 0-5 5v2M16 7a4 4 0 1 1-8 0 4 4 0 0 1 8 0",
  bot: "M12 7V3H9M6 7h12a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2V9a2 2 0 0 1 2-2M2 13h2m16 0h2M9 12v3m6-3v3",
  folder: "M3 6a2 2 0 0 1 2-2h5l2 3h7a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2zM3 10h18",
  plus: "M5 12h14M12 5v14",
  minus: "M5 12h14",
  close: "M6 6l12 12M18 6 6 18",
  refresh: "M20 4v6h-6M4 20v-6h6M20 10a8.2 8.2 0 0 0-15-3M4 14a8.2 8.2 0 0 0 15 3",
  code: "m7 7-5 5 5 5m10-10 5 5-5 5M14 4l-4 16",
  trash: "M3 6h18M9 6V3h6v3M5 6l1 15h12l1-15M10 10v7m4-7v7",
  save: "M4 3h13l4 4v14H3V3zM8 3v6h8V3M8 21v-7h8v7",
  fit: "M3 9V4h5m8 0h5v5m0 6v5h-5m-8 0H3v-5",
  layout: "M4 4h6v6H4zM14 4h6v6h-6zM4 14h6v6H4zM14 14h6v6h-6z",
  check: "m4 12 5 5L20 6",
  start: "M6 3l14 9-14 9z",
  end: "M6 21V4q3-2 7 0t7 0v10q-3 2-7 0t-7 0",
  circle: "M20 12a8 8 0 1 1-16 0 8 8 0 1 1 16 0",
  event: "m14 2-11 12h8l-1 8 11-12h-8z",
  upload: "M12 16V3m-6 6 6-6 6 6M4 15v5h16v-5",
  edit: "m16 4 4 4M4 20l5-1L21 7l-4-4L5 15z",
  file: "M5 3h9l5 5v13H5zM14 3v6h5M9 13h6m-6 4h6",
  back: "M20 12H4m7-7-7 7 7 7",
  more: "M5 12h.2M12 12h.2M19 12h.2",
  skill: "m12 2 9 5-9 5-9-5zM3 12l9 5 9-5M3 17l9 5 9-5",
};
export const icon = (
  name,
  size = 17,
) => `<svg aria-hidden="true" width="${size}" height="${size}" viewBox="0 0 24 24"
  fill="none" stroke="currentColor" stroke-width="${name === "more" ? 3.4 : 1.5}" stroke-linecap="round" stroke-linejoin="round">
  <path d="${icons[name]}"/></svg>`;
export const tool = (id, glyph, label) =>
  `<button type="button" class="plain" id="${id}" title="${label}" aria-label="${label}">${icon(glyph)}</button>`;

export async function api(path, method = "GET", body) {
  const response = await fetch("/api/" + path, {
    method,
    headers: { "X-GNF-Console": "1", "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  const data = await response.json();
  if (!response.ok) throw new Error(data.error || "请求失败");
  return data;
}

let timer;
export function toast(message, error = false) {
  const box = $("#toast");
  box.textContent = message;
  box.className = error ? "error" : "";
  box.hidden = false;
  clearTimeout(timer);
  timer = setTimeout(() => (box.hidden = true), error ? 6500 : 2400);
}

export const report = (error) => toast(error.message, true);
export const dialog = $("dialog");
export function modal(title, html, submit, save, wide = false) {
  dialog.className = wide ? "wide" : "";
  dialog.innerHTML = `<form>
    <header><h2 id="dialog-title">${esc(title)}</h2>${tool("close", "close", "关闭")}</header>
    <div class="modal-body">${html}</div>
    <div role="alert"></div>
    ${
      submit
        ? `<footer><button type="button" id="cancel">取消</button>
      <button class="primary" type="submit">${esc(submit)}</button></footer>`
        : ""
    }
    </form>`;
  const form = $("form", dialog);
  $("#close").onclick = () => dialog.close();
  if (submit) $("#cancel").onclick = () => dialog.close();
  form.onsubmit = async (event) => {
    event.preventDefault();
    if (!save) return;
    const button = $('button[type="submit"]', form);
    if (button.disabled) return;
    button.disabled = true;
    try {
      await save(Object.fromEntries(new FormData(form)));
      if (form.isConnected) dialog.close();
    } catch (error) {
      $('[role="alert"]', form).textContent = error.message;
    } finally {
      button.disabled = false;
    }
  };
  if (!dialog.open) dialog.showModal();
  return form;
}

export function showFile(title, text) {
  modal(title, `<pre>${esc(text)}</pre>`, null, null, true);
}

export function parseSource(source, id) {
  const value = JSON.parse(source);
  if (value?.id !== id) throw new Error("配置的 id 必须与文件名一致");
  return value;
}
