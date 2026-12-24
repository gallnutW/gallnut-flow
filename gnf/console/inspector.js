import { $, all, icon, tool } from "./ui.js";

export function group(title, glyph, content, open = true) {
  return `<details class="group" data-group="${title}" ${open ? "open" : ""}>
    <summary>${icon(glyph, 16)}${title}${icon("down", 16)}</summary>
    <div class="fields">${content}</div></details>`;
}

// Keep view preferences outside the DOM: task polling and edits replace panel contents.
export function inspector(ctx) {
  const groups = new Map();
  let width = 392, height, collapsed = false;

  function mount() {
    const editor = $("#editor");
    const panel = $("#inspector");
    const shell = document.createElement("div");
    shell.className = "inspector-shell";
    panel.replaceWith(shell);
    shell.append(panel);
    shell.insertAdjacentHTML("beforeend", `
      <div class="grip horizontal" role="separator" aria-orientation="vertical" tabindex="0"
        aria-label="调整侧栏宽度" title="拖动调整宽度，双击恢复默认"></div>
      <div class="grip vertical" role="separator" aria-orientation="horizontal" tabindex="0"
        aria-label="调整侧栏高度" title="拖动调整高度，双击恢复默认"></div>`);
    editor.insertAdjacentHTML("beforeend", tool("expand-panel", "panel", "展开侧栏"));
    $("#expand-panel").onclick = () => toggle(false);

    editor.classList.toggle("collapsed", collapsed);
    for (const grip of all(".grip", shell)) {
      const horizontal = grip.classList.contains("horizontal");
      const size = () => horizontal ? shell.offsetWidth : shell.offsetHeight;
      const position = (e) => horizontal ? -e.clientX : e.clientY;
      const min = horizontal ? 320 : 280;
      const limit = () => horizontal ? Math.min(640, editor.clientWidth - 376) : editor.clientHeight - 32;
      let start;

      function apply() {
        if (horizontal) editor.style.setProperty("--side", width + "px");
        else shell.style.height = height ? height + "px" : "";
        grip.setAttribute("aria-valuemin", min);
        grip.setAttribute("aria-valuemax", Math.max(min, limit()));
        grip.setAttribute("aria-valuenow", size());
      }
      function resize(value) {
        const next = Math.max(min, Math.min(limit(), value));
        if (horizontal) width = next;
        else height = next;
        apply();
      }
      apply();
      grip.onfocus = apply;
      grip.onpointerdown = (e) => {
        if (e.button) return;
        start = size() - position(e);
        grip.setPointerCapture(e.pointerId);
      };
      grip.onpointermove = (e) => {
        if (grip.hasPointerCapture(e.pointerId)) resize(start + position(e));
      };
      grip.onlostpointercapture = () => { if (horizontal) ctx.fit?.(); };
      grip.ondblclick = () => {
        if (horizontal) width = 392;
        else height = undefined;
        apply();
        if (horizontal) ctx.fit?.();
      };
      grip.onkeydown = (e) => {
        const keys = horizontal ? ["ArrowLeft", "ArrowRight"] : ["ArrowDown", "ArrowUp"];
        if (!keys.includes(e.key)) return;
        e.preventDefault();
        resize(size() + (e.key === keys[0] ? 16 : -16));
        if (horizontal) ctx.fit?.();
      };
    }
  }

  function toggle(close) {
    collapsed = close;
    $("#editor").classList.toggle("collapsed", close);
    ctx.fit?.();
    $(close ? "#expand-panel" : "#collapse-panel").focus({ preventScroll: true });
  }

  function bind(reveal = false) {
    const panel = $("#inspector");
    const header = $(".panel-header", panel);
    header.insertAdjacentHTML("beforeend", tool("collapse-panel", "panel", "收起侧栏"));
    $("#collapse-panel").onclick = () => toggle(true);
    for (const item of all(".group", panel)) {
      const key = item.dataset.group;
      if (groups.has(key)) item.open = groups.get(key);
      item.ontoggle = () => { if (item.isConnected) groups.set(key, item.open); };
    }
    if (reveal && collapsed) toggle(false);
  }
  return { mount, bind };
}
