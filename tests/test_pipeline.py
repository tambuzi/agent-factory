"""End-to-end runs of the headless driver with the fake runtime."""

import json

from conftest import sh


def run(project, *args):
    return project.bin("run", *args)


def test_happy_path_stops_at_ready_without_auto_merge(project):
    project.add_issue(1)
    out = run(project, "--issue", "1").stdout
    [job_id] = project.jobs()
    job = project.job(job_id)
    assert job["stage"] == "ready", out
    assert job["gate"] == "PASS" and job["reviews"] == {"code": "PASS"}
    gh = project.gh_state()
    pr = gh["prs"][str(job["pr"])]
    assert pr["state"] == "OPEN" and pr["isDraft"] is False
    assert "factory:approved" in gh["issues"]["1"]["labels"]
    assert any("approved, ready to merge" in c["body"] for c in pr["comments"])
    # context.md was written for every agent
    assert (project.root / "factory" / "jobs" / job_id / "context.md").exists()
    # a clean run teaches nothing: no learner
    assert "LEARN: no" in out
    # a human merges: the next queue moves the job to merged
    gh["prs"][str(job["pr"])]["state"] = "MERGED"
    project.state.write_text(json.dumps(gh))
    project.bin("job", "queue")
    assert project.job(job_id)["stage"] == "merged"


def test_auto_merge_merges_through_gh(project):
    project.config(auto_merge=True)
    project.add_issue(1)
    run(project, "--issue", "1")
    job = project.job(project.jobs()[0])
    assert job["stage"] == "merged"
    assert project.gh_state()["prs"][str(job["pr"])]["state"] == "MERGED"
    assert not (project.root / ".worktrees" / job["id"]).exists()


def test_gate_failure_goes_back_to_builder_without_reviewers(project):
    project.scene(gate_fail_rounds=[1])
    project.add_issue(1)
    run(project, "--issue", "1")
    job_id = project.jobs()[0]
    d = project.root / "factory" / "jobs" / job_id
    assert (d / "round-1" / "checks.md").read_text().startswith("GATE: FAIL")
    assert not (d / "round-1" / "review-code.md").exists(), "no reviewer runs on a failing build"
    assert project.job(job_id)["round"] == 2 and project.job(job_id)["stage"] == "ready"
    calls = (d / "agent-calls.log").read_text()
    assert "The gate failed: read round-1/checks.md" in calls


def test_review_changes_start_another_round_then_learner_runs(project):
    project.scene(reviews={"code": {"1": "CHANGES"}})
    project.add_issue(1)
    out = run(project, "--issue", "1").stdout
    job_id = project.jobs()[0]
    d = project.root / "factory" / "jobs" / job_id
    assert project.job(job_id)["round"] == 2
    assert "Round 1 reviews are in round-1/" in (d / "agent-calls.log").read_text()
    retro = (d / "retro.md").read_text()
    assert retro.startswith("CORRECTIONS: 1") and "review-code asked for changes" in retro
    assert (d / "learn.md").read_text().startswith("LEARNED: 1")
    # without agenticOS the lesson is kept locally and reaches the next job's context
    assert "STORED: local" in out
    lessons = (project.root / "factory" / "jobs" / "_lessons.md").read_text()
    assert "end it with a newline" in lessons
    project.scene()
    project.add_issue(2, title="Second feature")
    project.bin("job", "create", "2")
    ctx = (project.root / "factory" / "jobs" / project.jobs()[1] / "context.md").read_text()
    assert "end it with a newline" in ctx


def test_protected_path_change_fails_the_gate(project):
    project.scene(protected_rounds=[1])
    project.add_issue(1)
    run(project, "--issue", "1")
    d = project.root / "factory" / "jobs" / project.jobs()[0]
    checks = (d / "round-1" / "checks.md").read_text()
    assert checks.startswith("GATE: FAIL") and "M factory/config.json" in checks


def test_rounds_run_out_and_a_human_is_asked(project):
    project.scene(reviews={"code": {"1": "CHANGES", "2": "CHANGES", "3": "CHANGES"}})
    project.add_issue(1)
    run(project, "--issue", "1")
    job = project.job(project.jobs()[0])
    assert job["stage"] == "needs-human" and job["round"] == 3
    gh = project.gh_state()
    assert "factory:needs-human" in gh["issues"]["1"]["labels"]
    # feedback starts a fresh round budget
    out = project.bin("job", "feedback", "1", input="Ignore the newline nit.").stdout
    assert "feedback-1.md, round 4" in out
    project.scene()
    run(project, "--issue", "1")
    assert project.job(job["id"])["stage"] == "ready"


def test_needs_info_parks_then_resumes_after_the_author_replies(project):
    project.scene(intake="NEEDS-INFO")
    project.add_issue(1)
    run(project, "--issue", "1")
    job_id = project.jobs()[0]
    assert project.job(job_id)["stage"] == "needs-info"
    assert "wait" in project.bin("job", "queue").stdout
    gh = project.gh_state()
    gh["issues"]["1"]["comments"].append({"author": {"login": "alice"}, "body": "Blue.",
                                          "createdAt": "2026-01-02T00:00:00Z"})
    project.state.write_text(json.dumps(gh))
    project.scene()
    run(project, "--issue", "1")
    assert project.job(job_id)["stage"] == "ready"
    assert (project.root / "factory" / "jobs" / job_id / "intake-1.md").exists()


def test_reject_at_intake_removes_the_label(project):
    project.scene(intake="REJECT")
    project.add_issue(1)
    run(project, "--issue", "1")
    assert project.job(project.jobs()[0])["stage"] == "rejected"
    assert "factory" not in project.gh_state()["issues"]["1"]["labels"]


def test_blocked_builder_escalates(project):
    project.scene(blocked=True)
    project.add_issue(1)
    run(project, "--issue", "1")
    job_id = project.jobs()[0]
    assert project.job(job_id)["stage"] == "needs-human"
    assert "product decision" in (project.root / "factory" / "jobs" / job_id / "decision.md").read_text()


def test_ui_surface_routes_ux_ui_and_qa_reviewers(project):
    project.scene(surfaces="ui", risk="medium")
    project.add_issue(1)
    run(project, "--issue", "1")
    job = project.job(project.jobs()[0])
    assert set(job["agents"]["reviewers"]) == {"code", "ux", "ui", "qa"}
    assert set(job["reviews"]) == {"code", "ux", "ui", "qa"}


def test_drain_queue_respects_unlabeled_issues(project):
    project.add_issue(1)
    project.add_issue(2, title="Not for the factory", labels=())
    run(project)
    assert len(project.jobs()) == 1


def test_illegal_transition_is_refused(project):
    project.add_issue(1)
    job_id = project.bin("job", "create", "1").stdout.strip()
    res = project.bin("job", "advance", job_id, "approve", check=False)
    assert res.returncode == 1 and "not a legal transition" in res.stderr


def test_unlabeled_issue_cannot_become_a_job(project):
    project.add_issue(1, labels=())
    res = project.bin("job", "create", "1", check=False)
    assert res.returncode == 1 and "isn't queued for the factory" in res.stderr


def test_dashboard_index_lists_jobs(project):
    project.add_issue(1)
    job_id = project.bin("job", "create", "1").stdout.strip()
    index = json.loads((project.root / "factory" / "jobs" / "index.json").read_text())
    assert index["jobs"] == [job_id]
    sh(["git", "check-ignore", "factory/jobs/x", ".worktrees/x"], project.root)


def test_a_reviewer_that_replies_instead_of_writing_is_salvaged_or_nudged(project):
    project.scene(surfaces="ui", reply_only=["ux"], silent=["ui"])
    project.add_issue(1)
    run(project, "--issue", "1")
    job = project.job(project.jobs()[0])
    assert job["stage"] == "ready", job
    rd = project.root / "factory" / "jobs" / job["id"] / "round-1"
    ux = (rd / "review-ux.md").read_text()
    assert ux.startswith("VERDICT: PASS") and "replied instead of writing" in ux and "Here is my review" not in ux
    assert "written after a nudge" in (rd / "review-ui.md").read_text()


def test_spec_is_posted_on_the_task(project):
    project.add_issue(1)
    run(project, "--issue", "1")
    comments = [c["body"] for c in project.gh_state()["issues"]["1"]["comments"]]
    [spec] = [c for c in comments if "### Factory spec: Add feature" in c]
    assert "1. feature.txt exists" in spec and "The file may be empty" in spec
    assert "```gherkin" not in spec and "Building it now." in spec


def test_malformed_spec_is_refused_and_fixed_once(project):
    project.scene(bad_spec=True)
    project.add_issue(1)
    out = run(project, "--issue", "1").stdout
    job_id = project.jobs()[0]
    assert "spec refused" in out and "no ```gherkin block" in out
    calls = (project.root / "factory" / "jobs" / job_id / "agent-calls.log").read_text()
    assert "refused spec.md" in calls
    assert project.job(job_id)["stage"] == "ready"


def test_spec_approval_parks_then_feedback_then_approve(project):
    project.config(spec_approval=True)
    project.add_issue(1)
    run(project, "--issue", "1")
    job_id = project.jobs()[0]
    d = project.root / "factory" / "jobs" / job_id
    assert project.job(job_id)["stage"] == "spec-review" and project.job(job_id)["round"] == 0
    assert "factory:needs-human" in project.gh_state()["issues"]["1"]["labels"]
    assert "wait" in project.bin("job", "queue").stdout
    # building is refused without an approval
    assert project.bin("job", "advance", job_id, "build", check=False).returncode != 0
    # changes go back to the spec writer, which revises and posts again
    assert "spec-feedback-1.md" in project.bin("job", "feedback", "1", input="Name it FEATURE.txt.").stdout
    run(project, "--issue", "1")
    assert project.job(job_id)["stage"] == "spec-review"
    assert "revised after feedback" in (d / "spec.md").read_text()
    comments = [c["body"] for c in project.gh_state()["issues"]["1"]["comments"]]
    assert any("### Factory spec (revised): Add feature" in c for c in comments)
    # approval builds it
    assert "spec approved" in project.bin("job", "approve-spec", "1").stdout
    run(project, "--issue", "1")
    job = project.job(job_id)
    assert job["stage"] == "ready" and job["round"] == 1
    assert "Build the spec." in (d / "agent-calls.log").read_text()
