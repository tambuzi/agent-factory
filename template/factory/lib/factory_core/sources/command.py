"""Any task system, through a script you write (config sources.command).

The script is called as:
  <cmd> list                   → JSON [{"ref": "...", "title": "..."}]   (open tasks for the factory)
  <cmd> fetch <ref>            → JSON {"title", "body", "author", "url", "open", "queued",
                                        "comments": [{"who", "body", "at", "factory", "trusted"}]}
  <cmd> comment <ref>          ← body on stdin (from the factory)
  <cmd> reply <ref>            ← body on stdin (the operator relaying an answer)
  <cmd> mark <ref> <state>     state: started | needs-info | needs-human | approved | rejected | done

Linear, Trello, a Slack bot, a spreadsheet: anything you can script.
"""

from __future__ import annotations

import json
import shlex
from typing import List, Tuple

from ..common import REPO, Refused, run
from .base import Source, TaskData


class Command(Source):
    name = "cmd"

    def _cmd(self) -> List[str]:
        cmd = self.cfg.get("command")
        if not cmd:
            raise Refused("sources.command.command isn't set")
        parts = shlex.split(cmd)
        if not parts[0].startswith("/") and (REPO / parts[0]).exists():
            parts[0] = str(REPO / parts[0])
        return parts

    def _call(self, *args: str, stdin: str = None) -> str:
        return run(self._cmd() + list(args), input=stdin, timeout=120).stdout

    def list_ready(self) -> List[Tuple[str, str]]:
        return [(str(t["ref"]), t.get("title") or str(t["ref"])) for t in json.loads(self._call("list") or "[]")]

    def fetch(self, ref: str) -> TaskData:
        d = json.loads(self._call("fetch", ref))
        return TaskData(f"cmd:{ref}", d.get("title") or ref, d.get("body") or "", d.get("author") or "?",
                        d.get("url") or "", bool(d.get("open", True)), bool(d.get("queued", True)),
                        [dict(who=c.get("who", "?"), body=c.get("body", ""), at=c.get("at", ""),
                              factory=bool(c.get("factory")), trusted=bool(c.get("trusted")))
                         for c in d.get("comments") or []])

    def comment(self, ref: str, body: str) -> None:
        self._call("comment", ref, stdin=body)

    def reply(self, ref: str, body: str) -> None:
        self._call("reply", ref, stdin=body)

    def mark(self, ref: str, state: str) -> None:
        self._call("mark", ref, state)
