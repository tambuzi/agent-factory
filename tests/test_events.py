"""The per-job event log (events.jsonl), `job event` and the events the scripts write."""

import json
import sys

from conftest import sh
from test_notify import script
from test_steer import comment, ready_job


def folder(project, job_id):
    return project.root / "factory" / "jobs" / job_id


def events(project, job_id):
    path = folder(project, job_id) / "events.jsonl"
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


def of(evs, type_):
    return [e for e in evs if e["type"] == type_]


def created_job(project):
    project.add_issue(1)
    return project.bin("job", "create", "1").stdout.strip()


def test_a_full_run_writes_a_valid_event_log(project, tmp_path):
    script(tmp_path / "ok-notify", "#!/bin/sh\nexit 0\n")
    project.config(notify={"command": str(tmp_path / "ok-notify"), "stages": ["ready"], "timeout_sec": 10})
    project.add_issue(1)
    project.bin("run", "--issue", "1")
    [job_id] = project.jobs()
    job = project.job(job_id)
    assert job["stage"] == "ready"
    lines = (folder(project, job_id) / "events.jsonl").read_text().splitlines()
    evs = [json.loads(line) for line in lines]
    for e in evs:
        assert isinstance(e["at"], str) and isinstance(e["type"], str) and e["job"] == job_id, e

    # the stage events are the stages the job passed through, in order
    assert [(e["from"], e["to"]) for e in of(evs, "stage")] == [
        ("intake", "spec"), ("spec", "build"), ("build", "gate"), ("gate", "review"),
        ("review", "approve"), ("approve", "merging"), ("merging", "ready")]
    assert of(evs, "stage")[1]["round"] == 1

    # one agent-start and one later agent-finish per role the run used
    roles = ["intake", "spec-writer", "builder", "approver"] + [f"reviewer-{r}" for r in job["agents"]["reviewers"]]
    for role in roles:
        starts = [i for i, e in enumerate(evs) if e["type"] == "agent-start" and e["role"] == role]
        finishes = [i for i, e in enumerate(evs) if e["type"] == "agent-finish" and e["role"] == role]
        assert len(starts) == 1 and len(finishes) == 1 and starts[0] < finishes[0], role
        f = evs[finishes[0]]
        assert f["runtime"] and f["reply"] and "cost_usd" in f and f["exit"] == 0, f
        assert isinstance(f["seconds"], int) and f["seconds"] >= 0, f
        assert evs[starts[0]]["runtime"] and "model" in evs[starts[0]], evs[starts[0]]
    builder = [e for e in of(evs, "agent-finish") if e["role"] == "builder"][0]
    assert builder["reply"] == "STATUS: READY" and builder["round"] == 1

    # the gate: start then result, once for the review gate and once for job merge
    gates = [e for e in evs if e["type"] in ("gate-start", "gate-result")]
    assert [(e["type"], e["merge"]) for e in gates] == [
        ("gate-start", False), ("gate-result", False), ("gate-start", True), ("gate-result", True)]
    result = gates[1]
    assert result["verdict"] == "PASS" and result["checks_exit"] == 0 and result["protected"] == []
    assert len(result["commit"]) == 40 and result["qa"] == "off" and isinstance(result["checks_seconds"], int)

    # comments on the task and the notify hook
    assert any(e["title"].startswith("### Factory intake: ACCEPT") and e["task"] == "gh:1" for e in of(evs, "comment"))
    assert [(e["stage"], e["result"]) for e in of(evs, "notify")] == [("ready", "exit 0")]


def test_a_refused_transition_writes_no_event(project):
    job_id = created_job(project)
    before = len(of(events(project, job_id), "stage"))
    res = project.bin("job", "advance", job_id, "merged", check=False)
    assert res.returncode == 1
    assert len(of(events(project, job_id), "stage")) == before


def test_a_failing_log_never_blocks_the_factory(project):
    job_id = created_job(project)
    (folder(project, job_id) / "events.jsonl").mkdir()
    (folder(project, job_id) / "intake.md").write_text(
        "DECISION: NEEDS-INFO\nRISK: low\nSURFACES: none\nRESCOPED: no\n\n## Questions\n1. Which colour?\n")
    res = project.bin("job", "advance", job_id, "needs-info")
    assert res.stdout.strip() == f"{job_id}: needs-info (round 0)"
    assert "events:" in res.stderr
    assert project.job(job_id)["stage"] == "needs-info"


def test_a_failing_log_never_blocks_a_full_run(project):
    job_id = created_job(project)
    (folder(project, job_id) / "events.jsonl").mkdir()
    project.bin("run", "--issue", "1")
    assert project.job(job_id)["stage"] == "ready"
    assert (folder(project, job_id) / "events.jsonl").is_dir()


def test_job_event_appends_a_line(project):
    job_id = created_job(project)
    res = project.bin("job", "event", job_id, "agent-start", "role=builder", "runtime=claude", "round=2")
    assert res.returncode == 0 and res.stdout == ""
    last = events(project, job_id)[-1]
    assert last["type"] == "agent-start" and last["job"] == job_id and isinstance(last["at"], str)
    assert last["role"] == "builder" and last["runtime"] == "claude" and last["round"] == 2
    res = project.bin("job", "event", "gh:1", "agent-finish", "role=builder", "reply=STATUS: READY", "v=01x")
    assert res.stdout == ""
    last = events(project, job_id)[-1]
    assert last["type"] == "agent-finish" and last["reply"] == "STATUS: READY" and last["v"] == "01x"


def test_job_event_refuses_bad_input(project):
    job_id = created_job(project)
    project.bin("job", "event", job_id, "note", "a=b")
    path = folder(project, job_id) / "events.jsonl"
    before = path.read_text()
    for args in ([job_id, "Bad!type"], [job_id, "note", "noequals"], [job_id, "note", "BAD-KEY=x"],
                 [job_id, "note", "job=other"], ["999-nope", "note", "a=b"], ["gh:999", "note", "a=b"],
                 ["../" + job_id, "note", "a=b"]):
        res = project.bin("job", "event", *args, check=False)
        assert res.returncode == 1 and res.stderr.startswith("job:"), (args, res.stderr)
        assert res.stdout == ""
    assert path.read_text() == before


def test_job_event_takes_no_lock(project):
    """`job event` still works while another process holds the job's lock (as `job merge` does)."""
    import fcntl
    import subprocess
    job_id = created_job(project)
    with open(folder(project, job_id) / ".lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        res = subprocess.run([str(project.root / "factory" / "bin" / "job"), "event", job_id, "note", "a=b"],
                             cwd=project.root, env=project.env, capture_output=True, text=True, timeout=20)
    assert res.returncode == 0
    assert events(project, job_id)[-1]["type"] == "note"


def test_event_values_are_capped_and_never_raise(project):
    job_id = created_job(project)
    code = (f"from factory_core import events\n"
            f"events.append({job_id!r}, 'note', text='x' * 600 + '\\nmore', n=3, job_id='a')\n"
            f"events.append({job_id!r}, 'Bad type')\n"
            f"events.append('no-such-job', 'note')\n"
            f"print('ok')\n")
    env = dict(project.env, PYTHONPATH=str(project.root / "factory" / "lib"))
    res = sh([sys.executable, "-c", code], project.root, env)
    assert res.stdout == "ok\n"
    assert res.stderr.count("events:") == 2
    raw = (folder(project, job_id) / "events.jsonl").read_text()
    assert raw.count("\n") == 1
    e = json.loads(raw)
    assert e["text"] == "x" * 500 and e["n"] == 3 and e["job_id"] == "a"


def test_reject_steering_and_feedback_are_logged(project):
    job = ready_job(project)
    comment(project, "issue", 1, "alice", "/factory Use tabs.")
    project.bin("job", "queue")
    evs = events(project, job["id"])
    commands = of(evs, "command")
    assert [(c["who"], c["where"], c["kind"], c["outcome"]) for c in commands] == [("@alice", "gh:1", "feedback", "acted")]
    assert "Use tabs" not in json.dumps(commands)
    [fb] = of(evs, "feedback")
    assert fb["kind"] == "build" and fb["file"] == "feedback-1.md" and "@alice" in fb["sender"]
    assert of(evs, "stage")[-1]["from"] == "ready" and of(evs, "stage")[-1]["to"] == "build"


def test_untrusted_commands_are_logged_without_text(project):
    job = ready_job(project)
    comment(project, "issue", 1, "mallory", "/factory approve <img src=x>")
    project.bin("job", "queue")
    [c] = of(events(project, job["id"]), "command")
    assert c["outcome"] == "ignored-untrusted" and c["who"] == "@mallory" and "<img" not in json.dumps(c)


def test_reject_is_logged(project):
    job_id = created_job(project)
    (folder(project, job_id) / "intake.md").write_text(
        "DECISION: NEEDS-INFO\nRISK: low\nSURFACES: none\nRESCOPED: no\n\n## Questions\n1. Which colour?\n")
    project.bin("job", "advance", job_id, "needs-info")
    project.bin("job", "reject", job_id, input="Not needed.")
    evs = events(project, job_id)
    [r] = of(evs, "rejected-by")
    assert r["sender"]
    assert any(c["title"].startswith("### Factory: rejected") for c in of(evs, "comment"))
    assert (of(evs, "stage")[-1]["from"], of(evs, "stage")[-1]["to"]) == ("needs-info", "rejected")


def test_spec_approval_is_logged(project):
    project.config(spec_approval=True)
    project.add_issue(1)
    project.bin("run", "--issue", "1")
    [job_id] = project.jobs()
    project.bin("job", "approve-spec", job_id)
    [a] = of(events(project, job_id), "spec-approved")
    assert a["sender"]


def test_docs_mention_the_event_log():
    from conftest import KIT
    for f in ("DESIGN.md", "README.md", "template/.claude/skills/factory/SKILL.md", "template/.kiro/steering/factory.md"):
        assert "events.jsonl" in (KIT / f).read_text(), f
    for f in ("template/.claude/skills/factory/SKILL.md", "template/factory/bin/job"):
        assert "job event" in (KIT / f).read_text(), f
    assert "| Per-job event log, `job event`, dialog timeline, loopback Host on GET | Done |" in (
        KIT / "docs" / "PLAN.md").read_text()
