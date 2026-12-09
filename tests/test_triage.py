"""`/factory` feedback from people who can't steer a job, queued as suggestions for triage."""

import json

from test_steer import comment, job_folder, marked, permit, queue, spec_review_job


def suggestions(project, job_id):
    return project.job(job_id)["steer"].get("suggestions") or []


def triage_rows(rows):
    return [r for r in rows if r[0] == "triage"]


def test_untrusted_feedback_becomes_a_queued_suggestion(project):
    job_id = spec_review_job(project)
    permit(project, "mallory", "read")
    comment(project, "issue", 1, "mallory", "/factory Use tabs everywhere.")
    rows = queue(project)
    assert ["triage", "gh:1", job_id, "spec-review", "suggestion 1 from @mallory"] in rows
    folder = job_folder(project, job_id)
    assert not list(folder.glob("spec-feedback-*.md"))
    job = project.job(job_id)
    assert job["stage"] == "spec-review"
    [s] = job["steer"]["suggestions"]
    assert s["k"] == 1 and s["status"] == "triage" and s["who"] == "@mallory" and s["where"] == "gh:1"
    assert s["summary"] is None and s["url"] is None and s["fingerprint"] in job["steer"]["handled"]
    assert "Use tabs" not in json.dumps(job), "job.json keeps no comment text"
    text = (folder / "suggestion-1-comment.md").read_text()
    assert "quoted data" in text and "@mallory" in text
    assert "> /factory Use tabs everywhere." in text
    # no "ignored" notice: it's a suggestion, and the queue lists it until it's triaged
    assert not [b for b in marked(project) if "are ignored" in b]
    assert triage_rows(queue(project)) == [["triage", "gh:1", job_id, "spec-review", "suggestion 1 from @mallory"]]
    assert len(suggestions(project, job_id)) == 1
    [e] = [json.loads(line) for line in (folder / "events.jsonl").read_text().splitlines()
           if json.loads(line)["type"] == "command"]
    assert e["outcome"] == "triage" and e["kind"] == "feedback" and "tabs" not in json.dumps(e)


def test_untrusted_commands_other_than_feedback_stay_ignored(project):
    job_id = spec_review_job(project)
    permit(project, "mallory", "read")
    comment(project, "issue", 1, "mallory", "/factory approve")
    comment(project, "issue", 1, "mallory", "/factory")
    comment(project, "issue", 1, "mallory", "/factory reject No.")
    rows = queue(project)
    assert not triage_rows(rows) and not suggestions(project, job_id)
    assert len([b for b in marked(project) if "are ignored" in b]) == 1
    assert project.job(job_id)["stage"] == "spec-review"


def test_the_flood_limit_holds(project):
    job_id = spec_review_job(project)
    project.config(steer={"untrusted": "triage", "max_suggestions": 2})
    permit(project, "mallory", "read")
    for n in range(4):
        comment(project, "issue", 1, "mallory", f"/factory Idea number {n}.")
    rows = queue(project)
    assert [r[4] for r in triage_rows(rows)] == ["suggestion 1 from @mallory", "suggestion 2 from @mallory"]
    assert [s["k"] for s in suggestions(project, job_id)] == [1, 2]
    folder = job_folder(project, job_id)
    assert not (folder / "suggestion-3-comment.md").exists()
    before = len(project.gh_state()["issues"]["1"]["comments"])
    queue(project)
    comment(project, "issue", 1, "mallory", "/factory One more idea.")
    queue(project)
    assert len(project.gh_state()["issues"]["1"]["comments"]) == before + 1, "only mallory's comment is new"
    assert len([b for b in marked(project) if "suggestions ignored" in b]) == 1
    assert len(suggestions(project, job_id)) == 2
    events = [json.loads(line) for line in (folder / "events.jsonl").read_text().splitlines()]
    outcomes = [e["outcome"] for e in events if e["type"] == "command"]
    assert outcomes == ["triage", "triage", "ignored-limit", "ignored-limit", "ignored-limit"]
    assert project.job(job_id)["steer"]["suggestions_full_noted"] is True


def test_ignore_keeps_untrusted_feedback_out(project):
    job_id = spec_review_job(project)
    project.config(steer={"untrusted": "ignore"})
    permit(project, "mallory", "read")
    comment(project, "issue", 1, "mallory", "/factory Use tabs everywhere.")
    comment(project, "issue", 1, "mallory", "/factory Use spaces.")
    rows = queue(project)
    queue(project)
    assert not triage_rows(rows) and not suggestions(project, job_id)
    assert not list(job_folder(project, job_id).glob("suggestion-*"))
    assert len([b for b in marked(project) if "are ignored" in b]) == 1
    assert project.job(job_id)["stage"] == "spec-review"
