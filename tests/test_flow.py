"""The job dialog's flow view and the cards' step bars: deriveFlow() and stepBar() from
factory/dashboard.html, run under node."""

import json
import re
import shutil
import subprocess

import pytest

from conftest import KIT

BEGIN, END = "// ---- flow:begin", "// ---- flow:end"
MD_BEGIN, MD_END = "// ---- markdown:begin", "// ---- markdown:end"
RUN = """
const input = JSON.parse(require("fs").readFileSync(0, "utf8"));
const flow = deriveFlow(input.job, input.events, input.opts);
process.stdout.write(JSON.stringify(input.bar ? {flow, bar: stepBar(flow)} : flow));
"""
SEGMENT = re.compile(r'<li class="st-([a-z]+)( current)?" data-step="([^"]*)" title="([^"]*)" aria-label="([^"]*)"></li>')


def flow_source(html):
    assert html.count(BEGIN) == 1 and html.count(END) == 1
    return html[html.index(BEGIN):html.index(END)]


def derive(job, events, spec_approval=False, html=None, bar=False):
    if shutil.which("node") is None:
        pytest.skip("node isn't installed")
    html = html if html is not None else (KIT / "template" / "factory" / "dashboard.html").read_text()
    data = json.dumps({"job": job, "events": events, "opts": {"specApproval": spec_approval, "now": 0}, "bar": bar})
    res = subprocess.run(["node", "-e", flow_source(html) + RUN], input=data, capture_output=True, text=True,
                         timeout=30)
    assert res.returncode == 0, res.stderr
    return json.loads(res.stdout)


def check_bar(job, events, html=None):
    """stepBar(deriveFlow(...)): one segment per step, same ids, order and states, one current segment."""
    out = derive(job, events, html=html, bar=True)
    flow, bar = out["flow"], out["bar"]
    assert bar.startswith('<ol class="stepbar">') and bar.endswith("</ol>")
    segments = SEGMENT.findall(bar)
    assert len(segments) == bar.count("<li") == len(flow["steps"])
    assert [seg[2] for seg in segments] == [s["id"] for s in flow["steps"]]
    assert [seg[0] for seg in segments] == [s["state"] for s in flow["steps"]]
    assert [seg[3] for seg in segments] == [seg[4] for seg in segments]
    assert all(seg[3].startswith(s["label"] + ": ") for seg, s in zip(segments, flow["steps"]))
    current = [i for i, seg in enumerate(segments) if seg[1]]
    assert len(current) == 1, bar
    states_ = [s["state"] for s in flow["steps"]]
    if "running" in states_:
        assert states_[current[0]] == "running"
    elif "waiting" in states_ or "failed" in states_:
        assert current[0] == min(i for i, st in enumerate(states_) if st in ("waiting", "failed"))
    else:
        assert current[0] == max(i for i, st in enumerate(states_) if st == "done")
    return flow, segments


def states(flow):
    return {s["id"]: s["state"] for s in flow["steps"]}


class Log:
    """A recorded events.jsonl, built in order."""

    def __init__(self):
        self.events = []
        self.t = 0

    def add(self, type_, **fields):
        self.t += 1
        self.events.append(dict({"at": f"2026-12-01T10:{self.t // 60:02d}:{self.t % 60:02d}Z", "type": type_,
                                 "job": "001-x"}, **fields))
        return self

    def stage(self, frm, to, rnd):
        return self.add("stage", **{"from": frm, "to": to, "round": rnd})

    def agent(self, role, rnd, reply="ok", finish=True):
        self.add("agent-start", role=role, runtime="claude", model="opus", round=rnd)
        if finish:
            self.add("agent-finish", role=role, runtime="claude", model="opus", round=rnd, reply=reply, exit=0,
                     seconds=12, cost_usd=0.1)
        return self

    def gate(self, rnd, verdict=None, merge=False):
        self.add("gate-start", round=rnd, merge=merge)
        if verdict:
            self.add("gate-result", round=rnd, merge=merge, verdict=verdict, checks_exit=0 if verdict == "PASS" else 1,
                     checks_seconds=3, qa="off", protected=[])
        return self

    def round(self, rnd, frm, gate_verdict):
        """One build round from `frm`: build, then the gate."""
        self.stage(frm, "build", rnd).agent("builder", rnd, "STATUS: READY")
        self.stage("build", "gate", rnd).gate(rnd, gate_verdict)
        return self


REVIEWERS = {"code": "sonnet", "security": "opus"}


def job(stage, rnd, **kw):
    return dict({"id": "001-x", "stage": stage, "round": rnd, "round_limit": 3,
                 "agents": {"reviewers": dict(REVIEWERS)}, "reviews": {}}, **kw)


def started():
    return Log().agent("intake", 0, "DECISION: ACCEPT").stage("intake", "spec", 0).agent("spec-writer", 0)


def markdown_source(html):
    assert html.count(MD_BEGIN) == 1 and html.count(MD_END) == 1
    return html[html.index(MD_BEGIN):html.index(MD_END)]


def test_the_installed_page_has_the_same_flow_code(project):
    installed = (project.root / "factory" / "dashboard.html").read_text()
    kit = (KIT / "template" / "factory" / "dashboard.html").read_text()
    assert flow_source(installed) == flow_source(kit)
    assert "document" not in flow_source(kit) and "fetch(" not in flow_source(kit)
    assert markdown_source(installed) == markdown_source(kit)
    assert "document" not in markdown_source(kit) and "fetch(" not in markdown_source(kit)
    assert "function stepBar(flow)" in flow_source(kit)
    assert "function renderMarkdown(text)" in markdown_source(kit)
    # one copy of each: nothing outside the blocks defines them again
    assert kit.count("function stepBar(") == kit.count("function deriveFlow(") == 1
    assert kit.count("function renderMarkdown(") == 1


def test_a_clean_pass_to_ready(project):
    project.add_issue(1)
    project.bin("run", "--issue", "1")
    [job_id] = project.jobs()
    folder = project.root / "factory" / "jobs" / job_id
    data = json.loads((folder / "job.json").read_text())
    events = [json.loads(line) for line in (folder / "events.jsonl").read_text().splitlines()]
    assert data["stage"] == "ready" and data["agents"]["reviewers"]
    flow = derive(data, events, html=(project.root / "factory" / "dashboard.html").read_text())
    reviews = [f"review:{r}" for r in data["agents"]["reviewers"]]
    assert [s["id"] for s in flow["steps"]] == ["intake", "spec", "build", "gate"] + reviews + ["approve", "merge"]
    st = states(flow)
    assert all(st[s] == "done" for s in ["intake", "spec", "build", "gate", "approve"] + reviews), st
    assert st["merge"] == "waiting"
    assert flow["exits"] == []
    assert flow["rounds"] == [{"n": 1, "outcome": "current"}]
    assert flow["running"] is None
    assert flow["last"]["role"] and flow["last"]["exit"] == 0
    assert flow["round"] == 1 and flow["roundLimit"] == data["round_limit"]
    assert all(s["round"] == 1 for s in flow["steps"] if s["id"] not in ("intake", "spec"))
    assert "round" not in flow["steps"][0]
    _, segments = check_bar(data, events, html=(project.root / "factory" / "dashboard.html").read_text())
    assert [seg[2] for seg in segments if seg[1]] == ["merge"]


def test_a_gate_failure_loops_back_to_build():
    log = started().round(1, "spec", "FAIL").stage("gate", "build", 2)
    log.agent("builder", 2, "STATUS: READY").stage("build", "gate", 2).gate(2)
    flow = derive(job("gate", 2), log.events)
    assert flow["round"] == 2
    assert flow["rounds"] == [{"n": 1, "outcome": "gate failed"}, {"n": 2, "outcome": "current"}]
    st = states(flow)
    assert st["intake"] == st["spec"] == st["build"] == "done"
    assert st["gate"] == "running"
    assert st["review:code"] == st["review:security"] == st["approve"] == st["merge"] == "todo"
    assert flow["running"]["kind"] == "gate" and flow["running"]["round"] == 2
    assert flow["running"]["merge"] is False and flow["running"]["since"] == log.events[-1]["at"]
    assert flow["exits"] == []


def test_an_escalation_after_the_last_gate():
    log = started().round(1, "spec", "FAIL").round(2, "gate", "FAIL").round(3, "gate", "FAIL")
    log.stage("gate", "needs-human", 3)
    flow = derive(job("needs-human", 3), log.events)
    st = states(flow)
    assert st["build"] == "done" and st["gate"] == "failed"
    assert st["review:code"] == st["review:security"] == st["approve"] == st["merge"] == "todo"
    assert flow["exits"] == [{"id": "needs-human", "label": "Needs human", "state": "waiting"}]
    assert [r["outcome"] for r in flow["rounds"]] == ["gate failed", "gate failed", "current"]
    assert flow["running"] is None


def test_feedback_after_needs_human_and_a_rejection():
    log = started().round(1, "spec", "FAIL").stage("gate", "needs-human", 1).round(2, "needs-human", None)
    flow = derive(job("gate", 2), log.events)
    assert flow["exits"] == [{"id": "needs-human", "label": "Needs human", "state": "done"}]
    assert flow["rounds"][0]["outcome"] == "feedback"
    log = Log().agent("intake", 0).stage("intake", "needs-info", 0).stage("needs-info", "rejected", 0)
    flow = derive(job("rejected", 0, agents=None), log.events)
    assert [(x["id"], x["state"]) for x in flow["exits"]] == [("needs-info", "done"), ("rejected", "failed")]
    assert states(flow) == {"intake": "done", "spec": "todo", "build": "todo", "gate": "todo", "approve": "todo",
                            "merge": "todo"}
    assert flow["rounds"] == []


def test_reviewers_running_failed_and_changes_requested():
    log = started().round(1, "spec", "PASS").stage("gate", "review", 1)
    log.agent("reviewer-code", 1, "VERDICT: CHANGES").agent("reviewer-security", 1, finish=False)
    flow = derive(job("review", 1, reviews={"code": "CHANGES", "security": "pending"}), log.events)
    st = states(flow)
    assert st["gate"] == "done" and st["review:code"] == "failed" and st["review:security"] == "running"
    assert flow["running"]["kind"] == "agent" and flow["running"]["role"] == "reviewer-security"
    log.add("agent-finish", role="reviewer-security", round=1, reply="VERDICT: PASS", exit=0, seconds=5)
    log.stage("review", "build", 2)
    flow = derive(job("build", 2), log.events)
    assert flow["rounds"][0] == {"n": 1, "outcome": "changes requested"}
    assert states(flow)["build"] == "running" and states(flow)["review:code"] == "todo"


def test_a_running_agent_then_its_reply():
    log = started().stage("spec", "build", 1).agent("builder", 1, finish=False)
    flow = derive(job("build", 1), log.events)
    start = log.events[-1]
    assert flow["running"] == {"kind": "agent", "role": "builder", "runtime": "claude", "model": "opus", "round": 1,
                               "since": start["at"]}
    assert states(flow)["build"] == "running"
    log.add("agent-finish", role="builder", runtime="claude", model="opus", round=1, reply="STATUS: READY", exit=0,
            seconds=42)
    flow = derive(job("build", 1), log.events)
    assert flow["running"] is None
    assert flow["last"] == {"role": "builder", "reply": "STATUS: READY", "exit": 0, "seconds": 42}


def test_the_running_agent_marks_its_step():
    log = Log().add("agent-start", role="builder", runtime="claude", model="opus", round=1)
    flow = derive(job("intake", 0, agents=None), log.events)
    assert states(flow)["build"] == "running" and flow["running"]["role"] == "builder"
    log = started().round(1, "spec", "PASS").stage("gate", "review", 1).stage("review", "approve", 1)
    log.stage("approve", "merging", 1).gate(1, merge=True)
    flow = derive(job("merging", 1), log.events)
    assert states(flow)["merge"] == "running" and states(flow)["gate"] == "done"
    assert flow["running"] == {"kind": "gate", "round": 1, "since": log.events[-1]["at"], "merge": True}


def test_nothing_ran_yet():
    flow = derive(job("intake", 0, agents=None), [])
    assert flow["running"] is None and flow["last"] is None
    assert states(flow)["intake"] == "running" and states(flow)["spec"] == "todo"


def test_a_job_without_an_event_log_takes_its_steps_from_job_json():
    """Jobs from before events.jsonl existed: steps before the stage are done, the stage has its state."""
    merged = job("merged", 1, gate="PASS", reviews={"code": "PASS", "security": "pending"})
    assert set(states(derive(merged, [])).values()) == {"done"}
    flow, segments = check_bar(merged, [])
    assert [seg[2] for seg in segments if seg[1]] == ["merge"]

    review = job("review", 1, gate="PASS", reviews={"code": "CHANGES", "security": "PASS"})
    assert states(derive(review, [])) == {"intake": "done", "spec": "done", "build": "done", "gate": "done",
                                          "review:code": "failed", "review:security": "done", "approve": "todo",
                                          "merge": "todo"}
    building = states(derive(job("build", 2, gate="FAIL"), []))
    assert building["spec"] == "done" and building["build"] == "running" and building["gate"] == "todo"
    ready = states(derive(job("ready", 1, reviews={"code": "PASS", "security": "PASS"}), []))
    assert ready["merge"] == "waiting" and all(st == "done" for k, st in ready.items() if k != "merge")
    waiting = states(derive(job("spec-review", 0), [], spec_approval=True))
    assert waiting["spec"] == "done" and waiting["spec-review"] == "waiting" and waiting["build"] == "todo"
    escalated = derive(job("needs-human", 3, gate="FAIL"), [])
    assert states(escalated)["build"] == "done" and states(escalated)["gate"] == "failed"
    assert states(escalated)["approve"] == "todo"
    for data in (merged, review, job("build", 2), job("ready", 1), job("needs-human", 3, gate="FAIL")):
        check_bar(data, [])


def test_the_spec_review_step_follows_the_config_and_the_log():
    log = started().stage("spec", "spec-review", 0).add("spec-approved", sender="alice")
    log.stage("spec-review", "build", 1).agent("builder", 1, finish=False)
    flow = derive(job("build", 1), log.events, spec_approval=True)
    assert [s["id"] for s in flow["steps"]][:4] == ["intake", "spec", "spec-review", "build"]
    assert states(flow)["spec-review"] == "done"
    # the events alone show the step, even when the config doesn't ask for it
    assert states(derive(job("build", 1), log.events))["spec-review"] == "done"

    waiting = started().stage("spec", "spec-review", 0)
    assert states(derive(job("spec-review", 0), waiting.events, spec_approval=True))["spec-review"] == "waiting"

    plain = started().stage("spec", "build", 1)
    assert "spec-review" not in states(derive(job("build", 1), plain.events))
    assert states(derive(job("build", 1), plain.events, spec_approval=True))["spec-review"] == "skipped"


def test_the_step_bar_matches_the_flow_for_recorded_logs():
    gate_loop = started().round(1, "spec", "FAIL").stage("gate", "build", 2)
    gate_loop.agent("builder", 2, "STATUS: READY").stage("build", "gate", 2).gate(2)
    escalation = started().round(1, "spec", "FAIL").round(2, "gate", "FAIL").round(3, "gate", "FAIL")
    escalation.stage("gate", "needs-human", 3)
    reviewers = started().round(1, "spec", "PASS").stage("gate", "review", 1)
    reviewers.agent("reviewer-code", 1, "VERDICT: CHANGES").agent("reviewer-security", 1, finish=False)
    running = started().stage("spec", "build", 1).agent("builder", 1, finish=False)
    rejected = Log().agent("intake", 0).stage("intake", "needs-info", 0).stage("needs-info", "rejected", 0)
    cases = [
        (job("gate", 2), gate_loop.events, "gate"),
        (job("needs-human", 3), escalation.events, "gate"),
        (job("review", 1, reviews={"code": "CHANGES", "security": "pending"}), reviewers.events, "review:security"),
        (job("build", 1), running.events, "build"),
        (job("intake", 0, agents=None), [], "intake"),
        (job("rejected", 0, agents=None), rejected.events, "intake"),
    ]
    for data, events, current in cases:
        _, segments = check_bar(data, events)
        assert [seg[2] for seg in segments if seg[1]] == [current], (data["stage"], segments)


def test_the_step_bar_escapes_its_text():
    flow = {"steps": [{"id": 'x"><script>', "label": "<b>", "state": "done"}]}
    if shutil.which("node") is None:
        pytest.skip("node isn't installed")
    html = (KIT / "template" / "factory" / "dashboard.html").read_text()
    res = subprocess.run(["node", "-e", flow_source(html) + "process.stdout.write(stepBar(" + json.dumps(flow) + "))"],
                         capture_output=True, text=True, timeout=30)
    assert res.returncode == 0, res.stderr
    assert "<script" not in res.stdout and "<b>" not in res.stdout and "&lt;b&gt;: done" in res.stdout


def test_docs_mention_the_stream():
    design = (KIT / "DESIGN.md").read_text()
    assert "/api/jobs/<job>/events" in design and "text/event-stream" in design
    assert "| Dashboard flow view and live updates | Done |" in (KIT / "docs" / "PLAN.md").read_text()
    for f in ("README.md", "template/.claude/skills/factory/SKILL.md", "template/.kiro/steering/factory.md",
              "template/factory/bin/dashboard"):
        assert "/api/jobs/<job>/events" in (KIT / f).read_text() or "live flow view" in (KIT / f).read_text(), f


# ---- Sub-tasks: the card's badge and the dialog's list --------------------------


def subtask_views(job):
    if shutil.which("node") is None:
        pytest.skip("node isn't installed")
    html = (KIT / "template" / "factory" / "dashboard.html").read_text()
    code = (flow_source(html) + "const job = " + json.dumps(job) + ";\n"
            "process.stdout.write(JSON.stringify({badge: subtaskBadge(job), list: subtaskList(job)}));")
    res = subprocess.run(["node", "-e", code], capture_output=True, text=True, timeout=30)
    assert res.returncode == 0, res.stderr
    return json.loads(res.stdout)


def three_subtasks(title2="Add feature 2"):
    a, b = "a" * 40, "b" * 40
    return {"subtask": 2, "subtasks": [
        {"n": 1, "title": "Add feature 1", "status": "done", "commits": [a, b], "rounds": 1, "round_limit": 3},
        {"n": 2, "title": title2, "status": "in-progress", "commits": [], "rounds": 2, "round_limit": 3},
        {"n": 3, "title": "Add feature 3", "status": "todo", "commits": [], "rounds": 0, "round_limit": 3}]}


def test_jobs_without_sub_tasks_show_no_badge_and_no_list():
    assert subtask_views({"subtask": None, "subtasks": []}) == {"badge": "", "list": ""}
    assert subtask_views({}) == {"badge": "", "list": ""}


def test_the_badge_and_the_list_show_the_sub_tasks():
    out = subtask_views(three_subtasks())
    assert "sub-task 2/3" in out["badge"] and "Add feature 2" in out["badge"]
    items = out["list"].split("<li")[1:]
    assert len(items) == 3
    assert "1. Add feature 1" in items[0] and "done" in items[0] and "round 1/3" in items[0]
    assert "a" * 7 + "</code>" in items[0] and "b" * 7 + "</code>" in items[0] and "a" * 8 not in items[0]
    assert "2. Add feature 2" in items[1] and "in progress" in items[1] and "rounds 2/3" in items[1]
    assert "3. Add feature 3" in items[2] and "to do" in items[2] and "rounds 0/3" in items[2]


def test_sub_task_titles_are_escaped():
    out = subtask_views(three_subtasks("<img src=x onerror=alert(1)>"))
    for html in out.values():
        assert "&lt;img" in html and "<img" not in html, html
