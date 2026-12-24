"use strict";
(() => {
  const geometry = { state: [112, 28], event: [216, 76] };
  // Saved layouts store top-left coordinates on the original grid. Scale centers
  // consistently for both automatic and manually positioned nodes.
  const grid = { state: [154, 38], event: [236, 68] };
  const stride = 282;
  const spacing = 1.2;
  function position(type, { x, y }) {
    return {
      x: (x + grid[type][0] / 2) * spacing - geometry[type][0] / 2,
      y: (y + grid[type][1] / 2) * spacing - geometry[type][1] / 2,
    };
  }
  function coordinates(type, centerX, centerY) {
    return {
      x: Math.round(centerX / spacing - grid[type][0] / 2),
      y: Math.round(centerY / spacing - grid[type][1] / 2),
    };
  }
  const sources = (e) => (Array.isArray(e.from) ? e.from : [e.from]);
  const esc = (value) =>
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

  // Rank states and events separately. Incomplete branches stay visible while wiring.
  function computeAutoLayout(flow) {
    const ranks = new Map([[flow.initial, 0]]);
    const events = Object.entries(flow.events);
    for (let i = 0; i < Object.keys(flow.states).length; i++) {
      let changed = false;
      for (const [, event] of events) {
        const from = sources(event);
        if (ranks.has(event.to) || !from.length || !from.every((id) => ranks.has(id))) continue;
        ranks.set(event.to, 1 + Math.max(...from.map((id) => ranks.get(id))));
        changed = true;
      }
      if (!changed) break;
    }
    const fallback = Math.max(0, ...ranks.values()) + 1;
    const layout = { states: {}, events: {} };
    const rows = new Map();
    function place(type, id, row) {
      if (!rows.has(row)) rows.set(row, []);
      rows.get(row).push({ type, id });
    }
    for (const id of Object.keys(flow.states)) place("state", id, (ranks.get(id) ?? fallback) * 2);
    for (const [id, event] of events) {
      const rank = Math.max(0, ...sources(event).map((key) => ranks.get(key) ?? fallback));
      place("event", id, rank * 2 + 1);
    }
    for (const [row, items] of rows) {
      items.forEach(({ type, id }, i) => {
        const x = 200 + stride * (i - (items.length - 1) / 2) - grid[type][0] / 2;
        const y = 60 + 174 * Math.floor(row / 2) + (row % 2 ? 72 : 0);
        layout[type + "s"][id] = { x, y };
      });
    }
    return layout;
  }

  function mount(container, opts) {
    const { flow, icon, selected, taskState, roles, errors = [] } = opts;
    const edit = opts.mode !== "task";
    const view = opts.view || { panX: 0, panY: 0, zoom: 1 };
    const layout = computeAutoLayout(flow);
    container.innerHTML = `<div class="fc-viewport"><div class="fc-stage">
      <svg class="fc-edges" width="1" height="1" aria-hidden="true">
        <defs><marker id="arrow" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="6" markerHeight="6" orient="auto">
          <path d="M1 1L9 5 1 9Z" fill="context-stroke"/></marker></defs>
        <path class="wire" hidden/>
      </svg></div></div>`;
    const viewport = container.firstElementChild;
    const stage = viewport.firstElementChild;
    const svg = stage.firstElementChild;
    const wire = svg.querySelector(".wire");
    const nodes = new Map(),
      edges = [];
    const stepNames = {
      pending: "待执行",
      running: "执行中",
      ready: "待处理",
      in_progress: "进行中",
      waiting: "待确认",
      failed: "失败",
      succeeded: "已完成",
      cancelled: "已取消",
    };

    function node(type, id, html, style, title) {
      const el = document.createElement("div");
      const [w, h] = geometry[type];
      const saved = flow.layout?.[type + "s"]?.[id];
      const pos = position(type, Number.isFinite(saved?.x) && Number.isFinite(saved?.y) ? saved : layout[type + "s"][id]);
      const item = { type, id, el, w, h, ...pos };
      nodes.set(type + id, item);
      el.className = `fc-node fc-${type} ${style}`;
      el.classList.toggle("selected", selected?.type === type && selected.id === id);
      el.classList.toggle(
        "invalid",
        errors.some((error) => error[type] === id),
      );
      el.dataset.kind = type;
      el.dataset.id = id;
      el.tabIndex = 0;
      el.setAttribute("role", "button");
      el.setAttribute("aria-label", title);
      el.title = title;
      Object.assign(el.style, { width: w + "px", height: h + "px", left: pos.x + "px", top: pos.y + "px" });
      el.innerHTML = html + (edit ? `<span class="fc-port-out" title="拖到状态或事件进行连线"></span>` : "");
      if (edit && type === "state") {
        el.insertAdjacentHTML(
          "beforeend",
          `<button class="quick" title="插入后续步骤">${icon("plus", 15)}</button>`,
        );
        el.querySelector(".quick").onclick = () => opts.onQuickAddAfter(id);
      }
      el.onkeydown = (e) => {
        if (e.target !== el) return;
        if (e.key === "Enter" || e.key === " ") {
          e.preventDefault();
          opts.onSelect({ type, id });
          container.querySelector(".selected")?.focus({ preventScroll: true });
        }
        if (edit && e.key === "Delete") opts.onQuickDelete(type, id);
      };
      stage.appendChild(el);
      return el;
    }

    for (const [id, name] of Object.entries(flow.states)) {
      const kind = id === flow.initial ? "start" : id === flow.terminal ? "end" : "circle";
      const reached = !!taskState?.reached?.[id];
      node(
        "state",
        id,
        `${icon(reached ? "check" : kind, 14)}<strong>${esc(name)}</strong>`,
        kind + (reached ? " reached" : "") + (taskState?.current?.includes(id) ? " current" : ""),
        `${name} (${id})`,
      );
    }
    for (const [id, event] of Object.entries(flow.events)) {
      const step = taskState?.steps?.[id];
      const role = roles.find((r) => r.id === event.role);
      const title = [...(event.parent_path || []), event.name || id].join(" / ");
      const human = event.type === "human";
      const who = human
        ? "人工审批"
        : [role?.name || event.role || "未指定角色", !edit || role?.runner === "current" ? "" : role?.runner]
            .filter(Boolean)
            .join(" / ");
      node(
        "event",
        id,
        `<span class="tile">${icon(human ? "user" : "bot", 20)}</span>
        <span class="caption"><strong>${event.parent_path?.length ? "↳ " : ""}${esc(event.name || id)}</strong>
        <small>${esc(who)}${step ? " · " + esc(stepNames[step.status]) : ""}</small></span>
        ${step?.status === "succeeded" ? icon("check", 16) : step?.output ? icon("file", 16) : ""}`,
        event.type + " " + (step?.status || ""),
        title,
      );
      function connect(from, to) {
        if (!from || !to) return;
        const path = document.createElementNS(svg.namespaceURI, "path");
        path.setAttribute("class", from.el.classList.contains("selected") || to.el.classList.contains("selected") ? "highlight" : "");
        path.setAttribute("marker-end", "url(#arrow)");
        svg.appendChild(path);
        edges.push({ from, to, path });
      }
      const target = nodes.get("event" + id);
      for (const source of sources(event)) connect(nodes.get("state" + source), target);
      connect(target, nodes.get("state" + event.to));
    }

    function curve(a, x, y) {
      const sx = a.x + a.w / 2,
        sy = a.y + a.h;
      const d = Math.max(14, Math.abs(y - sy) / 2);
      if (y > sy + 24 && Math.abs(x - sx) > 24) {
        const radius = Math.min(16, d - 2, Math.abs(x - sx) / 2);
        const dx = Math.sign(x - sx) * radius;
        const mid = sy + d;
        return `M${sx} ${sy} V${mid - radius} Q${sx} ${mid} ${sx + dx} ${mid} H${x - dx} Q${x} ${mid} ${x} ${mid + radius} V${y}`;
      }
      return `M${sx} ${sy} C${sx} ${sy + d} ${x} ${y - d} ${x} ${y}`;
    }
    function updateEdges() {
      for (const { from: a, to: b, path } of edges) {
        if (Math.abs(a.y - b.y) < 66 && Math.abs(a.x - b.x) > 150) {
          const right = b.x > a.x;
          path.setAttribute(
            "d",
            `M${a.x + (right ? a.w : 0)} ${a.y + a.h / 2} L${b.x + (right ? 0 : b.w)} ${b.y + b.h / 2}`,
          );
        } else path.setAttribute("d", curve(a, b.x + b.w / 2, b.y));
      }
    }
    function transform() {
      stage.style.transform = `translate(${view.panX}px, ${view.panY}px) scale(${view.zoom})`;
      viewport.style.backgroundPosition = `${view.panX}px ${view.panY}px`;
      opts.onViewChange(view);
    }
    function fitView() {
      const items = [...nodes.values()];
      const left = Math.min(...items.map((n) => n.x)),
        top = Math.min(...items.map((n) => n.y));
      const width = Math.max(...items.map((n) => n.x + n.w)) - left;
      const height = Math.max(...items.map((n) => n.y + n.h)) - top;
      const { clientWidth: w, clientHeight: h } = viewport;
      view.zoom = Math.min(1, Math.max(0.1, Math.min((w - 70) / width, (h - 142) / height)));
      view.panX = (w - width * view.zoom) / 2 - left * view.zoom;
      view.panY = (h - height * view.zoom) / 2 - top * view.zoom;
      transform();
    }
    function setZoom(value, x = viewport.clientWidth / 2, y = viewport.clientHeight / 2) {
      const z = Math.max(0.1, Math.min(2, value));
      view.panX = x - ((x - view.panX) * z) / view.zoom;
      view.panY = y - ((y - view.panY) * z) / view.zoom;
      view.zoom = z;
      transform();
    }
    viewport.addEventListener(
      "wheel",
      (e) => {
        e.preventDefault();
        const bounds = viewport.getBoundingClientRect();
        setZoom(view.zoom * (e.deltaY > 0 ? 0.9 : 1.1), e.clientX - bounds.left, e.clientY - bounds.top);
      },
      { passive: false },
    );

    let drag;
    function targetAt(e) {
      const el = document.elementFromPoint(e.clientX, e.clientY)?.closest(".fc-node");
      if (!el || !stage.contains(el) || el === drag.item.el) return;
      if (drag.item.type === "state" || el.dataset.kind === "state") return el;
    }
    function point(e) {
      const rect = viewport.getBoundingClientRect();
      return [(e.clientX - rect.left - view.panX) / view.zoom, (e.clientY - rect.top - view.panY) / view.zoom];
    }
    viewport.onpointerdown = (e) => {
      if (drag || e.button || e.target.closest("button")) return;
      const el = e.target.closest(".fc-node");
      const item = el && nodes.get(el.dataset.kind + el.dataset.id);
      drag = {
        item,
        wire: e.target.matches(".fc-port-out"),
        id: e.pointerId,
        x: e.clientX,
        y: e.clientY,
        left: item?.x ?? view.panX,
        top: item?.y ?? view.panY,
      };
      viewport.setPointerCapture(e.pointerId);
    };
    viewport.onpointermove = (e) => {
      if (!drag || drag.id !== e.pointerId) return;
      const dx = e.clientX - drag.x,
        dy = e.clientY - drag.y;
      if (!drag.moved && Math.hypot(dx, dy) < 4) return;
      drag.moved = true;
      const { item, left, top } = drag;
      if (drag.wire) {
        wire.removeAttribute("hidden");
        wire.setAttribute("d", curve(item, ...point(e)));
        stage.querySelector(".target")?.classList.remove("target");
        targetAt(e)?.classList.add("target");
      } else if (item && edit) {
        item.x = Math.round(left + dx / view.zoom);
        item.y = Math.round(top + dy / view.zoom);
        item.el.style.left = item.x + "px";
        item.el.style.top = item.y + "px";
        updateEdges();
      } else if (!item) {
        view.panX = left + dx;
        view.panY = top + dy;
        transform();
      }
    };
    viewport.onpointercancel = () => {
      wire.setAttribute("hidden", "");
      stage.querySelector(".target")?.classList.remove("target");
      drag = null;
    };
    viewport.onpointerup = (e) => {
      if (!drag || drag.id !== e.pointerId) return;
      const { item, moved, wire: linking } = drag;
      const target = linking && targetAt(e)?.dataset;
      viewport.onpointercancel();
      if (!moved) return opts.onSelect(item ? { type: item.type, id: item.id } : null);
      if (!item || !edit) return;
      if (!linking) {
        const { x, y } = coordinates(item.type, item.x + item.w / 2, item.y + item.h / 2);
        return opts.onMove(item.type, item.id, x, y);
      }
      if (item.type === "event") {
        if (target) opts.onConnect({ kind: "event-to-state", eventId: item.id, to: target.id });
      } else if (target?.kind === "event")
        opts.onConnect({ kind: "state-to-event", from: item.id, eventId: target.id });
      else if (target) opts.onConnect({ kind: "state-to-state", from: item.id, to: target.id });
      else if (document.elementFromPoint(e.clientX, e.clientY) === viewport) {
        const [x, y] = point(e);
        opts.onConnect({ kind: "state-to-empty", from: item.id, ...coordinates("state", x, y) });
      }
    };
    updateEdges();
    transform();
    return { fitView, setZoom, getZoom: () => view.zoom };
  }
  window.FlowCanvas = { mount, computeAutoLayout };
})();
