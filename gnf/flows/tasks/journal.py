"""Append task events and reconstruct state from snapshots and journal entries."""

from __future__ import annotations

import json
import os
from copy import deepcopy
from pathlib import Path

from ..store import checked, encode_json, now_iso, parse_json, read_text, write_text


def read_events(base: Path, after: int = 0, offset: int = 0):
    path = checked(base / "Logs/events.jsonl")
    if not path.is_file():
        return
    with path.open("rb") as fh:
        fh.seek(offset)
        for line in fh:
            if not line.endswith(b"\n"):
                break
            event = json.loads(line)
            if event["seq"] > after:
                yield event, fh.tell()


def public_event(event: dict) -> dict:
    return {k: v for k, v in event.items() if k != "changes"}


class Journal:
    def __init__(self, base: Path):
        self.base = base
        self.snapshot = checked(base / "Runtime/state.json")
        self.state = {
            "seq": 0,
            "offset": 0,
            "handoffs": {},
            "reached": {},
            "steps": {},
            "artifacts": {},
            "error": "",
        }
        # Only complete journal entries count. A missing or damaged cache is
        # reconstructed in memory, even when the reader is the web console.
        if self.snapshot.is_file():
            try:
                saved = parse_json(read_text(self.snapshot))
            except ValueError:
                saved = {}
            if (
                self.state.keys() <= saved.keys()
                and all(isinstance(saved[k], type(v)) for k, v in self.state.items())
                and saved["offset"] > 0
                and saved["seq"] > 0
            ):
                self.state.update(saved)
        for event, offset in read_events(base, self.state["seq"], self.state["offset"]):
            if event["seq"] != self.state["seq"] + 1:
                raise ValueError("运行事件序号中断")
            self.state.update(event.get("changes", {}), seq=event["seq"], offset=offset)
        # Older journals stored a task-wide status. The graph now determines progress.
        self.state.pop("status", None)
        self.previous = deepcopy(self.state)

    def record(
        self,
        event_type: str,
        *,
        cat: str = "task",
        event: str = "",
        state: str = "",
        role: str = "",
        runner: str = "",
        model: str = "",
        message: str = "",
        error: str = "",
        artifact: str = "",
    ) -> dict:
        s = self.state
        changes = {k: v for k, v in s.items() if self.previous.get(k) != v}
        record = {
            "seq": s["seq"] + 1,
            "time": now_iso(),
            "task": self.base.name,
            "cat": cat,
            "type": event_type,
            "event": event,
            "state": state,
            "role": role,
            "runner": runner,
            "model": model,
            "message": message,
            "error": error,
            "artifact": artifact,
            "changes": changes,
        }
        log = checked(self.base / "Logs/events.jsonl")
        log.parent.mkdir(parents=True, exist_ok=True)
        with log.open("a+b") as fh:
            if fh.tell() < s["offset"]:
                raise ValueError("运行事件文件损坏")
            fh.truncate(s["offset"])
            fh.write((encode_json(record) + "\n").encode("utf-8"))
            fh.flush()
            os.fsync(fh.fileno())
            s["seq"] = record["seq"]
            s["offset"] = fh.tell()
        write_text(self.snapshot, encode_json(s))
        self.previous = deepcopy(s)
        return public_event(record)
