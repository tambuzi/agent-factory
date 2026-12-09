"""Ordered sub-tasks: one spec built and gated in steps on one PR, then reviewed once."""

import json
import re
import sys

from conftest import KIT, sh


def job_dir(project, job_id):
    return project.root / "factory" / "jobs" / job_id


def stage_moves(project, job_id):
    lines = (job_dir(project, job_id) / "events.jsonl").read_text().splitlines()
    return [(e["from"], e["to"]) for e in map(json.loads, lines) if e["type"] == "stage"]


def head_sha(project, job_id, rev="HEAD"):
    wt = project.job(job_id)["worktree"]
    return sh(["git", "rev-parse", rev], wt, project.env).stdout.strip()


SPEC = """# Add two files

## Summary
- two files

## Requirements
1. Add them.

## Acceptance criteria
1. a.txt exists
2. b.txt exists

```gherkin
Feature: files
  Scenario: they exist
    Given the branch
    Then a.txt exists
```
{split}
## Out of scope
Everything else.
"""

VALID = """
## Sub-tasks
1. Add a.txt
   Scope: a.txt
   Criteria: 1
2. Add b.txt
   Scope: b.txt
   Criteria: 2
"""

MALFORMED = {
    "one-item": ("""
## Sub-tasks
1. Add both
   Scope: a.txt and b.txt
   Criteria: 1, 2
""", "at least two"),
    "gap": ("""
## Sub-tasks
1. Add a.txt
   Scope: a.txt
   Criteria: 1
3. Add b.txt
   Scope: b.txt
   Criteria: 2
""", "numbered 1, 2"),
    "no-scope": ("""
## Sub-tasks
1. Add a.txt
   Criteria: 1
2. Add b.txt
   Scope: b.txt
   Criteria: 2
""", "sub-task 1 has no `Scope:`"),
    "unknown-criterion": ("""
## Sub-tasks
1. Add a.txt
   Scope: a.txt
   Criteria: 1, 7
2. Add b.txt
   Scope: b.txt
   Criteria: 2
""", "criterion 7, which isn't in the acceptance criteria"),
    "uncovered": ("""
## Sub-tasks
1. Add a.txt
   Scope: a.txt
   Criteria: 1
2. Add a.txt again
   Scope: a.txt
   Criteria: 1
""", "acceptance criterion 2 isn't covered"),
}


def spec_problems(project, tmp_path, split):
    path = tmp_path / "spec.md"
    path.write_text(SPEC.replace("{split}", split))
    env = dict(project.env, PYTHONPATH=str(project.root / "factory" / "lib"))
    code = ("import json, sys; from pathlib import Path; from factory_core import jobs as J; "
            "print(json.dumps(J.spec_problems(Path(sys.argv[1]))))")
    return json.loads(sh([sys.executable, "-c", code, path], project.root, env).stdout)


# ---- Criterion 1: specs without the section run as today ---------------------


def test_a_spec_without_sub_tasks_records_none(project):
    project.add_issue(1)
    project.bin("run", "--issue", "1")
    job = project.job(project.jobs()[0])
    assert job["stage"] == "ready"
    assert job["subtasks"] == [] and job["subtask"] is None
    calls = (job_dir(project, job["id"]) / "agent-calls.log").read_text()
    assert "Sub-task" not in calls


# ---- Criterion 2: the spec check ---------------------------------------------


def test_spec_problems_reports_each_malformed_sub_task_section(project, tmp_path):
    assert spec_problems(project, tmp_path, "") == []
    assert spec_problems(project, tmp_path, VALID) == []
    for name, (split, expected) in MALFORMED.items():
        problems = spec_problems(project, tmp_path, split)
        assert any(expected in p for p in problems), (name, problems)


def test_a_malformed_sub_task_section_is_refused_at_spec_to_build(project):
    project.scene(subtasks=2)
    project.add_issue(1)
    job_id = project.bin("job", "create", "1").stdout.strip()
    project.bin("agent", job_id, "intake")
    project.bin("route", job_id)
    project.bin("job", "advance", job_id, "spec")
    project.bin("agent", job_id, "spec-writer")
    spec = job_dir(project, job_id) / "spec.md"
    spec.write_text(spec.read_text().replace("   Criteria: 2\n", "   Criteria: 9\n"))
    res = project.bin("job", "advance", job_id, "build", check=False)
    assert res.returncode != 0
    assert "criterion 9" in res.stderr and "criterion 2 isn't covered" in res.stderr
    assert project.job(job_id)["stage"] == "spec"


# ---- Criterion 3: two sub-tasks in order, one review --------------------------


def test_two_sub_tasks_are_built_and_gated_in_order_then_reviewed_once(project):
    project.scene(subtasks=2)
    project.add_issue(1)
    out = project.bin("run", "--issue", "1").stdout
    job_id = project.jobs()[0]
    job, d = project.job(job_id), job_dir(project, job_id)
    assert job["stage"] == "ready", out
    moves = [to for _, to in stage_moves(project, job_id) if to in ("build", "gate", "review")]
    assert moves == ["build", "gate", "build", "gate", "review"], moves
    for n in (1, 2):
        assert (d / f"round-{n}" / "checks.md").read_text().startswith("GATE: PASS")
    assert not list((d / "round-1").glob("review-*.md"))
    assert list((d / "round-2").glob("review-*.md"))
    st1, st2 = job["subtasks"]
    assert st1["status"] == st2["status"] == "done" and job["subtask"] is None
    assert len(st1["commits"]) == 1 and len(st2["commits"]) == 1
    assert st1["commits"][0] == head_sha(project, job_id, "HEAD~1")
    assert st2["commits"][0] == head_sha(project, job_id)
    wt = job["worktree"]
    files = sh(["git", "show", "--name-only", "--format=", st1["commits"][0]], wt, project.env).stdout.split()
    assert files == ["feature-1.txt"]
    calls = (d / "agent-calls.log").read_text().splitlines()
    builder = [c for c in calls if c.startswith("builder\t")]
    assert "Sub-task 1 of 2: Add feature 1." in builder[0] and "Build sub-task 1 of 2" in builder[0]
    assert "Sub-task 2 of 2: Add feature 2." in builder[1]
    assert "Sub-task 1 passed the gate in round 1. Build sub-task 2 of 2" in builder[1]
    reviewer = next(c for c in calls if c.startswith("reviewer-"))
    assert "Sub-tasks: 1 " in reviewer
    assert st1["commits"][0][:7] in reviewer and st2["commits"][0][:7] in reviewer
    approver = next(c for c in calls if c.startswith("approver\t"))
    assert "Sub-tasks: 1 Add feature 1 (" in approver
    # the review phase has a fresh max_rounds budget from the round the last sub-task passed
    assert job["round_limit"] == 2 + 3 - 1


# ---- Criterion 4: a gate failure retries the same sub-task --------------------


def test_a_gate_failure_retries_the_same_sub_task(project):
    project.scene(subtasks=2, gate_fail_rounds=[1])
    project.add_issue(1)
    project.bin("run", "--issue", "1")
    job_id = project.jobs()[0]
    job, d = project.job(job_id), job_dir(project, job_id)
    builder = [c for c in (d / "agent-calls.log").read_text().splitlines() if c.startswith("builder\t")]
    round2 = next(c for c in builder if "Build round 2." in c)
    assert "Sub-task 1 of 2" in round2 and "The gate failed: read round-1/checks.md" in round2
    st1, st2 = job["subtasks"]
    assert st1["rounds"] == 2 and st2["rounds"] == 1
    assert len(st1["commits"]) == 2  # the failing round's commit and its fix
    assert job["stage"] == "ready"


# ---- Criteria 5 and 6: the per-sub-task limit, then resume ---------------------


def test_a_sub_task_out_of_rounds_goes_to_a_human_and_resumes_there(project):
    project.config(max_rounds=2)
    project.scene(subtasks=2, gate_fail_rounds=[2, 3])
    project.add_issue(1)
    project.bin("run", "--issue", "1")
    job_id = project.jobs()[0]
    job, d = project.job(job_id), job_dir(project, job_id)
    assert job["stage"] == "needs-human"
    decision = (d / "decision.md").read_text()
    assert "sub-task 2 of 2" in decision and "round 3" in decision
    st1, st2 = job["subtasks"]
    assert st1["status"] == "done" and len(st1["commits"]) == 1
    assert st2["status"] == "in-progress" and st2["rounds"] == st2["round_limit"] == 2
    st1_commits = st1["commits"]

    project.bin("job", "feedback", job_id, input="Make the gate pass.")
    job = project.job(job_id)
    assert job["stage"] == "build" and job["subtask"] == 2 and job["round"] == 4
    st1, st2 = job["subtasks"]
    assert st1["status"] == "done" and st1["commits"] == st1_commits
    assert st2["round_limit"] == 4 and st2["rounds"] == 3

    log = d / "agent-calls.log"
    before = len(log.read_text().splitlines())
    project.scene(subtasks=2)
    project.bin("run", "--issue", "1")
    after = log.read_text().splitlines()[before:]
    builder = [c for c in after if c.startswith("builder\t")]
    assert builder and all("Sub-task 2 of 2" in c for c in builder)
    assert not any("Sub-task 1 of 2" in c for c in after)
    assert "The user gave feedback: read feedback-1.md" in builder[0]
    job = project.job(job_id)
    assert job["stage"] == "ready"
    assert [s["status"] for s in job["subtasks"]] == ["done", "done"]
    assert job["subtasks"][0]["commits"] == st1_commits


# ---- Criterion 7: moves that don't fit are refused -----------------------------


def test_moves_that_dont_fit_the_sub_task_state_are_refused(project):
    project.scene(subtasks=2)
    project.add_issue(1)
    job_id = project.bin("job", "create", "1").stdout.strip()
    project.bin("agent", job_id, "intake")
    project.bin("route", job_id)
    project.bin("job", "advance", job_id, "spec")
    project.bin("agent", job_id, "spec-writer")
    project.bin("job", "advance", job_id, "build")
    assert project.job(job_id)["subtask"] == 1
    project.bin("agent", job_id, "builder", "--note", "Build sub-task 1.")
    project.bin("job", "advance", job_id, "gate")
    project.bin("gate", job_id)

    res = project.bin("job", "advance", job_id, "review", check=False)
    assert res.returncode != 0 and "go to build for sub-task 2" in res.stderr
    res = project.bin("job", "advance", job_id, "needs-human", check=False)
    assert res.returncode != 0
    project.bin("job", "advance", job_id, "build")
    job = project.job(job_id)
    assert job["subtask"] == 2 and job["round"] == 2 and job["subtasks"][0]["status"] == "done"

    # build.md still says READY from sub-task 1, but sub-task 2 has no commit of its own
    res = project.bin("job", "advance", job_id, "gate", check=False)
    assert res.returncode != 0 and "sub-task 2" in res.stderr
    assert project.job(job_id)["stage"] == "build"

    project.bin("agent", job_id, "builder", "--note", "Build sub-task 2.")
    project.bin("job", "advance", job_id, "gate")
    project.bin("gate", job_id)
    res = project.bin("job", "advance", job_id, "build", check=False)
    assert res.returncode != 0 and "go to review" in res.stderr
    project.bin("job", "advance", job_id, "review")
    job = project.job(job_id)
    assert job["subtask"] is None and [s["status"] for s in job["subtasks"]] == ["done", "done"]


def test_an_older_job_without_sub_task_keys_takes_todays_paths(project):
    project.scene(gate_fail_rounds=[1])
    project.add_issue(1)
    job_id = project.bin("job", "create", "1").stdout.strip()
    project.bin("agent", job_id, "intake")
    project.bin("route", job_id)
    project.bin("job", "advance", job_id, "spec")
    project.bin("agent", job_id, "spec-writer")
    project.bin("job", "advance", job_id, "build")
    path = job_dir(project, job_id) / "job.json"
    job = json.loads(path.read_text())
    del job["subtasks"], job["subtask"]
    path.write_text(json.dumps(job))
    project.bin("run", "--issue", "1")
    job = project.job(job_id)
    assert job["stage"] == "ready" and job["round"] == 2 and "subtasks" not in job


# ---- Criterion 8: docs and roles ------------------------------------------------


def test_docs_and_roles_describe_sub_tasks():
    files = ["README.md", "DESIGN.md", "INSTALL.md", "docs/PLAN.md", "template/.claude/skills/factory/SKILL.md",
             "template/.kiro/steering/factory.md", "template/factory/roles/spec-writer.md",
             "template/factory/roles/builder.md", "template/factory/roles/approver.md"]
    missing = [f for f in files if "Sub-tasks" not in (KIT / f).read_text()]
    assert not missing, missing
    jobs = (KIT / "template" / "factory" / "lib" / "factory_core" / "jobs.py").read_text()
    block = re.search(r"^TRANSITIONS = \{\n(.*?)^\}", jobs, re.M | re.S).group(1)
    assert '"gate": {"review", "build", "needs-human"}' in block
    for f in sorted((KIT / "template" / "factory" / "roles").glob("reviewer-*.md")):
        assert "sub-task" in f.read_text().lower(), f.name
