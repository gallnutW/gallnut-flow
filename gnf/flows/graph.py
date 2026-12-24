"""Minimal state-event DAG model supporting only 'role' and 'human' events."""

from __future__ import annotations

import math

from .store import ConfigError, ident

EVENT_TYPES = ("role", "human")


def as_list(value) -> list[str]:
    if value is None:
        return []
    return list(value) if isinstance(value, list) else [value]


def _normalize_coords(raw, allowed: set[str]) -> dict[str, dict[str, int]]:
    if not isinstance(raw, dict):
        return {}
    cleaned: dict[str, dict[str, int]] = {}
    for key, pos in raw.items():
        if key not in allowed or not isinstance(pos, dict):
            continue
        x, y = pos.get("x"), pos.get("y")
        if (
            isinstance(x, (int, float))
            and not isinstance(x, bool)
            and isinstance(y, (int, float))
            and not isinstance(y, bool)
            and math.isfinite(x)
            and math.isfinite(y)
        ):
            cleaned[key] = {
                "x": int(max(-5000, min(10000, round(x)))),
                "y": int(max(-5000, min(10000, round(y)))),
            }
    return cleaned


def parent_path(event: dict) -> list[str]:
    path = event.get("parent_path", [])
    if not isinstance(path, list) or any(not isinstance(n, str) or not n.strip() for n in path):
        raise ConfigError("parent_path 必须是非空父事件名称组成的数组")
    return path


def normalize_flow(raw: dict) -> dict:
    if not isinstance(raw, dict):
        raise ConfigError("流程定义必须是对象")
    if raw.get("schema_version", 1) != 1:
        raise ConfigError("仅支持 schema_version 1")
    key = ident(raw.get("id"))
    name = str(raw.get("name") or key).strip() or key
    states_raw = raw.get("states", {})
    if not isinstance(states_raw, dict):
        raise ConfigError("states 必须是对象")
    states = {ident(k): str(v or k).strip() or k for k, v in states_raw.items()}
    descriptions = raw.get("state_descriptions", {})
    if not isinstance(descriptions, dict) or any(
        sid not in states or not isinstance(text, str) for sid, text in descriptions.items()
    ):
        raise ConfigError("state_descriptions 必须按已有状态 ID 填写文本说明")
    events_raw = raw.get("events", {})
    if not isinstance(events_raw, dict):
        raise ConfigError("events 必须是对象")
    events = {}
    for eid, ev in events_raw.items():
        ek = ident(eid)
        if not isinstance(ev, dict):
            raise ConfigError(f"事件 {ek} 必须是对象")
        parent_path(ev)
        etype = ev.get("type")
        if etype not in EVENT_TYPES:
            raise ConfigError(f"事件 {ek} 的类型只支持 role 或 human")
        sources = [ident(s) for s in as_list(ev.get("from"))]
        if not sources:
            raise ConfigError(f"事件 {ek} 缺少前置状态 from")
        target = ident(ev.get("to"))
        entry = {
            **ev,
            "name": str(ev.get("name") or ek).strip() or ek,
            "from": sources[0] if len(sources) == 1 else sources,
            "to": target,
            "type": etype,
        }
        if etype == "role":
            entry["role"] = ident(ev.get("role"))
        else:
            entry.pop("role", None)
        prompt = str(ev.get("prompt") or "").strip()
        if prompt:
            entry["prompt"] = prompt
        else:
            entry.pop("prompt", None)
        events[ek] = entry
    result = {
        **raw,
        "schema_version": 1,
        "id": key,
        "name": name,
        "initial": ident(raw.get("initial")),
        "terminal": ident(raw.get("terminal")),
        "states": states,
        "events": events,
    }
    layout_raw = result.pop("layout", None)
    if isinstance(layout_raw, dict):
        st_coords = _normalize_coords(layout_raw.get("states"), set(states))
        ev_coords = _normalize_coords(layout_raw.get("events"), set(events))
        if st_coords or ev_coords:
            result["layout"] = {"states": st_coords, "events": ev_coords}
    return result


def validate_flow(flow: dict, known_roles: set[str] | None = None) -> list[dict]:
    errors = []

    def err(message: str, event: str = "", state: str = ""):
        errors.append({"message": str(message), "event": event, "state": state})

    try:
        key = ident(flow.get("id"))
        if flow.get("schema_version", 1) != 1:
            err("仅支持 schema_version 1")
        states = flow.get("states")
        events = flow.get("events")
        if not isinstance(states, dict) or not states:
            err("至少需要定义一个状态")
            return errors
        if not isinstance(events, dict):
            err("events 必须是对象")
            return errors
        for sid in states:
            ident(sid)
        initial, terminal = flow.get("initial"), flow.get("terminal")
        if initial not in states or terminal not in states or initial == terminal:
            err("入口状态与出口状态必须不同且均存在于 states 中")
        producer: dict[str, str] = {}
        parents: dict[str, list[str]] = {}
        for eid, ev in events.items():
            ident(eid)
            if not isinstance(ev, dict):
                err("事件定义必须为对象", event=eid)
                continue
            parent_path(ev)
            etype = ev.get("type")
            if etype not in EVENT_TYPES:
                err("事件类型仅支持 role 或 human", event=eid)
            elif etype == "role":
                role = ev.get("role")
                if not isinstance(role, str) or not role:
                    err("role 类型事件必须指定执行角色", event=eid)
                elif known_roles is not None and role not in known_roles:
                    err(f"找不到角色 {role}", event=eid)
            sources = as_list(ev.get("from"))
            target = ev.get("to")
            if not sources or any(s not in states for s in sources) or target not in states:
                err("事件前置状态或目标状态不存在", event=eid)
                continue
            if len(set(sources)) != len(sources):
                err("事件前置状态存在重复", event=eid)
            if target == initial or target in producer:
                err(f"状态 {target} 不能指向入口或被多个事件同时产出", event=eid, state=target)
                continue
            producer[target] = eid
            parents[eid] = sources
        groups = {}
        for eid in parents:
            path = parent_path(events[eid])
            for depth in range(1, len(path) + 1):
                groups.setdefault(tuple(path[:depth]), set()).add(eid)
        for path, members in groups.items():
            produced = {events[eid]["to"] for eid in members}
            internal = produced & {s for eid in members for s in parents[eid]}
            if len(produced - internal) != 1:
                err(f"组合事件 {' / '.join(path)} 需要唯一出口")
            for eid, sources in parents.items():
                if eid not in members and internal.intersection(sources):
                    err(f"不能从组合事件 {' / '.join(path)} 的中间状态接出", event=eid)
        for sid in states:
            if sid != initial and sid not in producer:
                err(f"状态 {sid} 没有入口事件", state=sid)
        # Reachability & cycle check
        ancestors: dict[str, set[str]] = {initial: set()} if initial in states else {}
        for _ in states:
            before = len(ancestors)
            for target, eid in producer.items():
                if target not in ancestors and all(s in ancestors for s in parents[eid]):
                    ancestors[target] = {eid}.union(*(ancestors[s] for s in parents[eid]))
            if len(ancestors) == before:
                break
        for sid in states:
            if sid not in ancestors:
                err(f"状态 {sid} 不可达或存在环路", event=producer.get(sid, ""), state=sid)
            elif sid != initial and producer.get(sid) not in ancestors.get(terminal, set()):
                err(f"状态 {sid} 无法到达出口状态 {terminal}", event=producer.get(sid, ""), state=sid)
        if not key:
            err("缺少流程 ID")
    except (ValueError, TypeError, KeyError) as exc:
        err(str(exc))
    return errors


def build_plan(flow: dict) -> dict[str, dict]:
    """Compute event dependency edges and upstream events directly from states."""
    states_events = flow["events"]
    producers = {ev["to"]: eid for eid, ev in states_events.items()}
    plan = {}
    for eid, ev in states_events.items():
        deps = [producers[s] for s in as_list(ev["from"]) if s in producers]
        plan[eid] = {
            **ev,
            "id": eid,
            "deps": list(dict.fromkeys(deps)),
            "state": ev["to"],
        }
    return plan


def ordered_events(flow: dict) -> list[str]:
    """Topological order for the task record."""
    plan = build_plan(flow)
    pending = list(plan.keys())
    done: set[str] = set()
    order: list[str] = []
    while pending:
        progressed = False
        for eid in list(pending):
            if all(d in done for d in plan[eid]["deps"]):
                pending.remove(eid)
                done.add(eid)
                order.append(eid)
                progressed = True
        if not progressed:
            order.extend(pending)
            break
    return order
