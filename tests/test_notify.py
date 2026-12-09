"""The notify hook (config.json `notify`) and the notify-slack example."""

import json
import os
import shlex
import subprocess
import sys
import threading
import time
from fnmatch import fnmatch
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from conftest import KIT

STAGES = ["spec-review", "needs-info", "needs-human", "ready", "merged", "rejected"]

RECORDER = """#!/usr/bin/env python3
import json, os, sys
env = {k: os.environ.get(k) for k in ("FACTORY_JOB_ID", "FACTORY_TASK_KEY", "FACTORY_TASK_TITLE",
                                      "FACTORY_STAGE", "FACTORY_TASK_URL", "FACTORY_PR_URL")}
with open(sys.argv[1], "a") as f:
    f.write(json.dumps({"env": env, "stdin": sys.stdin.read(), "cwd": os.getcwd()}) + "\\n")
print("recorded")
"""


def script(path, text):
    path.write_text(text)
    path.chmod(0o755)
    return path


def recorder(project, tmp_path, **cfg):
    """Point notify.command at a script that records each call; return the reader."""
    rec, out = script(tmp_path / "rec.py", RECORDER), tmp_path / "calls.jsonl"
    project.config(notify=dict({"command": f"{shlex.quote(str(rec))} {shlex.quote(str(out))}",
                                "stages": STAGES, "timeout_sec": 10}, **cfg))
    return lambda: [json.loads(line) for line in out.read_text().splitlines()] if out.exists() else []


def park(project, title="Add a feature file"):
    """Create a job for gh:1 and move it to needs-info by hand; returns (job id, result, seconds)."""
    project.add_issue(1, title=title)
    job_id = project.bin("job", "create", "1").stdout.strip()
    (project.root / "factory" / "jobs" / job_id / "intake.md").write_text(
        "DECISION: NEEDS-INFO\nRISK: low\nSURFACES: none\nRESCOPED: no\n\n## Questions\n1. Which colour?\n")
    start = time.monotonic()
    res = project.bin("job", "advance", job_id, "needs-info", check=False)
    return job_id, res, time.monotonic() - start


def log(project, job_id):
    return (project.root / "factory" / "jobs" / job_id / "notify.log").read_text()


def test_default_config_runs_no_notifier(project):
    assert json.loads((project.root / "factory" / "config.json").read_text())["notify"]["command"] is None
    project.add_issue(1)
    project.bin("run", "--issue", "1")
    [job_id] = project.jobs()
    assert project.job(job_id)["stage"] == "ready"
    assert not (project.root / "factory" / "jobs" / job_id / "notify.log").exists()


def test_needs_info_fires_once_with_env_and_message(project, tmp_path):
    calls = recorder(project, tmp_path)
    project.scene(intake="NEEDS-INFO")
    project.add_issue(1)
    project.bin("run", "--issue", "1")
    [job_id] = project.jobs()
    assert project.job(job_id)["stage"] == "needs-info"
    [call] = calls()
    assert call["env"] == {
        "FACTORY_STAGE": "needs-info", "FACTORY_JOB_ID": job_id, "FACTORY_TASK_KEY": "gh:1",
        "FACTORY_TASK_TITLE": "Add a feature file", "FACTORY_TASK_URL": "https://github.test/o/r/issues/1",
        "FACTORY_PR_URL": "",
    }
    assert call["stdin"] == (f'gh:1 "Add a feature file" (job {job_id}): intake has questions for the task\'s author.\n'
                             "Next: answer the questions on the task.\n")
    assert os.path.samefile(call["cwd"], project.root)
    text = log(project, job_id)
    assert "needs-info" in text and "recorded\nexit 0\n" in text


def test_ready_and_merged_fire_but_working_stages_do_not(project, tmp_path):
    calls = recorder(project, tmp_path)
    project.add_issue(1)
    project.bin("run", "--issue", "1")
    job = project.job(project.jobs()[0])
    assert job["stage"] == "ready"
    [ready] = calls()
    assert ready["env"]["FACTORY_STAGE"] == "ready" and ready["env"]["FACTORY_PR_URL"] == job["pr_url"] != ""
    assert ready["stdin"].splitlines()[1] == f"Next: merge PR #{job['pr']}."
    gh = project.gh_state()
    gh["prs"][str(job["pr"])]["state"] = "MERGED"
    project.state.write_text(json.dumps(gh))
    project.bin("job", "queue")
    assert [c["env"]["FACTORY_STAGE"] for c in calls()] == ["ready", "merged"]
    assert calls()[1]["stdin"].splitlines() == [
        f'gh:1 "Add a feature file" (job {job["id"]}): PR #{job["pr"]} is merged.', "Next: nothing to do."]


def test_unlisted_stage_does_not_fire(project, tmp_path):
    calls = recorder(project, tmp_path, stages=["merged"])
    job_id, res, _ = park(project)
    assert res.returncode == 0 and project.job(job_id)["stage"] == "needs-info"
    assert calls() == []
    assert not (project.root / "factory" / "jobs" / job_id / "notify.log").exists()


def test_refused_transition_does_not_fire(project, tmp_path):
    calls = recorder(project, tmp_path)
    project.add_issue(1)
    job_id = project.bin("job", "create", "1").stdout.strip()
    for stage in ("approve", "merged", "rejected"):
        res = project.bin("job", "advance", job_id, stage, check=False)
        assert res.returncode == 1, stage
    assert project.job(job_id)["stage"] == "intake"
    assert calls() == []


def test_failing_notifier_is_logged_and_ignored(project, tmp_path):
    # a repo-relative command is resolved against the repo
    script(project.root / "notify-fail", "#!/bin/sh\necho 'boom on stderr' >&2\nexit 3\n")
    project.config(notify={"command": "notify-fail", "stages": STAGES, "timeout_sec": 10})
    job_id, res, _ = park(project)
    assert res.returncode == 0 and res.stdout.strip() == f"{job_id}: needs-info (round 0)"
    assert len(res.stderr.strip().splitlines()) == 1 and "exit 3" in res.stderr
    assert project.job(job_id)["stage"] == "needs-info"
    text = log(project, job_id)
    assert "boom on stderr\nexit 3\n" in text and "needs-info" in text.splitlines()[0]


def test_missing_notifier_is_logged_and_ignored(project, tmp_path):
    project.config(notify={"command": str(tmp_path / "no-such-notifier"), "stages": STAGES, "timeout_sec": 1})
    job_id, res, _ = park(project)
    assert res.returncode == 0 and project.job(job_id)["stage"] == "needs-info"
    assert "failed to start" in log(project, job_id)


def test_slow_notifier_is_killed_after_the_timeout(project, tmp_path):
    slow = script(tmp_path / "slow.sh", "#!/bin/sh\necho started\nsleep 30\n")
    project.config(notify={"command": str(slow), "stages": STAGES, "timeout_sec": 1})
    job_id, res, seconds = park(project)
    assert res.returncode == 0 and project.job(job_id)["stage"] == "needs-info"
    assert seconds < 15
    assert "timed out after 1s" in log(project, job_id)


def test_task_text_stays_data(project, tmp_path):
    calls = recorder(project, tmp_path)
    title = "$(touch pwned) <!channel>"
    job_id, res, _ = park(project, title=title)
    assert res.returncode == 0
    [call] = calls()
    assert call["env"]["FACTORY_TASK_TITLE"] == title
    assert call["stdin"].startswith(f'gh:1 "{title}" (job {job_id}):')
    assert not (project.root / "pwned").exists()
    assert not (project.root / "factory" / "jobs" / job_id / "pwned").exists()
    assert not (tmp_path / "pwned").exists()


def test_title_newlines_become_spaces(project, tmp_path):
    calls = recorder(project, tmp_path)
    park(project, title="Line one\nLine two")
    [call] = calls()
    assert len(call["stdin"].splitlines()) == 2 and '"Line one Line two"' in call["stdin"]


# ---- notify-slack ---------------------------------------------------------------------


class Webhook(BaseHTTPRequestHandler):
    bodies = []

    def log_message(self, *a):
        pass

    def do_POST(self):
        Webhook.bodies.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
        self.send_response(200)
        self.send_header("Content-Length", "2")
        self.end_headers()
        self.wfile.write(b"ok")


def slack(env, text):
    env = {k: v for k, v in env.items() if "proxy" not in k.lower()}
    return subprocess.run([sys.executable, str(KIT / "template" / "factory" / "bin" / "notify-slack")],
                          input=text, capture_output=True, text=True, env=env, timeout=30)


def test_notify_slack_posts_the_escaped_message():
    Webhook.bodies = []
    server = ThreadingHTTPServer(("127.0.0.1", 0), Webhook)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        url = f"http://127.0.0.1:{server.server_address[1]}/services/T/B/secret"
        res = slack(dict(os.environ, SLACK_WEBHOOK_URL=url), "<!channel> & x")
        assert res.returncode == 0, res.stderr
        assert Webhook.bodies == [{"text": "&lt;!channel&gt; &amp; x"}]
    finally:
        server.shutdown()


def test_notify_slack_fails_without_printing_the_url():
    env = {k: v for k, v in os.environ.items() if k != "SLACK_WEBHOOK_URL"}
    res = slack(env, "hello")
    assert res.returncode != 0 and "SLACK_WEBHOOK_URL is not set" in res.stderr
    # an unreachable webhook fails too, and its URL stays out of the output
    url = "http://127.0.0.1:9/services/T/B/secret"
    res = slack(dict(env, SLACK_WEBHOOK_URL=url), "hello")
    assert res.returncode != 0 and "secret" not in res.stdout + res.stderr
    res = slack(dict(env, SLACK_WEBHOOK_URL="nonsense/secret"), "hello")
    assert res.returncode != 0 and "secret" not in res.stdout + res.stderr


def test_notify_slack_is_installed_executable_and_protected(project):
    path = project.root / "factory" / "bin" / "notify-slack"
    assert os.access(path, os.X_OK)
    protected = json.loads((project.root / "factory" / "config.json").read_text())["protected_paths"]
    assert "factory/bin/*" in protected and fnmatch("factory/bin/notify-slack", "factory/bin/*")
