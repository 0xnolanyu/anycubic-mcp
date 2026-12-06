"""Local print queue.

Queued files are only sent after an operator confirms them, one at a time. A
task stays at the head of the queue until the print has ended *and* the bed
was confirmed clear, because the operator has to take the finished part off.
"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path

PENDING = "pending"
READY = "ready_confirm"
RUNNING = "running"
DONE = "done"
FAILED = "failed"
BLOCKED = "blocked"
FINAL = (DONE, FAILED, "completed", "cancelled")


class Queue:
    def __init__(self, path):
        self.path = Path(path)

    def items(self) -> list[dict]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return []
        return data if isinstance(data, list) else []

    def _save(self, items: list[dict]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(self.path.suffix + ".tmp")
        tmp.write_text(json.dumps(items, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(tmp, self.path)

    def add(self, file: str, slots, note: str = "", **extra) -> dict:
        items = self.items()
        item = {"id": max([x.get("id", 0) for x in items], default=0) + 1,
                "file": str(file), "slots": [int(s) for s in slots], "note": note,
                "status": PENDING, "cloud_file_id": None, "order": None,
                "added_at": time.strftime("%Y-%m-%d %H:%M")}
        item.update(extra)
        items.append(item)
        self._save(items)
        return item

    def get(self, qid: int) -> dict | None:
        return next((x for x in self.items() if x.get("id") == int(qid)), None)

    def remove(self, qid: int) -> bool:
        items = self.items()
        kept = [x for x in items if x.get("id") != int(qid)]
        if len(kept) == len(items):
            return False
        self._save(kept)
        return True

    def head(self) -> dict | None:
        items = self.items()
        return items[0] if items else None

    def mark(self, qid: int, status: str, **extra) -> dict | None:
        items = self.items()
        for x in items:
            if x.get("id") == int(qid):
                x["status"] = status
                x.update(extra)
                self._save(items)
                return x
        return None

    def drop(self, qid: int) -> None:
        items = self.items()
        if items and items[0].get("id") == int(qid):
            self._save(items[1:])

    def pending_ids(self) -> list[int]:
        return [x["id"] for x in self.items() if x.get("status") == PENDING]
