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
from urllib.parse import quote, urlsplit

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


def project(url: Optional[str]) -> Optional[Tuple[str, str]]:
    """(host, path) of a remote URL's project, e.g. ("gitlab.com", "g/sub/p"), or None when the URL
    has no host or its path isn't a plain group/…/project path. An http(s) URL keeps its port in
    the host ("git.acme.io:8443"), since that is where GitLab's web and API answer; an ssh port
    is only the ssh port, so it is dropped."""
    url = (url or "").strip()
    h = host(url)
    if not h:
        return None
    try:
        parts = urlsplit(url) if "://" in url else None
        path = parts.path if parts else url.split(":", 1)[1]
        if parts and parts.scheme.lower() in ("http", "https") and parts.port:
            h = f"{h}:{parts.port}"
    except ValueError:
        return None
    path = path.strip("/")
    path = path[:-4] if path.endswith(".git") else path
    return (h.lower(), path) if re.fullmatch(r"[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)+", path) else None


def origin_url() -> Optional[str]:
    """origin's URL as configured; when that has no host, as git expands it (insteadOf)."""
    urls = []
    for cmd in (["git", "config", "--get", "remote.origin.url"], ["git", "remote", "get-url", "origin"]):
        try:
            res = run(cmd, cwd=REPO, check=False)
        except Refused:
            continue
        if res.returncode == 0 and res.stdout.strip():
            urls.append(res.stdout.strip())
    return next((u for u in urls if host(u)), urls[0] if urls else None)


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
        """Open PRs from `branch` in the base repo itself: not cross-repository, and the head
        owner is the base repo's owner (the owner in the PR's own URL). A PR without those
        fields is skipped, so a fork's same-named branch never counts."""
        prs = json.loads(self._gh("pr", "list", "--head", branch, "--state", "open",
                                  "--json", "number,url,isCrossRepository,headRepositoryOwner"))
        return [(p["number"], p["url"]) for p in prs if isinstance(p, dict) and self._own(p)]

    @staticmethod
    def _own(pr: dict) -> bool:
        if pr.get("isCrossRepository") is not False:
            return False
        owner = pr.get("headRepositoryOwner")
        login = owner.get("login") if isinstance(owner, dict) else None
        url = pr.get("url")
        m = re.match(r"https?://[^/]+/([^/]+)/[^/]+/pull/\d+/?$", url) if isinstance(url, str) else None
        return isinstance(login, str) and bool(login) and bool(m) and login.lower() == m.group(1).lower()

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


def positive_id(value) -> Optional[int]:
    """A GitLab project id when `value` is a positive integer (not a bool), else None."""
    return user_id(value)


class GitLab:
    """Merge requests through `glab`. A PR number is the MR's iid, its URL the MR's web_url.

    MR notes are trusted by numeric user id only: the operator's id, or a member with
    Developer access or more (access_level >= 30). Usernames and display names never count.

    Every call is pinned to origin's project: `-R https://<host>/<path>` on `glab mr`, and
    `projects/<url-encoded path>` with `--hostname <host>` on `glab api`, so glab never picks
    the project from another remote.
    """

    name = "gitlab"
    STATES = {"opened": "OPEN", "merged": "MERGED", "closed": "CLOSED", "locked": "CLOSED"}
    DEVELOPER = 30

    def __init__(self, url: Optional[str]):
        ref = project(url)
        if ref is None:
            raise Refused(f"origin ({url or 'not set'}) isn't a GitLab project URL: the factory pins every "
                          "glab call to origin's project")
        self.host, self.path = ref
        scheme = "http" if (url or "").strip().lower().startswith("http://") else "https"
        self.repo = f"{scheme}://{self.host}/{self.path}"  # a full URL: glab can't read it as a nested group
        self.api_project = "projects/" + quote(self.path, safe="")
        self._operator: Optional[int] = None
        self._can_write: Dict[int, bool] = {}

    def _mr(self, *args: str) -> List[str]:
        return ["glab", "mr", *args, "-R", self.repo]

    def _glab(self, *args: str) -> str:
        return run(self._mr(*args)).stdout

    def _json(self, *args: str):
        return json.loads(self._glab(*args))

    def _api(self, path: str):
        return json.loads(run(["glab", "api", path, "--hostname", self.host]).stdout)

    def _view(self, n) -> dict:
        return self._json("view", str(n), "-F", "json")

    def find_open(self, branch: str) -> List[Tuple[int, str]]:
        """Opened MRs from `branch` in origin's project itself: source_project_id equals
        target_project_id (the target is origin, as every call is pinned to it). An MR without
        both ids is skipped, so a fork's same-named branch never counts."""
        mrs = self._json("list", "--source-branch", branch, "-F", "json") or []
        return [(m["iid"], m["web_url"]) for m in mrs
                if isinstance(m, dict) and m.get("state") == "opened"
                and positive_id(m.get("source_project_id")) is not None
                and positive_id(m.get("source_project_id")) == positive_id(m.get("target_project_id"))]

    def exists(self, branch: str) -> bool:
        return bool(self.find_open(branch))

    def state(self, n) -> str:
        return self.STATES.get(self._view(n).get("state") or "", "OPEN")

    def is_draft(self, n) -> bool:
        return bool(self._view(n).get("draft"))

    def body(self, n) -> str:
        return self._view(n).get("description") or ""

    def set_body(self, n, text: str) -> None:
        self._glab("update", str(n), "--description", text)

    def comment(self, n, body: str) -> None:
        self._glab("note", str(n), "-m", f"{MARKER}\n{body}")

    def ready(self, n) -> None:
        self._glab("update", str(n), "--ready")

    def close(self, n) -> None:
        self._glab("close", str(n))

    def merge(self, n, method: str, sha: Optional[str]) -> None:
        """Merge now with `method` (squash/rebase/merge), pinned to `sha` when given, never setting
        merge-when-pipeline-succeeds (`--auto-merge=false`). Raises Refused if GitLab refuses or
        leaves the MR unmerged."""
        args = (["merge", str(n), "--yes", "--auto-merge=false"]
                + {"squash": ["--squash"], "rebase": ["--rebase"]}.get(method, []))
        if sha:
            args += ["--sha", sha]
        res = run(self._mr(*args), check=False)
        why = (res.stderr or res.stdout).strip()
        if res.returncode == 0 and self.state(n) != "MERGED":
            res.returncode, why = 1, "the MR isn't merged after `glab mr merge`"
        if res.returncode != 0:
            if sha:
                raise Refused(f"GitLab refused to merge MR !{n} at the approved commit {sha[:7]}: {why}")
            raise Refused(f"`glab mr {' '.join(args)}` failed: {why}")

    def comments(self, n) -> List[dict]:
        """The MR's notes, without system notes and the factory's own (marked) notes. A note's
        `user` is its author's numeric id (None when missing or odd); `login` is for display only."""
        notes = self._api(f"{self.api_project}/merge_requests/{n}/notes?per_page=100")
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
                uid = user_id(self._api("user").get("id"))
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
                res = self._api(f"{self.api_project}/members/all/{uid}")
                level = res.get("access_level") if isinstance(res, dict) else None
                allowed = user_id(level) is not None and level >= self.DEVELOPER
            except (Refused, ValueError):
                allowed = False
            self._can_write[uid] = allowed
        return self._can_write[uid]

    def create_draft(self, base: str, head: str, title: str, body: str) -> str:
        out = self._glab("create", "--draft", "--source-branch", head, "--target-branch", base,
                         "--title", title, "--description", body, "--yes")
        urls = [line.strip() for line in out.splitlines() if line.strip().startswith("http")]
        return urls[-1] if urls else out.strip()


_forge = None


def get():
    """The repo's forge, detected once per process. GitLab needs origin's project (see GitLab)."""
    global _forge
    if _forge is None:
        url = origin_url()
        _forge = GitLab(url) if detect(CONFIG, url) == "gitlab" else GitHub()
    return _forge
