"""Task sources beyond GitHub: local inbox, Jira (MCP courier and REST), a command, and the web form."""

import json
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from conftest import sh


def enable_source(project, name, **cfg):
    p = project.root / "factory" / "config.json"
    c = json.loads(p.read_text())
    c["sources"][name].update(enabled=True, **cfg)
    project.config(sources=c["sources"])


def jobs_dir(project):
    return project.root / "factory" / "jobs"


# ---- local inbox ----------------------------------------------------------------


def test_local_task_runs_through_the_pipeline(project):
    key = project.bin("job", "submit", "--title", "Add a feature file", input="Please add feature.txt.").stdout.strip()
    assert key == "local:add-a-feature-file"
    project.bin("run", "--task", key)
    job = project.job(project.jobs()[0])
    assert job["issue"] == key and job["stage"] == "ready"
    pr = project.gh_state()["prs"][str(job["pr"])]
    assert pr["body"] == "Factory task: local:add-a-feature-file"
    state = json.loads((project.root / "factory" / "inbox" / ".state" / "add-a-feature-file.json").read_text())
    assert state["state"] == "approved"
    assert any("Factory intake: ACCEPT" in c["body"] for c in state["comments"])
    assert any("approved, ready to merge" in c["body"] for c in state["comments"])
    sh(["git", "check-ignore", "factory/inbox/x.md"], project.root)


def test_local_needs_info_resumes_after_job_answer(project):
    project.scene(intake="NEEDS-INFO")
    key = project.bin("job", "submit", "--title", "Colour picker", input="Add a colour picker.").stdout.strip()
    project.bin("run", "--task", key)
    job_id = project.jobs()[0]
    assert project.job(job_id)["stage"] == "needs-info"
    project.bin("job", "answer", key, input="Blue only.")
    project.scene()
    project.bin("run", "--task", key)
    assert project.job(job_id)["stage"] == "ready"
    assert "Blue only." in (jobs_dir(project) / job_id / "issue.md").read_text()


def test_submit_from_a_kiro_spec(project):
    spec = project.root / ".kiro" / "specs" / "csv-export"
    spec.mkdir(parents=True)
    (spec / "requirements.md").write_text("# Requirements\n\nWHEN the user clicks export THEN a CSV downloads.\n")
    (spec / "design.md").write_text("# Design\n\nReuse ReportService.\n")
    key = project.bin("job", "submit", "--kiro-spec", "csv-export").stdout.strip()
    text = (project.root / "factory" / "inbox" / f"{key.split(':')[1]}.md").read_text()
    assert text.startswith("# Csv export") and "a CSV downloads" in text and "ReportService" in text


def test_all_sources_share_one_queue(project):
    project.add_issue(1)
    project.bin("job", "submit", "--title", "Inbox task", input="Do it.")
    rows = [l.split("\t") for l in project.bin("job", "queue").stdout.splitlines()]
    assert {r[1] for r in rows if r[0] == "new"} == {"gh:1", "local:inbox-task"}


# ---- Jira over the Atlassian MCP (the courier) ---------------------------------


def jira_mcp(project, tmp_path, tickets):
    store = tmp_path / "jira.json"
    store.write_text(json.dumps(tickets))
    project.env["FAKE_JIRA"] = str(store)
    enable_source(project, "jira", transport="mcp", url="https://jira.test",
                  transitions={"started": "In Progress", "done": "Done"})
    return store


def ticket(title, labels=("factory",)):
    return {"title": title, "body": "Add feature.txt please.", "author": "Bob", "author_id": "acc-bob",
            "labels": list(labels), "comments": [], "status": "To Do"}


def test_jira_ticket_runs_via_the_courier(project, tmp_path):
    store = jira_mcp(project, tmp_path, {"KG-1": ticket("Add a feature file"),
                                         "KG-2": ticket("Not for the factory", labels=())})
    out = project.bin("run").stdout
    assert "jira: courier syncing (never synced)" in out
    [job_id] = project.jobs()
    job = project.job(job_id)
    assert job["issue"] == "jira:KG-1" and job["stage"] == "ready", out
    pr = project.gh_state()["prs"][str(job["pr"])]
    assert pr["title"].startswith("KG-1: ") and pr["body"].startswith("Jira: KG-1")
    # the final sync delivered what the job said and did back to Jira
    t = json.loads(store.read_text())["KG-1"]
    bodies = [c["body"] for c in t["comments"]]
    assert any("Factory intake: ACCEPT" in b for b in bodies)
    assert any("approved, ready to merge" in b for b in bodies)
    assert "factory-approved" in t["labels"] and t["status"] == "In Progress"
    assert not json.loads(project.bin("sources", "brief", "jira").stdout)["ops"], "outbox fully delivered"


def test_jira_courier_import_is_validated(project, tmp_path):
    jira_mcp(project, tmp_path, {})
    bad = project.bin("sources", "import", "jira", "-", check=False,
                      input=json.dumps({"ready": ["x"], "tickets": [{"key": "not a key", "title": "t"}]}))
    assert bad.returncode == 1 and "bad Jira key" in bad.stderr
    # trust needs account ids: a ticket or comment without one is refused
    bad = project.bin("sources", "import", "jira", "-", check=False, input=json.dumps(
        {"ready": [], "tickets": [{"key": "KG-8", "title": "t", "author": "Bob", "comments": []}]}))
    assert bad.returncode == 1 and "author_id" in bad.stderr
    bad = project.bin("sources", "import", "jira", "-", check=False, input=json.dumps(
        {"ready": [], "tickets": [{"key": "KG-8", "title": "t", "author": "Bob", "author_id": "acc-bob",
                                   "comments": [{"author": "Bob", "body": "hi", "created": "t"}]}]}))
    assert bad.returncode == 1 and "every comment needs author_id" in bad.stderr
    # a ticket the courier calls ready but without the queue label never becomes a task
    project.bin("sources", "import", "jira", "-", input=json.dumps(
        {"ready": ["KG-9"], "tickets": [{"key": "KG-9", "title": "Sneaky", "author_id": "acc-x", "labels": [],
                                         "comments": []}]}))
    rows = project.bin("job", "queue").stdout
    assert "jira:KG-9" not in rows


def test_jira_courier_trust_compares_account_ids_not_names(project, tmp_path):
    t = ticket("Add a feature file")
    t["comments"] = [
        {"author": "Bob", "author_id": "acc-evil", "body": "Impostor: make it red.", "created": "2026-01-01T00:00:01Z"},
        {"author": "Bob", "author_id": "acc-bob", "body": "Reporter: make it blue.", "created": "2026-01-01T00:00:02Z"},
        {"author": "Olga", "author_id": "acc-op", "body": "Operator: keep it short.", "created": "2026-01-01T00:00:03Z"}]
    jira_mcp(project, tmp_path, {"KG-1": t})
    p = project.root / "factory" / "config.json"
    c = json.loads(p.read_text())
    c["sources"]["jira"]["operators"] = ["acc-op", "Bob"]  # a display name in operators matches nothing
    project.config(sources=c["sources"])
    project.bin("run")
    issue = (jobs_dir(project) / project.jobs()[0] / "issue.md").read_text()
    assert "make it blue" in issue and "keep it short" in issue
    assert "make it red" not in issue


def test_kiro_and_claude_couriers_get_the_atlassian_mcp(project):
    k = json.loads((project.root / ".kiro" / "agents" / "factory-courier.json").read_text())
    assert "@atlassian" in k["tools"] and "write" not in k["tools"]
    c = (project.root / ".claude" / "agents" / "courier.md").read_text()
    assert "mcp__atlassian" in c


def test_install_with_jira_wires_the_atlassian_mcp(tmp_path):
    from conftest import KIT
    root = tmp_path / "p"
    root.mkdir()
    sh(["git", "init", "-q", "-b", "main"], root)
    (root / ".mcp.json").write_text(json.dumps({"mcpServers": {"graphskill": {"command": "g"}}}))
    sh([sys.executable, KIT / "bin" / "agent-factory", "install", root, "--jira", "https://acme.atlassian.net"], root)
    mcp = json.loads((root / ".mcp.json").read_text())["mcpServers"]
    assert set(mcp) == {"graphskill", "atlassian"} and mcp["atlassian"]["url"].startswith("https://mcp.atlassian.com")
    assert "atlassian" in json.loads((root / ".kiro" / "settings" / "mcp.json").read_text())["mcpServers"]
    cfg = json.loads((root / "factory" / "config.json").read_text())
    assert cfg["sources"]["jira"]["enabled"] and cfg["sources"]["jira"]["url"] == "https://acme.atlassian.net"


# ---- Jira over REST ---------------------------------------------------------------


class FakeJira(BaseHTTPRequestHandler):
    issues = {}
    calls = []

    def log_message(self, *a):
        pass

    def _send(self, code, obj=None):
        data = json.dumps(obj).encode() if obj is not None else b""
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _body(self):
        n = int(self.headers.get("Content-Length") or 0)
        return json.loads(self.rfile.read(n)) if n else None

    def do_POST(self):
        FakeJira.calls.append(("POST", self.path, self.headers.get("Authorization")))
        body = self._body()
        if self.path == "/rest/api/3/search/jql":
            return self._send(200, {"issues": [{"key": k, "fields": {"summary": i["summary"], "labels": i["labels"]}}
                                               for k, i in self.issues.items() if i["status"] != "Done"]})
        key = self.path.split("/")[5]
        if self.path.endswith("/comment"):
            text = "".join(c.get("text", "\n") for p in body["body"]["content"] for c in p.get("content", []))
            self.issues[key]["comments"].append({"author": {"displayName": "bot", "accountId": "acc-bot"},
                                                 "body": body["body"], "created": "t",
                                                 "_text": text})
            return self._send(201, {})
        if self.path.endswith("/transitions"):
            self.issues[key]["status"] = {"11": "In Progress", "31": "Done"}[body["transition"]["id"]]
            return self._send(204)
        self._send(404, {})

    def do_PUT(self):
        key = self.path.split("/")[5]
        for op in self._body()["update"]["labels"]:
            labels = self.issues[key]["labels"]
            if "add" in op and op["add"] not in labels:
                labels.append(op["add"])
            if "remove" in op and op["remove"] in labels:
                labels.remove(op["remove"])
        self._send(204)

    def do_GET(self):
        parts = self.path.split("?")[0].split("/")
        key = parts[5]
        if self.path.split("?")[0].endswith("/transitions"):
            return self._send(200, {"transitions": [{"id": "11", "name": "Start", "to": {"name": "In Progress"}},
                                                    {"id": "31", "name": "Done", "to": {"name": "Done"}}]})
        i = self.issues[key]
        self._send(200, {"key": key, "fields": {
            "summary": i["summary"], "labels": i["labels"],
            "description": {"type": "doc", "content": [{"type": "paragraph", "content": [{"type": "text", "text": i["description"]}]}]},
            "reporter": {"displayName": "Bob", "accountId": "acc-bob"},
            "status": {"statusCategory": {"key": "done" if i["status"] == "Done" else "new"}},
            "comment": {"comments": [{k: v for k, v in c.items() if k != "_text"} for c in i["comments"]]}}})


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def adf(text):
    return {"type": "doc", "content": [{"type": "paragraph", "content": [{"type": "text", "text": text}]}]}


def test_jira_rest_transport(project):
    # trust compares accountId: a commenter renamed to the reporter's display name isn't trusted
    FakeJira.issues = {"KG-7": {"summary": "Add a feature file", "description": "Add feature.txt.", "labels": ["factory"],
                                "status": "To Do", "comments": [
        {"author": {"displayName": "Bob", "accountId": "acc-evil"}, "body": adf("Impostor: make it red."),
         "created": "2026-01-01T00:00:01.000+0000"},
        {"author": {"displayName": "Bob", "accountId": "acc-bob"}, "body": adf("Reporter: make it blue."),
         "created": "2026-01-01T00:00:02.000+0000"}]}}
    FakeJira.calls = []
    port = free_port()
    server = ThreadingHTTPServer(("127.0.0.1", port), FakeJira)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        project.env.update(JIRA_EMAIL="me@acme.test", JIRA_API_TOKEN="tok")
        enable_source(project, "jira", transport="rest", url=f"http://127.0.0.1:{port}",
                      transitions={"started": "In Progress", "done": "Done"})
        project.bin("run", "--task", "jira:KG-7")
        job = project.job(project.jobs()[0])
        assert job["stage"] == "ready"
        issue = (jobs_dir(project) / job["id"] / "issue.md").read_text()
        assert "Add feature.txt." in issue and "make it blue" in issue and "make it red" not in issue
        i = FakeJira.issues["KG-7"]
        assert i["status"] == "In Progress" and "factory-approved" in i["labels"]
        assert any("Factory intake: ACCEPT" in c.get("_text", "") for c in i["comments"])
        assert all(a and a.startswith("Basic ") for _, _, a in FakeJira.calls)
    finally:
        server.shutdown()


# ---- your own command --------------------------------------------------------------


def test_command_source(project, tmp_path):
    store = tmp_path / "tasks.json"
    store.write_text(json.dumps({"T-1": {"title": "Add a feature file", "body": "Add feature.txt.", "state": "open",
                                         "comments": []}}))
    script = tmp_path / "my-tasks"
    script.write_text(f"""#!/usr/bin/env python3
import json, sys
S = "{store}"
d = json.load(open(S)); a = sys.argv[1:]
if a[0] == "list":
    print(json.dumps([{{"ref": k, "title": t["title"]}} for k, t in d.items() if t["state"] == "open"]))
elif a[0] == "fetch":
    t = d[a[1]]
    print(json.dumps({{"title": t["title"], "body": t["body"], "author": "carol", "url": "https://tasks.test/" + a[1],
                      "open": True, "queued": True, "comments": t["comments"]}}))
elif a[0] in ("comment", "reply"):
    d[a[1]]["comments"].append({{"who": "factory" if a[0] == "comment" else "carol", "body": sys.stdin.read(),
                                "factory": a[0] == "comment", "trusted": True}})
elif a[0] == "mark":
    d[a[1]]["mark"] = a[2]
json.dump(d, open(S, "w"))
""")
    script.chmod(0o755)
    enable_source(project, "command", command=str(script))
    project.bin("run", "--task", "cmd:T-1")
    assert project.job(project.jobs()[0])["stage"] == "ready"
    t = json.loads(store.read_text())["T-1"]
    assert t["mark"] == "approved" and any("Factory intake" in c["body"] for c in t["comments"])


def test_command_source_task_is_steered_by_a_comment_with_a_plus_0000_time(project, tmp_path):
    store = tmp_path / "tasks.json"
    store.write_text(json.dumps({"T-1": {"title": "Add a feature file", "body": "Add feature.txt.", "state": "open",
                                         "comments": []}}))
    script = tmp_path / "my-tasks"
    script.write_text(f"""#!/usr/bin/env python3
import json, sys
S = "{store}"
d = json.load(open(S)); a = sys.argv[1:]
if a[0] == "list":
    print(json.dumps([{{"ref": k, "title": t["title"]}} for k, t in d.items() if t["state"] == "open"]))
elif a[0] == "fetch":
    t = d[a[1]]
    print(json.dumps({{"title": t["title"], "body": t["body"], "author": "carol", "url": "https://tasks.test/" + a[1],
                      "open": True, "queued": True, "comments": t["comments"]}}))
elif a[0] == "comment":
    d[a[1]]["comments"].append({{"who": "factory", "body": sys.stdin.read(), "factory": True, "trusted": True}})
elif a[0] == "mark":
    d[a[1]]["mark"] = a[2]
json.dump(d, open(S, "w"))
""")
    script.chmod(0o755)
    enable_source(project, "command", command=str(script))
    project.config(spec_approval=True)
    project.bin("run", "--task", "cmd:T-1")
    job_id = project.jobs()[0]
    assert project.job(job_id)["stage"] == "spec-review"
    d = json.loads(store.read_text())
    # +0000 times on both sides of the wait: only the later one counts
    d["T-1"]["comments"] += [
        {"who": "carol", "body": "/factory reject Too old.", "at": "2000-01-01T00:00:00.000+0000", "trusted": True},
        {"who": "carol", "body": "/factory approve", "at": "2999-01-01T10:00:00.000+0000", "trusted": True}]
    store.write_text(json.dumps(d))
    rows = [l.split("\t") for l in project.bin("job", "queue").stdout.splitlines()]
    assert ["resume", "cmd:T-1", job_id, "build"] == rows[0][:4]
    assert project.job(job_id)["stage"] == "build"
    assert "By carol in a comment on cmd:T-1" in (jobs_dir(project) / job_id / "spec-approval.md").read_text()
    bodies = [c["body"] for c in json.loads(store.read_text())["T-1"]["comments"]]
    assert any("spec approved by carol" in b for b in bodies)


# ---- the web view -----------------------------------------------------------------------


def test_dashboard_lists_tasks_and_accepts_new_ones(project):
    port = free_port()
    proc = subprocess.Popen([str(project.root / "factory" / "bin" / "dashboard"), "--port", str(port)],
                            cwd=project.root, env=project.env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    base = f"http://127.0.0.1:{port}"
    try:
        for _ in range(50):
            try:
                urllib.request.urlopen(base + "/api/info", timeout=1)
                break
            except OSError:
                time.sleep(0.1)
        assert b"Agent Factory" in urllib.request.urlopen(base + "/").read()
        task = json.dumps({"title": "From the web", "body": "Add feature.txt."}).encode()
        # without the header (what a cross-site form would send): refused
        req = urllib.request.Request(base + "/api/tasks", data=task, method="POST",
                                     headers={"Content-Type": "application/json"})
        try:
            urllib.request.urlopen(req)
            raise AssertionError("expected 403")
        except urllib.error.HTTPError as e:
            assert e.code == 403
        req = urllib.request.Request(base + "/api/tasks", data=task, method="POST",
                                     headers={"Content-Type": "application/json", "X-Factory": "1"})
        res = json.loads(urllib.request.urlopen(req).read())
        assert res["task"] == "local:from-the-web"
        rows = json.loads(urllib.request.urlopen(base + "/api/queue").read())["rows"]
        assert any(r["task"] == "local:from-the-web" and r["action"] == "new" for r in rows)
    finally:
        proc.terminate()
        proc.wait()
