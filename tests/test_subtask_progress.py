"""Sub-task progress: a marked section in the PR body and a comment on the task on each pass."""

import json

from conftest import KIT
from test_subtasks import job_dir

MARKER = "<!-- factory -->"
BEGIN, END ="<!-- factory:subtasks:begin -->", "<!-- factory:subtasks:end -->"
HOSTILE = "Add <script>x</script> [y](javascript:z) <!-- factory:subtasks:end --> | a"


def start(project, title=None):
    """A `subtasks: 2` job moved step by step into build; `title` replaces sub-task 1's title."""
    project.scene(subtasks=2)
    project.add_issue(1)
    job_id = project.bin("job", "create", "1").stdout.strip()
    project.bin("agent", job_id, "intake")
    project.bin("route", job_id)
    project.bin("job", "advance", job_id, "spec")
    project.bin("agent", job_id, "spec-writer")
    if title:
        spec = job_dir(project, job_id) / "spec.md"
        spec.write_text(spec.read_text().replace("1. Add feature 1\n", f"1. {title}\n"))
    project.bin("job", "advance", job_id, "build")
    return job_id


def pr(project):
    (only,) = project.gh_state()["prs"].values()
    return only


def set_pr_body(project, body):
    s = project.gh_state()
    (n,) = s["prs"]
    s["prs"][n]["body"] = body
    project.state.write_text(json.dumps(s))


def sub_task_comments(project):
    """The task's comments that mention a sub-task, without the factory's `<!-- factory -->` line."""
    bodies = [c["body"] for c in project.gh_state()["issues"]["1"]["comments"] if "sub-task" in c["body"]]
    return [b[len(MARKER) + 1:] if b.startswith(MARKER + "\n") else b for b in bodies]


# ---- Criteria 1 and 2: the PR body section, the builder's text kept ------------


def test_the_pr_body_shows_progress_and_keeps_the_builders_text(project):
    job_id = start(project)
    project.bin("agent", job_id, "builder", "--note", "Build sub-task 1.")
    project.bin("job", "advance", job_id, "gate")
    body = pr(project)["body"]
    assert body.startswith("Closes #1\n\n" + BEGIN), body
    assert body.count(BEGIN) == 1 and body.count(END) == 1
    assert "- [ ] 1. Add feature 1: in progress" in body
    assert "- [ ] 2. Add feature 2: to do" in body
    set_pr_body(project, body + "\n\nBuilder notes stay.")

    project.bin("gate", job_id)
    project.bin("job", "advance", job_id, "build")
    st1 = project.job(job_id)["subtasks"][0]
    body = pr(project)["body"]
    assert f"- [x] 1. Add feature 1: done ({st1['commits'][0][:7]})" in body, body
    assert "- [ ] 2. Add feature 2: in progress" in body

    out = project.bin("run", "--issue", "1").stdout
    job = project.job(job_id)
    assert job["stage"] == "ready", out
    body = pr(project)["body"]
    for s in job["subtasks"]:
        assert f"- [x] {s['n']}. Add feature {s['n']}: done ({s['commits'][0][:7]})" in body, body
    assert body.count(BEGIN) == 1 and body.count(END) == 1
    assert body.startswith("Closes #1\n")
    assert body.count("Builder notes stay.") == 1
    assert body.endswith(END + "\n\nBuilder notes stay.")


# ---- Criterion 3: a comment on the task on each pass ----------------------------


def test_the_task_gets_a_comment_on_each_pass(project):
    project.scene(subtasks=2)
    project.add_issue(1)
    project.bin("run", "--issue", "1")
    job_id = project.jobs()[0]
    job = project.job(job_id)
    assert job["stage"] == "ready"
    bodies = sub_task_comments(project)
    first = [b for b in bodies if b.startswith("### Factory: sub-task 1 of 2 passed the gate\n\n")]
    second = [b for b in bodies if b.startswith("### Factory: sub-task 2 of 2 passed the gate\n\n")]
    assert len(first) == 1 and len(second) == 1, bodies
    sha1, sha2 = (s["commits"][0][:7] for s in job["subtasks"])
    assert f"- [x] 1. Add feature 1: done ({sha1})" in first[0]
    assert "- [ ] 2. Add feature 2: in progress" in first[0]
    assert f"- [x] 1. Add feature 1: done ({sha1})" in second[0]
    assert f"- [x] 2. Add feature 2: done ({sha2})" in second[0]
    assert second[0].endswith(f"\n\nPR: {job['pr_url']}")
    events = [json.loads(line) for line in (job_dir(project, job_id) / "events.jsonl").read_text().splitlines()]
    titles = [e["title"] for e in events if e["type"] == "comment"]
    assert titles.count("### Factory: sub-task 1 of 2 passed the gate") == 1
    assert titles.count("### Factory: sub-task 2 of 2 passed the gate") == 1


# ---- Criterion 4: a resume refreshes the PR body --------------------------------


def test_a_resume_refreshes_the_pr_body(project):
    project.config(max_rounds=2)
    project.scene(subtasks=2, gate_fail_rounds=[2, 3])
    project.add_issue(1)
    project.bin("run", "--issue", "1")
    job_id = project.jobs()[0]
    assert project.job(job_id)["stage"] == "needs-human"
    before = pr(project).get("body_edits", 0)
    project.bin("job", "feedback", job_id, input="Make the gate pass.")
    after = pr(project)
    assert after["body_edits"] == before + 1
    sha1 = project.job(job_id)["subtasks"][0]["commits"][0][:7]
    assert f"- [x] 1. Add feature 1: done ({sha1})" in after["body"]
    assert "- [ ] 2. Add feature 2: in progress" in after["body"]


# ---- Criterion 5: jobs without sub-tasks don't change --------------------------


def test_a_job_without_sub_tasks_never_edits_the_pr_body(project):
    project.add_issue(1)
    project.bin("run", "--issue", "1")
    job = project.job(project.jobs()[0])
    assert job["stage"] == "ready"
    p = pr(project)
    assert not p.get("body_edits")
    assert p["body"] == "Closes #1"
    assert not sub_task_comments(project)
    assert not [c for c in project.gh_state()["calls"] if c[:2] == ["pr", "edit"]]


# ---- Criterion 6: untrusted titles stay text ------------------------------------


def test_an_untrusted_title_stays_text(project):
    job_id = start(project, HOSTILE)
    assert project.job(job_id)["subtasks"][0]["title"] == HOSTILE
    project.bin("run", "--issue", "1")
    assert project.job(job_id)["stage"] == "ready"
    body = pr(project)["body"]
    (comment,) = [b for b in sub_task_comments(project) if b.startswith("### Factory: sub-task 1 of 2")]
    for text in (body, comment):
        assert "&lt;script&gt;" in text and "<script" not in text, text
        assert "](javascript:" not in text, text
    assert body.count(END) == 1 and body.rstrip().endswith(END), body
    assert body.rfind(END) > body.rfind(BEGIN) and body.count(BEGIN) == 1


# ---- Criterion 9: the roles and docs describe it -----------------------------------


def test_roles_and_docs_describe_sub_task_progress():
    roles = KIT / "template" / "factory" / "roles"
    for role in ("intake.md", "spec-writer.md"):
        assert "Suggested sub-tasks" in (roles / role).read_text(), role
    files = ["DESIGN.md", "README.md", "template/.claude/skills/factory/SKILL.md", "template/.kiro/steering/factory.md",
             "template/factory/roles/builder.md"]
    missing = [f for f in files if "factory:subtasks" not in (KIT / f).read_text()]
    assert not missing, missing
    rows = [line for line in (KIT / "docs" / "PLAN.md").read_text().splitlines()
            if line.startswith("|") and "sub-task progress" in line.lower()]
    assert rows and all(line.rstrip().endswith("| Done |") for line in rows), rows
