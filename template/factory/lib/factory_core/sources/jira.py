"""Jira tickets (config sources.jira), over the Atlassian MCP or the REST API.

transport "mcp" (default): the factory's scripts never call Jira. They read tickets
  from a local cache and queue what they want to say or change in an outbox. The
  `courier` agent, which has the Atlassian MCP server, delivers the outbox and
  refreshes the cache through `factory/bin/sources` (which validates what it gets).
  Use it where someone has signed in to the Atlassian MCP (Claude Code or Kiro).

transport "rest": the scripts call the REST API directly with a token from the
  environment. Use it headless (cron, CI) where no one can do the MCP sign-in.
  Cloud: auth "basic" (email + API token), api 3. Server/Data Center: auth "bearer"
  (personal access token), api 2.

Either way, only tickets matching `jql` that carry the queue label are tasks, and the
ticket text reaches agents only as quoted data. Trust compares stable account ids
(`author_id`: Cloud `accountId`, Server/Data Center `name`), never display names, which
anyone can change; display names are kept only to show who wrote what.
"""

from __future__ import annotations

import base64
import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Dict, List, Optional, Tuple

from ..common import JOBS, Refused, now, write_atomic
from .base import Source, TaskData, label_change

CACHE = JOBS / "_sources" / "jira"
TICKET_FIELDS = ("key", "title", "body", "author", "author_id", "url", "status_category", "labels", "comments")


# ---- Atlassian Document Format (Jira Cloud v3) ---------------------------------


def adf_to_text(node) -> str:
    if node is None:
        return ""
    if isinstance(node, str):
        return node
    t = node.get("type")
    if t == "text":
        return node.get("text", "")
    if t == "hardBreak":
        return "\n"
    inner = "".join(adf_to_text(c) for c in node.get("content") or [])
    if t in ("paragraph", "heading", "codeBlock", "blockquote"):
        return inner + "\n\n"
    if t == "listItem":
        return "- " + inner.strip() + "\n"
    if t == "mention":
        return node.get("attrs", {}).get("text", "@someone")
    return inner


def text_to_adf(text: str) -> dict:
    paras = [p for p in text.split("\n\n")]
    content = []
    for p in paras:
        lines = p.split("\n")
        inline = []
        for i, line in enumerate(lines):
            if line:
                inline.append({"type": "text", "text": line})
            if i < len(lines) - 1:
                inline.append({"type": "hardBreak"})
        content.append({"type": "paragraph", "content": inline})
    return {"type": "doc", "version": 1, "content": content}


class Jira(Source):
    name = "jira"

    def __init__(self, cfg: dict):
        super().__init__(cfg)
        self.transport = cfg.get("transport", "mcp")
        self.labels = cfg.get("labels") or {"queue": "factory", "needs_info": "factory-needs-info",
                                             "needs_human": "factory-needs-human", "approved": "factory-approved"}
        self.transitions: Dict[str, str] = cfg.get("transitions") or {}
        self.operators = set(cfg.get("operators") or [])
        self.jql = cfg.get("jql") or f'labels = "{self.labels["queue"]}" AND statusCategory != Done'
        self.site = (cfg.get("url") or "").rstrip("/")

    # ==== shared ================================================================

    def _task(self, t: dict) -> TaskData:
        reporter = t.get("author") or "?"
        trusted_ids = ({t["author_id"]} if t.get("author_id") else set()) | self.operators
        comments = []
        for c in t.get("comments") or []:
            factory = self.is_factory(c.get("body", ""))
            who = c.get("author") or "?"
            comments.append({"who": "factory" if factory else who, "body": self.strip_marker(c.get("body", "")),
                             "at": c.get("created", ""), "factory": factory,
                             "trusted": factory or bool(c.get("author_id") and c["author_id"] in trusted_ids)})
        return TaskData(f"jira:{t['key']}", t["title"], t.get("body") or "", reporter, t.get("url") or "",
                        t.get("status_category") != "done", self.labels["queue"] in (t.get("labels") or []), comments)

    def pr_link(self, ref: str, partial: bool = False) -> str:
        return f"Jira: {ref}" + (f" ({self.site}/browse/{ref})" if self.site else "")

    def pr_title_prefix(self, ref: str) -> str:
        return f"{ref}: "  # Jira's development panel links PRs whose title starts with the key

    def list_ready(self) -> List[Tuple[str, str]]:
        return self._mcp_ready() if self.transport == "mcp" else self._rest_ready()

    def fetch(self, ref: str) -> TaskData:
        return self._task(self._mcp_ticket(ref) if self.transport == "mcp" else self._rest_ticket(ref))

    def comment(self, ref: str, body: str) -> None:
        self._send(ref, "comment", body=f"{self.marker}\n{body}")

    def reply(self, ref: str, body: str) -> None:
        self._send(ref, "comment", body=body)

    def mark(self, ref: str, state: str) -> None:
        current = (self._mcp_ticket(ref) if self.transport == "mcp" else self._rest_ticket(ref)).get("labels") or []
        add, remove = label_change(current, self.labels, state)
        if add or remove:
            self._send(ref, "labels", add=add, remove=remove)
        if self.transitions.get(state):
            self._send(ref, "transition", to=self.transitions[state])

    def _send(self, ref: str, op: str, **kw) -> None:
        if self.transport == "mcp":
            self._enqueue(dict(kw, op=op, key=ref))
        else:
            self._rest_do(ref, op, **kw)

    # ==== mcp transport: cache + outbox, delivered by the courier ===============

    def _mcp_ticket(self, ref: str) -> dict:
        p = CACHE / "tickets" / f"{ref}.json"
        if not p.exists():
            raise Refused(f"jira:{ref} isn't in the local cache yet; the courier syncs it "
                          "(factory/bin/sources sync)")
        return json.loads(p.read_text())

    def _mcp_ready(self) -> List[Tuple[str, str]]:
        p = CACHE / "ready.json"
        if not p.exists():
            return []
        out = []
        for key in json.loads(p.read_text()).get("keys", []):
            try:
                out.append((key, self._mcp_ticket(key)["title"]))
            except Refused:
                continue
        return out

    def _outbox(self) -> List[dict]:
        p = CACHE / "outbox.jsonl"
        return [json.loads(l) for l in p.read_text().splitlines() if l.strip()] if p.exists() else []

    def _acked(self) -> set:
        p = CACHE / "acked.json"
        return set(json.loads(p.read_text())) if p.exists() else set()

    def _enqueue(self, op: dict) -> None:
        ops = self._outbox()
        op = dict(op, id=(max([o["id"] for o in ops], default=0) + 1), queued=now())
        CACHE.mkdir(parents=True, exist_ok=True)
        with (CACHE / "outbox.jsonl").open("a") as f:
            f.write(json.dumps(op) + "\n")
        if op["op"] == "labels":  # keep the cache in step, so the next mark sees the change
            p = CACHE / "tickets" / f"{op['key']}.json"
            if p.exists():
                t = json.loads(p.read_text())
                t["labels"] = [l for l in t.get("labels", []) if l not in op["remove"]] + op["add"]
                write_atomic(p, json.dumps(t, indent=2) + "\n")
        if op["op"] == "comment":
            p = CACHE / "tickets" / f"{op['key']}.json"
            if p.exists():
                t = json.loads(p.read_text())
                t.setdefault("comments", []).append({"author": "factory", "body": op["body"], "created": now()})
                write_atomic(p, json.dumps(t, indent=2) + "\n")

    def pending(self) -> List[dict]:
        acked = self._acked()
        return [o for o in self._outbox() if o["id"] not in acked]

    def ack(self, ids: List[int]) -> int:
        known = {o["id"] for o in self._outbox()}
        bad = [i for i in ids if i not in known]
        if bad:
            raise Refused(f"no outbox ops {bad}")
        acked = self._acked() | set(ids)
        write_atomic(CACHE / "acked.json", json.dumps(sorted(acked)) + "\n")
        return len(ids)

    def watch(self, refs: List[str]) -> None:
        write_atomic(CACHE / "watch.json", json.dumps(sorted(set(refs))) + "\n")

    def brief(self) -> dict:
        """What the courier needs: the ops to deliver, the JQL, the keys to refresh."""
        watch = json.loads((CACHE / "watch.json").read_text()) if (CACHE / "watch.json").exists() else []
        return {"source": "jira", "site": self.site, "jql": self.jql, "watch": watch, "ops": self.pending(),
                "ticket_fields": list(TICKET_FIELDS)}

    def import_tickets(self, payload: dict) -> Tuple[int, int]:
        """Validate and cache what the courier read. Returns (tickets, ready)."""
        if not isinstance(payload, dict) or not isinstance(payload.get("tickets"), list):
            raise Refused('expected {"ready": [keys], "tickets": [ticket, ...]}')
        tickets = payload["tickets"]
        for t in tickets:
            missing = [f for f in ("key", "title") if not t.get(f)]
            if missing:
                raise Refused(f"ticket missing {missing}: {json.dumps(t)[:200]}")
            if not re.fullmatch(r"[A-Z][A-Z0-9_]+-\d+", str(t["key"])):
                raise Refused(f"bad Jira key {t['key']!r}")
            if not isinstance(t.get("labels", []), list) or not isinstance(t.get("comments", []), list):
                raise Refused(f"{t['key']}: labels and comments must be lists")
            if t.get("status_category") not in (None, "new", "indeterminate", "done"):
                raise Refused(f"{t['key']}: status_category is new, indeterminate or done")
            if not isinstance(t.get("author_id"), str) or not t["author_id"]:
                raise Refused(f"{t['key']}: author_id (the reporter's account id) is missing")
            if any(not isinstance(c, dict) or not isinstance(c.get("author_id"), str) or not c["author_id"]
                   for c in t["comments"]):
                raise Refused(f"{t['key']}: every comment needs author_id (its author's account id)")
            clean = {f: t.get(f) for f in TICKET_FIELDS}
            clean["comments"] = [{"author": str(c.get("author", "?")), "author_id": c["author_id"],
                                  "body": str(c.get("body", "")), "created": str(c.get("created", ""))}
                                 for c in t.get("comments") or []]
            write_atomic(CACHE / "tickets" / f"{t['key']}.json", json.dumps(clean, indent=2) + "\n")
        ready = payload.get("ready")
        if ready is not None:
            keys = [k for k in ready if (CACHE / "tickets" / f"{k}.json").exists()]
            # the queue label is the trust boundary: a ticket without it is never ready
            keys = [k for k in keys if self.labels["queue"] in (self._mcp_ticket(k).get("labels") or [])]
            write_atomic(CACHE / "ready.json", json.dumps({"keys": keys, "synced": now()}) + "\n")
        return len(tickets), len(ready or [])

    def needs_courier(self) -> Optional[str]:
        if self.transport != "mcp":
            return None
        pending = len(self.pending())
        ready = CACHE / "ready.json"
        if not ready.exists():
            return "never synced"
        if pending:
            return f"{pending} outbox op{'s' if pending != 1 else ''} to deliver"
        if time.time() - ready.stat().st_mtime > float(self.cfg.get("sync_minutes", 5)) * 60:
            return "queue older than sync_minutes"
        return None

    # ==== rest transport =========================================================

    def _api(self) -> str:
        return f"{self.site}/rest/api/{self.cfg.get('api', 3)}"

    def _request(self, method: str, path: str, body: Optional[dict] = None) -> dict:
        if not self.site:
            raise Refused("sources.jira.url isn't set")
        auth = self.cfg.get("auth", "basic")
        token = os.environ.get(self.cfg.get("token_env", "JIRA_API_TOKEN"), "")
        if not token:
            raise Refused(f"set {self.cfg.get('token_env', 'JIRA_API_TOKEN')} for the Jira REST transport")
        if auth == "basic":
            email = os.environ.get(self.cfg.get("email_env", "JIRA_EMAIL"), "")
            cred = "Basic " + base64.b64encode(f"{email}:{token}".encode()).decode()
        else:
            cred = f"Bearer {token}"
        req = urllib.request.Request(self._api() + path, method=method,
                                     data=json.dumps(body).encode() if body is not None else None,
                                     headers={"Authorization": cred, "Accept": "application/json",
                                              "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                raw = r.read()
        except urllib.error.HTTPError as e:
            raise Refused(f"Jira {method} {path}: HTTP {e.code} {e.read()[:300]!r}")
        except urllib.error.URLError as e:
            raise Refused(f"Jira {method} {path}: {e.reason}")
        return json.loads(raw) if raw else {}

    def _rest_ready(self) -> List[Tuple[str, str]]:
        if int(self.cfg.get("api", 3)) >= 3:
            data = self._request("POST", "/search/jql", {"jql": self.jql, "fields": ["summary", "labels"],
                                                         "maxResults": 100})
        else:
            data = self._request("GET", "/search?" + urllib.parse.urlencode(
                {"jql": self.jql, "fields": "summary,labels", "maxResults": 100}))
        out = []
        for i in data.get("issues") or []:
            if self.labels["queue"] in (i["fields"].get("labels") or []):
                out.append((i["key"], i["fields"].get("summary") or i["key"]))
        return out

    def _rest_ticket(self, ref: str) -> dict:
        i = self._request("GET", f"/issue/{urllib.parse.quote(ref)}?fields=summary,description,reporter,status,labels,comment")
        f = i["fields"]
        v3 = int(self.cfg.get("api", 3)) >= 3
        text = (lambda x: adf_to_text(x).strip()) if v3 else (lambda x: (x or "").strip())
        who = lambda u: (u or {}).get("displayName") or (u or {}).get("name") or "?"
        # the account id trust compares: accountId on Cloud, the username (name, else key) on Server/DC
        uid = lambda u: (u or {}).get("accountId") or (u or {}).get("name") or (u or {}).get("key") or ""
        return {"key": i["key"], "title": f.get("summary") or i["key"], "body": text(f.get("description")),
                "author": who(f.get("reporter")), "author_id": uid(f.get("reporter")),
                "url": f"{self.site}/browse/{i['key']}",
                "status_category": ((f.get("status") or {}).get("statusCategory") or {}).get("key", "new"),
                "labels": f.get("labels") or [],
                "comments": [{"author": who(c.get("author")), "author_id": uid(c.get("author")),
                              "body": text(c.get("body")), "created": c.get("created", "")}
                             for c in (f.get("comment") or {}).get("comments") or []]}

    def _rest_do(self, ref: str, op: str, **kw) -> None:
        key = urllib.parse.quote(ref)
        v3 = int(self.cfg.get("api", 3)) >= 3
        if op == "comment":
            self._request("POST", f"/issue/{key}/comment", {"body": text_to_adf(kw["body"]) if v3 else kw["body"]})
        elif op == "labels":
            self._request("PUT", f"/issue/{key}", {"update": {"labels": [{"add": l} for l in kw["add"]]
                                                                         + [{"remove": l} for l in kw["remove"]]}})
        elif op == "transition":
            options = self._request("GET", f"/issue/{key}/transitions").get("transitions") or []
            match = [t for t in options if kw["to"].lower() in (t.get("name", "").lower(),
                                                                (t.get("to") or {}).get("name", "").lower())]
            if not match:
                raise Refused(f"{ref}: no transition to {kw['to']!r} (have: {', '.join(t.get('name', '') for t in options)})")
            self._request("POST", f"/issue/{key}/transitions", {"transition": {"id": match[0]["id"]}})
