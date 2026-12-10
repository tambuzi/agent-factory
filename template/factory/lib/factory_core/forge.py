"""The forge that hosts the repo's pull requests (config.json `forge`).

    github    PRs through `gh`
    gitlab    merge requests through `glab`
    auto      gitlab when origin's host is gitlab.com or `gitlab_host`, else github

Every PR operation of the factory goes through `get()`. PR states are normalised to
OPEN, MERGED and CLOSED.
"""

from __future__ import annotations

import json
import re
from typing import List, Optional, Tuple
from urllib.parse import urlsplit

from . import sources
from .common import CONFIG, MARKER, REPO, Refused, run

FORGES = ("auto", "github", "gitlab")


def host(url: Optional[str]) -> Optional[str]:
    """The host of a git remote URL (https://host/…, ssh://git@host[:port]/…, git@host:…), or None
    for a local path or anything else."""
    url = (url or "").strip()
    if "://" in url:
        try:
            return urlsplit(url).hostname
        except ValueError:
            return None
    m = re.match(r"(?:[^@/\s]+@)?([A-Za-z0-9.-]+):(?!//)", url)
    return m.group(1).lower() if m and len(m.group(1)) > 1 else None


def origin_url() -> Optional[str]:
    try:
        res = run(["git", "remote", "get-url", "origin"], cwd=REPO, check=False)
    except Refused:
        return None
    return res.stdout.strip() if res.returncode == 0 else None


def detect(cfg: Optional[dict] = None, url: Optional[str] = None) -> str:
    """"github" or "gitlab" for config `forge` and `gitlab_host` and origin's URL.

    `auto` (the default) matches origin's host exactly against gitlab.com and `gitlab_host`;
    anything else, a local path or an unreadable remote included, is github.
    """
    cfg = CONFIG if cfg is None else cfg
    forge = cfg.get("forge") or "auto"
    if forge not in FORGES:
        raise Refused(f"config.json forge is {forge!r}: use auto, github or gitlab")
    if forge != "auto":
        return forge
    h = host(url)
    gitlab = {"gitlab.com"} | ({str(cfg["gitlab_host"]).strip().lower()} if cfg.get("gitlab_host") else set())
    return "gitlab" if h and h.lower() in gitlab else "github"


class GitHub:
    """Pull requests through `gh`. Trust is the GitHub source's rule (operator, write access)."""

    name = "github"

    def _gh(self, *args: str) -> str:
        return run(["gh", *args]).stdout

    def _view(self, n, field: str):
        return json.loads(self._gh("pr", "view", str(n), "--json", field)).get(field)

    def find_open(self, branch: str) -> List[Tuple[int, str]]:
        prs = json.loads(self._gh("pr", "list", "--head", branch, "--state", "open", "--json", "number,url"))
        return [(p["number"], p["url"]) for p in prs]

    def exists(self, branch: str) -> bool:
        return bool(self.find_open(branch))

    def state(self, n) -> str:
        return (self._view(n, "state") or "").upper()

    def is_draft(self, n) -> bool:
        return bool(self._view(n, "isDraft"))

    def body(self, n) -> str:
        return self._view(n, "body") or ""

    def set_body(self, n, text: str) -> None:
        self._gh("pr", "edit", str(n), "--body", text)

    def comment(self, n, body: str) -> None:
        self._gh("pr", "comment", str(n), "--body", f"{MARKER}\n{body}")

    def ready(self, n) -> None:
        self._gh("pr", "ready", str(n))

    def close(self, n) -> None:
        self._gh("pr", "close", str(n))

    def merge(self, n, method: str, sha: Optional[str]) -> None:
        """Merge with `method`, pinned to `sha` when given. Raises Refused if GitHub refuses."""
        args = ["pr", "merge", str(n), f"--{method}"]
        if sha:
            args += ["--match-head-commit", sha]
        res = run(["gh", *args], check=False)
        if res.returncode != 0:
            why = (res.stderr or res.stdout).strip()
            if sha:
                raise Refused(f"GitHub refused to merge PR #{n} at the approved commit {sha[:7]}: {why}")
            raise Refused(f"`gh {' '.join(args)}` failed: {why}")

    def comments(self, n) -> List[dict]:
        out = []
        for c in self._view(n, "comments") or []:
            out.append({"id": c.get("id"), "login": (c.get("author") or {}).get("login") or "?",
                        "at": c.get("createdAt") or "", "body": c.get("body") or "", "url": c.get("url")})
        return out

    def operator(self) -> str:
        return sources.get("gh").operator()

    def can_write(self, user: str) -> bool:
        return sources.get("gh").can_write(user)

    def create_draft(self, base: str, head: str, title: str, body: str) -> str:
        out = self._gh("pr", "create", "--draft", "--base", base, "--head", head, "--title", title, "--body", body)
        return out.strip().splitlines()[-1] if out.strip() else ""


BACKENDS = {"github": GitHub}
_forge = None


def get():
    """The repo's forge, detected once per process."""
    global _forge
    if _forge is None:
        name = detect(CONFIG, origin_url() if (CONFIG.get("forge") or "auto") == "auto" else None)
        if name not in BACKENDS:
            raise Refused(f"the {name} forge isn't supported yet")
        _forge = BACKENDS[name]()
    return _forge
