"""Acting on jobs from the dashboard (POST /api/jobs/<job>/<action>) and `job merge-pr`."""

import contextlib
import json
import socket
import subprocess
import time
import urllib.error
import urllib.request


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@contextlib.contextmanager
def dashboard(project):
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
        yield base
    finally:
        proc.terminate()
        proc.wait()


def post(url, body=None, headers=None, raw=None):
    """(status, JSON reply) of a POST; headers default to what the page sends."""
    h = {"Content-Type": "application/json", "X-Factory": "1"}
    h.update(headers or {})
    h = {k: v for k, v in h.items() if v is not None}
    data = raw if raw is not None else json.dumps(body if body is not None else {}).encode()
    req = urllib.request.Request(url, data=data, method="POST", headers=h)
    try:
        with urllib.request.urlopen(req) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")


def ready_job(project, n=1):
    project.add_issue(n, title=f"Feature {n}")
    project.bin("run", "--issue", str(n))
    job_id = [j for j in project.jobs() if project.job(j)["issue"] == f"gh:{n}"][0]
    assert project.job(job_id)["stage"] == "ready"
    return job_id


def spec_review_job(project):
    project.config(spec_approval=True)
    project.add_issue(1)
    project.bin("run", "--issue", "1")
    job_id = project.jobs()[0]
    assert project.job(job_id)["stage"] == "spec-review"
    return job_id


# ---- job merge-pr ---------------------------------------------------------------


def test_merge_pr_merges_a_ready_job(project):
    job_id = ready_job(project)
    pr = project.job(job_id)["pr"]
    out = project.bin("job", "merge-pr", job_id).stdout.strip()
    assert out == f"{job_id}: merged PR #{pr}"
    job = project.job(job_id)
    assert job["stage"] == "merged"
    gh = project.gh_state()
    assert gh["prs"][str(pr)]["state"] == "MERGED"
    assert ["pr", "merge", str(pr), "--squash"] in gh["calls"]
    assert not (project.root / ".worktrees" / job_id).exists()
    remote = subprocess.run(["git", "ls-remote", "--heads", "origin", job["branch"]], cwd=project.root,
                            capture_output=True, text=True).stdout
    assert not remote.strip(), "the remote branch is deleted"


def test_merge_pr_refused_by_github_leaves_the_job_ready(project):
    job_id = ready_job(project)
    pr = str(project.job(job_id)["pr"])
    gh = project.gh_state()
    gh["prs"][pr]["merge_error"] = "Pull request is not mergeable: required checks have not passed"
    project.state.write_text(json.dumps(gh))
    before = project.job(job_id)
    res = project.bin("job", "merge-pr", job_id, check=False)
    assert res.returncode == 1
    assert "required checks have not passed" in res.stderr
    assert project.job(job_id) == before
    assert project.gh_state()["prs"][pr]["state"] == "OPEN"
    assert not (project.root / "factory" / "jobs" / job_id / "decision.md").read_text().startswith("ESCALATE")


def test_merge_pr_refuses_a_job_that_isnt_ready(project):
    job_id = spec_review_job(project)
    res = project.bin("job", "merge-pr", job_id, check=False)
    assert res.returncode == 1 and "spec-review" in res.stderr and "not ready" in res.stderr
    assert project.job(job_id)["stage"] == "spec-review"


# ---- POST /api/jobs/<job>/<action> --------------------------------------------------


def test_dashboard_approves_and_sends_spec_feedback(project):
    job_id = spec_review_job(project)
    with dashboard(project) as base:
        code, res = post(f"{base}/api/jobs/{job_id}/feedback", {"text": "Use CSV"})
        assert code == 200 and "spec-feedback-1.md" in res["output"]
        job = project.job(job_id)
        assert job["stage"] == "spec" and "spec-feedback-1.md" in job["notes"]
        project.bin("run", "--issue", "1")
        assert project.job(job_id)["stage"] == "spec-review"
        code, res = post(f"{base}/api/jobs/gh:1/approve-spec")
        assert code == 200 and "spec approved" in res["output"]
        job = project.job(job_id)
        assert job["stage"] == "build"
        assert job["notes"] == ["spec-approval.md", "spec-feedback-1.md"]


def test_dashboard_feedback_reject_and_merge_on_ready_jobs(project):
    first, second = ready_job(project, 1), ready_job(project, 2)
    with dashboard(project) as base:
        # wrong stage: the script's message comes back as a 409
        code, res = post(f"{base}/api/jobs/{first}/approve-spec")
        assert code == 409 and "not spec-review" in res["error"] and not res["error"].startswith("job: ")
        assert project.job(first)["stage"] == "ready"

        code, res = post(f"{base}/api/jobs/{first}/reject", {"text": "Not needed"})
        assert code == 200 and res["output"] == f"{first}: rejected"
        assert project.job(first)["stage"] == "rejected"
        assert "Not needed" in (project.root / "factory" / "jobs" / first / "rejection.md").read_text()

        code, res = post(f"{base}/api/jobs/{second}/merge-pr", {"ignored": True})
        pr = project.job(second)["pr"]
        assert code == 200 and res["output"] == f"{second}: merged PR #{pr}"
        assert project.job(second)["stage"] == "merged"
        assert project.gh_state()["prs"][str(pr)]["state"] == "MERGED"


def test_dashboard_feedback_on_a_ready_job_starts_a_build(project):
    job_id = ready_job(project)
    with dashboard(project) as base:
        code, res = post(f"{base}/api/jobs/{job_id}/feedback", {"text": "Rename the file"})
        assert code == 200, res
        job = project.job(job_id)
        assert job["stage"] == "build" and "feedback-1.md" in job["notes"]
        assert "Rename the file" in (project.root / "factory" / "jobs" / job_id / "feedback-1.md").read_text()


def test_dashboard_refuses_bad_job_actions(project):
    job_id = ready_job(project)
    path = project.root / "factory" / "jobs" / job_id / "job.json"
    before = path.read_text()
    with dashboard(project) as base:
        url = f"{base}/api/jobs/{job_id}"
        cases = [
            (403, f"{url}/reject", {"text": "x"}, {"Origin": "http://evil.test"}, None),
            (403, f"{url}/merge-pr", {}, {"X-Factory": None}, None),
            (403, f"{url}/merge-pr", {}, {"Host": "evil.test"}, None),
            (403, f"{url}/merge-pr", {}, {"Host": "evil.test", "Origin": "http://evil.test"}, None),
            (415, f"{url}/merge-pr", None, {"Content-Type": "text/plain"}, b"{}"),
            (413, f"{url}/merge-pr", None, {}, b""),
            (400, f"{url}/merge-pr", None, {}, b"[1]"),
            (400, f"{url}/merge-pr", None, {}, b"not json"),
            (404, f"{base}/api/jobs/no-such-job/feedback", {"text": "x"}, {}, None),
            (404, f"{base}/api/jobs/999-nope/feedback", {"text": "x"}, {}, None),
            (404, f"{base}/api/jobs/gh:999/feedback", {"text": "x"}, {}, None),
            (404, f"{base}/api/jobs/..%2F..%2F{job_id}/feedback", {"text": "x"}, {}, None),
            (404, f"{url}/merge", {}, {}, None),
            (400, f"{url}/feedback", {"text": "  "}, {}, None),
            (400, f"{url}/reject", {}, {}, None),
            (400, f"{url}/reject", {"text": 5}, {}, None),
        ]
        for status, u, body, headers, raw in cases:
            code, res = post(u, body, headers, raw)
            assert code == status, (u, headers, raw, code, res)
            assert path.read_text() == before, (u, headers)
        assert project.gh_state()["prs"][str(project.job(job_id)["pr"])]["state"] == "OPEN"
        # the Host check also guards new tasks
        code, _ = post(f"{base}/api/tasks", {"title": "t", "body": "b"}, {"Host": "evil.test"})
        assert code == 403


# ---- reads: the loopback Host check, events.jsonl, the page as a static file ---------------


def get(url, host=None, method="GET"):
    """(status, body bytes) of a GET or HEAD, optionally with another Host header."""
    req = urllib.request.Request(url, method=method, headers={"Host": host} if host else {})
    try:
        with urllib.request.urlopen(req) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


def logged_job(project):
    project.add_issue(1)
    job_id = project.bin("job", "create", "1").stdout.strip()
    project.bin("job", "event", job_id, "note", "msg=<img src=x onerror=alert(1)>")
    return job_id


def read_paths(job_id):
    return ["/", "/dashboard.html", "/jobs/index.json", f"/jobs/{job_id}/events.jsonl", "/api/queue", "/api/info"]


def test_dashboard_reads_refuse_a_foreign_host(project):
    job_id = logged_job(project)
    with dashboard(project) as base:
        for path in read_paths(job_id) + ["/api/nope", "/config.json"]:
            code, body = get(base + path, host="evil.test")
            assert code == 403, path
            assert json.loads(body) == {"error": "the Host header isn't 127.0.0.1 or localhost"}, path
        code, body = get(base + "/dashboard.html", host="evil.test", method="HEAD")
        assert code == 403 and body == b""
        code, _ = get(base + "/dashboard.html", host="127.0.0.1.evil.test:80")
        assert code == 403


def test_dashboard_reads_work_with_a_loopback_host(project):
    job_id = logged_job(project)
    with dashboard(project) as base:
        port = base.rsplit(":", 1)[1]
        for host in (None, f"localhost:{port}"):
            for path in read_paths(job_id):
                code, _ = get(base + path, host=host)
                assert code == 200, (host, path)
            code, _ = get(base + "/dashboard.html", host=host, method="HEAD")
            assert code == 200
        code, body = get(f"{base}/jobs/{job_id}/events.jsonl")
        assert json.loads(body.decode().splitlines()[-1])["msg"] == "<img src=x onerror=alert(1)>"


def test_the_page_still_works_as_a_static_file(project):
    import re
    import sys
    job_id = logged_job(project)
    port = free_port()
    proc = subprocess.Popen([sys.executable, "-m", "http.server", str(port), "--bind", "127.0.0.1"],
                            cwd=project.root / "factory", stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    base = f"http://127.0.0.1:{port}"
    try:
        for _ in range(50):
            try:
                urllib.request.urlopen(base + "/dashboard.html", timeout=1)
                break
            except OSError:
                time.sleep(0.1)
        code, page = get(base + "/dashboard.html")
        assert code == 200
        html = page.decode()
        assert "events.jsonl" in html and "Timeline" in html
        code, _ = get(f"{base}/jobs/{job_id}/events.jsonl")
        assert code == 200
        refs = re.findall(r"""(?:src|href)\s*=\s*["']([^"']*)""", html)
        assert not [r for r in refs if re.match(r"\s*(https?:)?//", r)], refs
    finally:
        proc.terminate()
        proc.wait()
