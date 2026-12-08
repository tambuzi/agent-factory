"""GitHub issues labeled `factory` (config sources.github)."""

from __future__ import annotations

import json
from typing import List, Optional, Tuple

from ..common import run
from .base import Source, TaskData, label_change

MARKER = "<!-- factory -->"


def gh(*args: str) -> str:
    return run(["gh", *args]).stdout


def gh_json(*args: str):
    return json.loads(gh(*args))


class GitHub(Source):
    name = "gh"
    marker = MARKER

    def __init__(self, cfg: dict):
        super().__init__(cfg)
        self.labels = cfg.get("labels") or {}
        self._operator: Optional[str] = None

    def operator(self) -> str:
        if self._operator is None:
            self._operator = gh("api", "user", "--jq", ".login").strip()
        return self._operator

    def list_ready(self) -> List[Tuple[str, str]]:
        issues = gh_json("issue", "list", "--label", self.labels["queue"], "--state", "open",
                         "--limit", "200", "--json", "number,title")
        return [(str(i["number"]), i["title"]) for i in sorted(issues, key=lambda i: i["number"])]

    def _raw(self, ref: str) -> dict:
        return gh_json("issue", "view", ref, "--json", "number,title,body,author,labels,state,url,comments")

    def fetch(self, ref: str) -> TaskData:
        i = self._raw(ref)
        author = i["author"]["login"]
        trusted = {author, self.operator()}
        comments = []
        for c in i.get("comments") or []:
            factory = c["body"].startswith(MARKER)
            comments.append({"who": "factory" if factory else f"@{c['author']['login']}",
                             "body": self.strip_marker(c["body"]), "at": c["createdAt"],
                             "factory": factory, "trusted": factory or c["author"]["login"] in trusted,
                             "association": c.get("authorAssociation")})
        return TaskData(f"gh:{ref}", i["title"], i.get("body") or "", f"@{author}", i["url"],
                        i["state"] == "OPEN", self.labels["queue"] in {l["name"] for l in i["labels"]}, comments)

    def comment(self, ref: str, body: str) -> None:
        gh("issue", "comment", ref, "--body", f"{MARKER}\n{body}")

    def reply(self, ref: str, body: str) -> None:
        gh("issue", "comment", ref, "--body", body)

    def mark(self, ref: str, state: str) -> None:
        current = [l["name"] for l in self._raw(ref)["labels"]]
        add, remove = label_change(current, self.labels, state)
        if add or remove:
            args = ["issue", "edit", ref]
            if add:
                args += ["--add-label", ",".join(add)]
            if remove:
                args += ["--remove-label", ",".join(remove)]
            gh(*args)

    def pr_link(self, ref: str) -> str:
        return f"Closes #{ref}"
