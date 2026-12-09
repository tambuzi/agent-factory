"""A local inbox: tasks as markdown files in factory/inbox/ (config sources.local).

Add one with `factory/bin/job submit` (from chat, a script, or a Kiro spec), or drop
`factory/inbox/<slug>.md` in by hand: a `# Title` line, then the task. The inbox is
gitignored and belongs to whoever runs the factory, so every task in it is trusted.
The factory's questions and the operator's answers live in factory/inbox/.state/.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import List, Tuple

from ..common import REPO, Refused, now, write_atomic
from .base import Source, TaskData


def slugify(text: str) -> str:
    return "-".join(re.findall(r"[a-z0-9]+", text.lower())[:6]) or "task"


class Local(Source):
    name = "local"

    def __init__(self, cfg: dict):
        super().__init__(cfg)
        self.dir = REPO / (cfg.get("dir") or "factory/inbox")

    def _file(self, ref: str) -> Path:
        if not re.fullmatch(r"[a-z0-9][a-z0-9-]*", ref):
            raise Refused(f"bad local task name {ref!r}")
        return self.dir / f"{ref}.md"

    def _state_path(self, ref: str) -> Path:
        return self.dir / ".state" / f"{ref}.json"

    def _state(self, ref: str) -> dict:
        p = self._state_path(ref)
        return json.loads(p.read_text()) if p.exists() else {"state": "new", "comments": []}

    def _save(self, ref: str, st: dict) -> None:
        write_atomic(self._state_path(ref), json.dumps(st, indent=2) + "\n")

    def list_ready(self) -> List[Tuple[str, str]]:
        if not self.dir.exists():
            return []
        out = []
        for p in sorted(self.dir.glob("*.md")):
            if self._state(p.stem)["state"] not in ("rejected", "done"):
                out.append((p.stem, self.fetch(p.stem).title))
        return out

    def fetch(self, ref: str) -> TaskData:
        p = self._file(ref)
        if not p.exists():
            raise Refused(f"no local task {ref} ({p})")
        text = p.read_text()
        m = re.match(r"#\s+(.+)\n", text)
        title = m.group(1).strip() if m else ref
        body = text[m.end():].strip() if m else text.strip()
        st = self._state(ref)
        return TaskData(f"local:{ref}", title, body, "operator", str(p),
                        st["state"] not in ("rejected", "done"), st["state"] != "rejected", st["comments"])

    def _add_comment(self, ref: str, body: str, factory: bool) -> None:
        st = self._state(ref)
        st["comments"].append({"who": "factory" if factory else "operator", "body": body, "at": now(),
                               "factory": factory, "trusted": True})
        self._save(ref, st)

    def comment(self, ref: str, body: str) -> None:
        self._add_comment(ref, body, True)

    def reply(self, ref: str, body: str) -> None:
        self._add_comment(ref, body, False)

    def mark(self, ref: str, state: str) -> None:
        st = self._state(ref)
        st["state"] = state
        self._save(ref, st)

    def pr_link(self, ref: str, partial: bool = False) -> str:
        return f"Factory task: local:{ref}"

    def submit(self, title: str, body: str, slug: str = "") -> str:
        ref = slugify(slug or title)
        base, k = ref, 2
        while self._file(ref).exists():
            ref, k = f"{base}-{k}", k + 1
        write_atomic(self._file(ref), f"# {title.strip()}\n\n{body.strip()}\n")
        return ref

    @staticmethod
    def kiro_spec(name: str) -> Tuple[str, str]:
        """(title, body) from .kiro/specs/<name>/: requirements, then design and tasks."""
        d = REPO / ".kiro" / "specs" / name
        if not (d / "requirements.md").exists():
            raise Refused(f"no Kiro spec at {d}/requirements.md")
        parts = []
        for f in ("requirements.md", "design.md", "tasks.md"):
            if (d / f).exists():
                parts.append(f"## {f}\n\n{(d / f).read_text().strip()}")
        return name.replace("-", " ").capitalize(), "\n\n".join(parts)
