"""File-based run store: runs/<id>/run.json (state) + events.jsonl (append-only log).

Everything a run produces (suite, report, work files) already lives in its folder, so the
folder is the record; no database is needed for a single-node tool.
"""

from __future__ import annotations

import json
import re
import threading
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

_ID = re.compile(r"^[0-9a-f]{12}$")


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


class RunStore:
    def __init__(self, root: Path):
        self.root = root
        root.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()

    def dir(self, run_id: str) -> Path | None:
        if not _ID.match(run_id or ""):
            return None
        d = self.root / run_id
        return d if (d / "run.json").exists() else None

    def create(self, project: str, options: dict[str, Any]) -> str:
        run_id = uuid.uuid4().hex[:12]
        d = self.root / run_id
        d.mkdir(parents=True)
        self._write(d, {"id": run_id, "project": project, "options": options, "status": "queued", "heal_status": None,
                        "created_at": _now(), "updated_at": _now(), "error": None})  # fmt: skip
        (d / "events.jsonl").touch()
        return run_id

    def _write(self, d: Path, data: dict[str, Any]) -> None:
        tmp = d / "run.json.tmp"
        tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
        tmp.replace(d / "run.json")

    def get(self, run_id: str) -> dict[str, Any] | None:
        d = self.dir(run_id)
        return json.loads((d / "run.json").read_text(encoding="utf-8")) if d else None

    def update(self, run_id: str, **fields: Any) -> None:
        with self._lock:
            d = self.dir(run_id)
            if d is None:
                return
            data = json.loads((d / "run.json").read_text(encoding="utf-8"))
            data.update(fields, updated_at=_now())
            self._write(d, data)

    def list(self, limit: int = 50) -> list[dict[str, Any]]:
        runs = []
        for d in self.root.iterdir():
            if d.is_dir() and (d / "run.json").exists() and _ID.match(d.name):
                try:
                    data = json.loads((d / "run.json").read_text(encoding="utf-8"))
                except json.JSONDecodeError:
                    continue
                report = d / "report.json"
                if report.exists():
                    try:
                        r = json.loads(report.read_text(encoding="utf-8"))
                        data["summary"] = {
                            "mutation_score": r["suites"]["generated"]["mutation_score"],
                            "defects": len(r["defects"]),
                        }
                    except (json.JSONDecodeError, KeyError):
                        pass
                runs.append(data)
        runs.sort(key=lambda r: r["created_at"], reverse=True)
        return runs[:limit]

    def add_event(self, run_id: str, stage: str, level: str, message: str) -> None:
        d = self.dir(run_id)
        if d is None:
            return
        line = json.dumps(
            {
                "ts": _now(),
                "stage": stage,
                "level": level if level in ("info", "warn", "error") else "info",
                "message": message[:2000],
            }
        )
        with self._lock, open(d / "events.jsonl", "a", encoding="utf-8") as f:
            f.write(line + "\n")

    def events(self, run_id: str, after: int = 0) -> list[dict[str, Any]]:
        d = self.dir(run_id)
        if d is None:
            return []
        out = []
        with open(d / "events.jsonl", encoding="utf-8") as f:
            for i, line in enumerate(f, start=1):
                if i > after and line.strip():
                    out.append({"id": i, **json.loads(line)})
        return out[:500]

    def fail_unfinished(self) -> int:
        n = 0
        for r in self.list(1000):
            if r["status"] in ("queued", "running"):
                self.update(r["id"], status="failed", error="Server restarted before the run finished.")
                n += 1
            if r.get("heal_status") == "running":
                self.update(r["id"], heal_status="failed")
        return n
