"""Steering waiting jobs with `/factory` comments on the task or the PR."""

import hashlib
import json

MARKER = "<!-- factory -->"


def comment(project, where, n, login, body, at=None, assoc=None):
    """Add a comment to issue or PR n in the fake gh state. Later comments get later times."""
    s = project.gh_state()
    comments = s["issues" if where == "issue" else "prs"][str(n)].setdefault("comments", [])
    c = {"author": {"login": login}, "body": body, "createdAt": at or f"2999-01-01T00:00:{len(comments):02d}Z"}
    if assoc:
        c["authorAssociation"] = assoc
    comments.append(c)
    project.state.write_text(json.dumps(s))
    return c


def permit(project, login, permission):
    """Give login a repo permission in the fake gh (admin, maintain, write, read, none)."""
    s = project.gh_state()
    s.setdefault("permissions", {})[login] = permission
    project.state.write_text(json.dumps(s))


def permission_calls(project, login):
    return [c for c in project.gh_state()["calls"]
            if c[:2] == ["api", f"repos/{{owner}}/{{repo}}/collaborators/{login}/permission"]]


def marked(project, n=1):
    return [c["body"] for c in project.gh_state()["issues"][str(n)]["comments"] if c["body"].startswith(MARKER)]


def queue(project):
    return [line.split("\t") for line in project.bin("job", "queue").stdout.splitlines()]


def job_folder(project, job_id):
    return project.root / "factory" / "jobs" / job_id


def spec_review_job(project):
    project.config(spec_approval=True)
    project.add_issue(1)
    project.bin("run", "--issue", "1")
    job_id = project.jobs()[0]
    assert project.job(job_id)["stage"] == "spec-review"
    return job_id


def ready_job(project):
    project.add_issue(1)
    project.bin("run", "--issue", "1")
    job = project.job(project.jobs()[0])
    assert job["stage"] == "ready" and job["pr"]
    return job


def test_approve_on_the_issue_builds_and_waits_for_a_slot(project):
    job_id = spec_review_job(project)
    comment(project, "issue", 1, "alice", "/factory approve")
    # no free slot: the command waits, unhandled
    project.config(concurrency=0)
    rows = queue(project)
    assert ["hold", "gh:1", job_id, "spec-review", "concurrency 0 reached"] in rows
    assert not (job_folder(project, job_id) / "spec-approval.md").exists()
    project.config(concurrency=2)
    project.bin("run", "--issue", "1")
    job = project.job(job_id)
    assert job["stage"] == "ready" and job["round"] == 1
    assert "By @alice in a comment on gh:1" in (job_folder(project, job_id) / "spec-approval.md").read_text()
    assert any("spec approved by @alice, building round 1" in b for b in marked(project))


def test_feedback_on_the_issue_goes_back_to_the_spec_writer(project):
    job_id = spec_review_job(project)
    comment(project, "issue", 1, "alice", "/factory Name it FEATURE.txt.")
    rows = queue(project)
    assert ["resume", "gh:1", job_id, "spec"] == rows[0][:4]
    text = (job_folder(project, job_id) / "spec-feedback-1.md").read_text()
    assert "Name it FEATURE.txt." in text and "@alice in a comment on gh:1" in text
    assert any("feedback from @alice sent back to the spec writer" in b for b in marked(project))


def test_writer_feedback_on_the_pr_starts_a_round(project):
    job = ready_job(project)
    pr = job["pr"]
    # the factory's own PR comment is marked
    assert all(c["body"].startswith(MARKER) for c in project.gh_state()["prs"][str(pr)]["comments"])
    permit(project, "bob", "write")
    comment(project, "pr", pr, "bob", "/factory Use tabs.")
    rows = queue(project)
    assert ["resume", "gh:1", job["id"], "build"] == rows[0][:4]
    j = project.job(job["id"])
    assert j["stage"] == "build" and j["round"] == 2
    text = (job_folder(project, job["id"]) / "feedback-1.md").read_text()
    assert "Use tabs." in text and f"@bob in a comment on PR #{pr}" in text
    assert any("feedback from @bob, starting round 2" in b for b in marked(project))


def test_maintainer_reject_on_the_issue_closes_the_pr(project):
    job = ready_job(project)
    permit(project, "dave", "maintain")
    comment(project, "issue", 1, "dave", "/factory reject Not needed.")
    rows = queue(project)
    assert any(r[:4] == ["skip", "gh:1", job["id"], "rejected"] for r in rows)
    assert project.job(job["id"])["stage"] == "rejected"
    rejection = (job_folder(project, job["id"]) / "rejection.md").read_text()
    assert "Not needed." in rejection and "@dave in a comment on gh:1" in rejection
    assert project.gh_state()["prs"][str(job["pr"])]["state"] == "CLOSED"
    bodies = marked(project)
    assert any("### Factory: rejected" in b for b in bodies)
    assert any("rejected by @dave" in b for b in bodies)


def test_commands_that_dont_fit_are_answered_once(project):
    project.scene(reviews={"code": {"1": "CHANGES", "2": "CHANGES", "3": "CHANGES"}})
    project.add_issue(1)
    project.bin("run", "--issue", "1")
    job = project.job(project.jobs()[0])
    assert job["stage"] == "needs-human" and job["pr"]
    pr_comments = project.gh_state()["prs"][str(job["pr"])]["comments"]
    assert pr_comments and all(c["body"].startswith(MARKER) for c in pr_comments)
    comment(project, "issue", 1, "alice", "/factory approve")
    comment(project, "issue", 1, "alice", "/factory reject")
    queue(project)
    queue(project)
    assert project.job(job["id"])["stage"] == "needs-human"
    bodies = marked(project)
    assert len([b for b in bodies if "`/factory approve` approves a spec" in b]) == 1
    assert len([b for b in bodies if "`/factory reject` needs a reason" in b]) == 1
    assert len(project.job(job["id"])["steer"]["handled"]) == 2


def test_untrusted_commenters_get_one_notice(project):
    job_id = spec_review_job(project)
    # authorAssociation counts for nothing: only write access does, asked once per login per pass
    permit(project, "mallory", "read")
    comment(project, "issue", 1, "mallory", "/factory approve", assoc="COLLABORATOR")
    comment(project, "issue", 1, "mallory", "/factory Use tabs.", assoc="MEMBER")
    queue(project)
    assert len(permission_calls(project, "mallory")) == 1
    comment(project, "issue", 1, "mallory", "/factory approve", assoc="OWNER")
    queue(project)
    queue(project)
    assert len(permission_calls(project, "mallory")) == 2, "handled comments aren't asked about again"
    assert not permission_calls(project, "alice"), "the issue author needs no permission check"
    assert project.job(job_id)["stage"] == "spec-review"
    assert not (job_folder(project, job_id) / "spec-approval.md").exists()
    assert len([b for b in marked(project) if "are ignored" in b]) == 1
    assert project.job(job_id)["steer"]["untrusted_noted"] is True


def test_a_failed_permission_lookup_fails_closed_for_that_comment_only(project):
    job_id = spec_review_job(project)
    permit(project, "ghost", "404")  # the fake gh fails this lookup, as for a deleted login
    permit(project, "bob", "write")
    comment(project, "issue", 1, "ghost", "/factory Use tabs.")
    comment(project, "issue", 1, "ghost", "/factory reject Nope.")
    comment(project, "issue", 1, "bob", "/factory approve")
    rows = queue(project)
    assert not any(r[0] == "error" for r in rows), rows
    assert ["resume", "gh:1", job_id, "build"] == rows[0][:4]
    assert len(permission_calls(project, "ghost")) == 1, "the failed answer is cached for the pass"
    assert "By @bob in a comment on gh:1" in (job_folder(project, job_id) / "spec-approval.md").read_text()
    assert not (job_folder(project, job_id) / "rejection.md").exists()
    assert len([b for b in marked(project) if "are ignored" in b]) == 1
    assert len(project.job(job_id)["steer"]["handled"]) == 3


def test_old_and_factory_comments_are_ignored(project):
    job = ready_job(project)
    comment(project, "issue", 1, "alice", "/factory Use tabs.", at="2000-01-01T00:00:00Z")
    comment(project, "issue", 1, "operator", f"{MARKER}\n/factory Use tabs.")
    comment(project, "pr", job["pr"], "operator", f"{MARKER}\n/factory Use tabs.")
    rows = queue(project)
    assert any(r[:4] == ["wait", "gh:1", job["id"], "ready"] for r in rows)
    assert project.job(job["id"])["stage"] == "ready"
    assert not (job_folder(project, job["id"]) / "feedback-1.md").exists()


def test_a_handled_comment_never_replays(project):
    job = ready_job(project)
    c = comment(project, "pr", job["pr"], "operator", "/factory Use tabs.", at=job["ended"])
    queue(project)
    assert project.job(job["id"])["stage"] == "build"
    # the job waits again in the same second as the comment
    path = job_folder(project, job["id"]) / "job.json"
    j = json.loads(path.read_text())
    j["stage"], j["ended"] = "ready", c["createdAt"]
    path.write_text(json.dumps(j))
    rows = queue(project)
    assert any(r[:4] == ["wait", "gh:1", job["id"], "ready"] for r in rows)
    assert not (job_folder(project, job["id"]) / "feedback-2.md").exists()
    fp = hashlib.sha256(json.dumps(["pr", "@operator", c["createdAt"], c["body"]]).encode()).hexdigest()
    assert fp in project.job(job["id"])["steer"]["handled"]


def test_intake_trust_is_unchanged_for_writers(project):
    project.scene(intake="NEEDS-INFO")
    project.add_issue(1)
    project.bin("run", "--issue", "1")
    job_id = project.jobs()[0]
    permit(project, "carol", "write")
    comment(project, "issue", 1, "carol", "Make it red.", at="2026-01-02T00:00:00Z", assoc="COLLABORATOR")
    assert any(r[:4] == ["wait", "gh:1", job_id, "needs-info"] for r in queue(project))
    comment(project, "issue", 1, "alice", "Blue.", at="2026-01-02T00:00:01Z")
    project.scene()
    project.bin("run", "--issue", "1")
    issue_md = (job_folder(project, job_id) / "issue.md").read_text()
    assert "Blue." in issue_md and "Make it red." not in issue_md


def test_docs_mention_comment_steering():
    from pathlib import Path
    kit = Path(__file__).resolve().parents[1]
    for f in ("README.md", "DESIGN.md", "docs/PLAN.md", "template/.claude/skills/factory/SKILL.md",
              "template/.kiro/steering/factory.md"):
        assert "/factory approve" in (kit / f).read_text(), f
