"""The forge that hosts the repo's pull requests (config.json `forge`).

    github    PRs through `gh`
    gitlab    merge requests through `glab`
    auto      gitlab when origin's host is gitlab.com or `gitlab_host`, else github

Every PR operation of the factory goes through `get()`. PR states are normalised to
OPEN, MERGED and CLOSED. A PR comment's `user` is the forge's identity for trust: the login
on GitHub, the numeric user id on GitLab. `operator()` and `can_write()` take that identity.
"""

from __future__ import annotations

import json
import re
from typing import Dict, List, Optional, Tuple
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
            login = (c.get("author") or {}).get("login") or "?"
            out.append({"id": c.get("id"), "login": login, "user": login, "at": c.get("createdAt") or "",
                        "body": c.get("body") or "", "url": c.get("url")})
        return out

    def operator(self) -> str:
        return sources.get("gh").operator()

    def can_write(self, user: str) -> bool:
        return sources.get("gh").can_write(user)

    def create_draft(self, base: str, head: str, title: str, body: str) -> str:
        out = self._gh("pr", "create", "--draft", "--base", base, "--head", head, "--title", title, "--body", body)
        return out.strip().splitlines()[-1] if out.strip() else ""


def user_id(value) -> Optional[int]:
    """A GitLab user id when `value` is a positive integer, else None."""
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else None


class GitLab:
    """Merge requests through `glab`. A PR number is the MR's iid, its URL the MR's web_url.

    MR notes are trusted by numeric user id only: the operator's id, or a member with
    Developer access or more (access_level >= 30). Usernames and display names never count.
    """

    name = "gitlab"
    STATES = {"opened": "OPEN", "merged": "MERGED", "closed": "CLOSED", "locked": "CLOSED"}
    DEVELOPER = 30

    def __init__(self):
        self._operator: Optional[int] = None
        self._can_write: Dict[int, bool] = {}

    def _glab(self, *args: str) -> str:
        return run(["glab", *args]).stdout

    def _json(self, *args: str):
        return json.loads(self._glab(*args))

    def _view(self, n) -> dict:
        return self._json("mr", "view", str(n), "-F", "json")

    def find_open(self, branch: str) -> List[Tuple[int, str]]:
        mrs = self._json("mr", "list", "--source-branch", branch, "-F", "json") or []
        return [(m["iid"], m["web_url"]) for m in mrs if m.get("state") == "opened"]

    def exists(self, branch: str) -> bool:
        return bool(self.find_open(branch))

    def state(self, n) -> str:
        return self.STATES.get(self._view(n).get("state") or "", "OPEN")

    def is_draft(self, n) -> bool:
        return bool(self._view(n).get("draft"))

    def body(self, n) -> str:
        return self._view(n).get("description") or ""

    def set_body(self, n, text: str) -> None:
        self._glab("mr", "update", str(n), "--description", text)

    def comment(self, n, body: str) -> None:
        self._glab("mr", "note", str(n), "-m", f"{MARKER}\n{body}")

    def ready(self, n) -> None:
        self._glab("mr", "update", str(n), "--ready")

    def close(self, n) -> None:
        self._glab("mr", "close", str(n))

    def merge(self, n, method: str, sha: Optional[str]) -> None:
        """Merge with `method` (squash/rebase/merge), pinned to `sha` when given. Raises Refused if
        GitLab refuses or leaves the MR unmerged (for example a merge set to wait for a pipeline)."""
        args = ["mr", "merge", str(n), "--yes"] + {"squash": ["--squash"], "rebase": ["--rebase"]}.get(method, [])
        if sha:
            args += ["--sha", sha]
        res = run(["glab", *args], check=False)
        why = (res.stderr or res.stdout).strip()
        if res.returncode == 0 and self.state(n) != "MERGED":
            res.returncode, why = 1, "the MR isn't merged after `glab mr merge`"
        if res.returncode != 0:
            if sha:
                raise Refused(f"GitLab refused to merge MR !{n} at the approved commit {sha[:7]}: {why}")
            raise Refused(f"`glab {' '.join(args)}` failed: {why}")

    def comments(self, n) -> List[dict]:
        """The MR's notes, without system notes and the factory's own (marked) notes. A note's
        `user` is its author's numeric id (None when missing or odd); `login` is for display only."""
        notes = self._json("api", f"projects/:fullpath/merge_requests/{n}/notes?per_page=100")
        out = []
        for c in notes if isinstance(notes, list) else []:
            body = c.get("body") or ""
            if c.get("system") or body.startswith(MARKER):
                continue
            author = c.get("author") or {}
            out.append({"id": c.get("id"), "login": author.get("username") or "?", "user": user_id(author.get("id")),
                        "at": c.get("created_at") or "", "body": body, "url": None})
        return out

    def operator(self) -> int:
        """The numeric id of the user glab is logged in as."""
        if self._operator is None:
            try:
                uid = user_id(self._json("api", "user").get("id"))
            except (ValueError, AttributeError):
                uid = None
            if uid is None:
                raise Refused("`glab api user` gave no user id")
            self._operator = uid
        return self._operator

    def can_write(self, user) -> bool:
        """True when user id `user` is a member with Developer access or more (inherited too).

        Asked once per id and cached for the rest of this process. Fails closed: anything but a
        positive integer id, or any failed lookup (404, network, bad JSON, no access_level), is "no".
        """
        uid = user_id(user)
        if uid is None:
            return False
        if uid not in self._can_write:
            try:
                res = self._json("api", f"projects/:fullpath/members/all/{uid}")
                level = res.get("access_level") if isinstance(res, dict) else None
                allowed = user_id(level) is not None and level >= self.DEVELOPER
            except (Refused, ValueError):
                allowed = False
            self._can_write[uid] = allowed
        return self._can_write[uid]

    def create_draft(self, base: str, head: str, title: str, body: str) -> str:
        out = self._glab("mr", "create", "--draft", "--source-branch", head, "--target-branch", base,
                         "--title", title, "--description", body, "--yes")
        urls = [line.strip() for line in out.splitlines() if line.strip().startswith("http")]
        return urls[-1] if urls else out.strip()


BACKENDS = {"github": GitHub, "gitlab": GitLab}
_forge = None


def get():
    """The repo's forge, detected once per process."""
    global _forge
    if _forge is None:
        _forge = BACKENDS[detect(CONFIG, origin_url() if (CONFIG.get("forge") or "auto") == "auto" else None)]()
    return _forge
