"""Pinned merges, the verdict in the run log, stopping on usage limits, and rescoped jobs' leftovers."""

import json
import subprocess
import sys

from conftest import KIT, sh
from test_dashboard import dashboard, post, ready_job

LEFTOVERS = "<!-- factory -->\n### Factory: left out of this PR"


def jobdir(project, job_id):
    return project.root / "factory" / "jobs" / job_id


def merge_calls(project):
    return [c for c in project.gh_state()["calls"] if c[:2] == ["pr", "merge"]]


def events(project, job_id):
    return [json.loads(l) for l in (jobdir(project, job_id) / "events.jsonl").read_text().splitlines()]


def calls(project, job_id):
    return [l.split("\t", 1) for l in (jobdir(project, job_id) / "agent-calls.log").read_text().splitlines()
            if "\t" in l]


def last_line(res):
    return res.stdout.strip().splitlines()[-1]


# ---- 1. merge only the approved commit -------------------------------------------


def test_ready_records_the_approved_commit_and_merge_pr_pins_it(project):
    job_id = ready_job(project)
    job = project.job(job_id)
    remote = sh(["git", "ls-remote", "origin", job["branch"]], project.root).stdout.split()[0]
    shown = json.loads(project.bin("job", "show", job_id).stdout)
    assert shown["approved_sha"] == remote
    project.bin("job", "merge-pr", job_id)
    [call] = merge_calls(project)
    assert call[:4] == ["pr", "merge", str(job["pr"]), "--squash"]
    assert call[call.index("--match-head-commit") + 1] == remote
    assert project.job(job_id)["stage"] == "merged"


def moved_branch(project, job_id):
    gh = project.gh_state()
    gh["prs"][str(project.job(job_id)["pr"])]["headRefOid"] = "f" * 40
    project.state.write_text(json.dumps(gh))


def test_a_branch_that_moved_after_approval_is_not_merged(project):
    job_id = ready_job(project)
    moved_branch(project, job_id)
    path = jobdir(project, job_id) / "job.json"
    before = path.read_text()
    sha = project.job(job_id)["approved_sha"]
    res = project.bin("job", "merge-pr", job_id, check=False)
    assert res.returncode == 1, res.stdout
    assert "approved commit" in res.stderr and "Head branch was modified" in res.stderr
    assert f"PR #{project.job(job_id)['pr']}" in res.stderr and sha[:7] in res.stderr
    assert path.read_text() == before
    assert project.gh_state()["prs"][str(project.job(job_id)["pr"])]["state"] == "OPEN"


def test_the_dashboard_shows_why_the_merge_was_refused(project):
    job_id = ready_job(project)
    moved_branch(project, job_id)
    with dashboard(project) as base:
        code, res = post(f"{base}/api/jobs/{job_id}/merge-pr")
    assert code == 409 and "approved commit" in res["error"], res
    assert project.job(job_id)["stage"] == "ready"


def test_auto_merge_is_pinned_too(project):
    project.config(auto_merge=True)
    project.add_issue(1)
    project.bin("run", "--issue", "1")
    job = project.job(project.jobs()[0])
    assert job["stage"] == "merged" and job["approved_sha"]
    [call] = merge_calls(project)
    assert call[call.index("--match-head-commit") + 1] == job["approved_sha"]


def test_a_ready_job_from_before_the_pin_still_merges(project):
    job_id = ready_job(project)
    path = jobdir(project, job_id) / "job.json"
    job = json.loads(path.read_text())
    del job["approved_sha"]
    path.write_text(json.dumps(job))
    project.bin("job", "merge-pr", job_id)
    assert project.job(job_id)["stage"] == "merged"
    [call] = merge_calls(project)
    assert "--match-head-commit" not in call


# ---- 2. the run log shows the verdict --------------------------------------------


def test_the_run_log_shows_the_verdict_not_the_replys_last_line(project):
    project.scene(reply_only=["code"])
    project.add_issue(1)
    out = project.bin("run", "--issue", "1").stdout
    assert "reviewer-code → VERDICT: PASS" in out and "reviewer-code → None." not in out, out
    assert "intake → DECISION: ACCEPT" in out and "approver → APPROVE" in out, out


def test_a_reply_without_a_file_is_still_printed(project):
    project.scene(silent=["code"])
    project.add_issue(1)
    out = project.bin("run", "--issue", "1").stdout
    assert "reviewer-code → " in out, out
    assert project.job(project.jobs()[0])["stage"] == "ready", out


# ---- 3. stop cleanly on usage or rate limits ---------------------------------------


def test_a_usage_limit_stops_the_run_and_the_next_run_resumes(project):
    project.scene(limit={"builder": 1})
    project.add_issue(1)
    res = project.bin("run", "--issue", "1", check=False)
    assert res.returncode == 3, res.stdout + res.stderr
    assert last_line(res) == "limit reached (resets 3am); resume with factory/bin/run --task gh:1"
    assert "STOPPED" not in res.stdout and "CRASHED" not in res.stdout
    [job_id] = project.jobs()
    d = jobdir(project, job_id)
    assert project.job(job_id)["stage"] == "build" and not (d / "build.md").exists()
    assert not any(role == "builder" and prompt.startswith("You finished without writing")
                   for role, prompt in calls(project, job_id))
    limits = [e for e in events(project, job_id) if e["type"] == "limit"]
    assert [(e["role"], e["resets"]) for e in limits] == [("builder", "3am")]
    finish = [e for e in events(project, job_id) if e["type"] == "agent-finish" and e["role"] == "builder"]
    assert finish[-1]["exit"] == 3

    out = project.bin("run", "--issue", "1").stdout
    assert project.job(job_id)["stage"] == "ready", out


def test_intake_hitting_a_limit_starts_nothing_after_it(project):
    project.scene(limit={"intake": 1})
    project.add_issue(1)
    res = project.bin("run", "--issue", "1", check=False)
    assert res.returncode == 3
    [job_id] = project.jobs()
    assert project.job(job_id)["stage"] == "intake"
    assert {role for role, _ in calls(project, job_id)} == {"intake"}


def test_a_reviewer_limit_keeps_the_job_in_review_until_the_next_run(project):
    project.scene(limit={"reviewer-code": 1}, surfaces="ui")
    project.add_issue(1)
    res = project.bin("run", "--issue", "1", check=False)
    assert res.returncode == 3, res.stdout + res.stderr
    [job_id] = project.jobs()
    rd = jobdir(project, job_id) / "round-1"
    assert project.job(job_id)["stage"] == "review"
    assert not (rd / "review-code.md").exists()
    assert "approver" not in {role for role, _ in calls(project, job_id)}
    reviewers = set(project.job(job_id)["agents"]["reviewers"])
    missing = {f"reviewer-{r}" for r in reviewers if not (rd / f"review-{r}.md").exists()}
    assert "reviewer-code" in missing and "ui" in reviewers
    before = len(calls(project, job_id))

    out = project.bin("run", "--issue", "1").stdout
    assert project.job(job_id)["stage"] == "ready", out
    rerun = {role for role, _ in calls(project, job_id)[before:] if role.startswith("reviewer-")}
    assert rerun == missing


def test_a_runtime_rate_limit_error_stops_the_run_without_a_reset_time(project):
    project.scene(limit_error={"builder": 1})
    project.add_issue(1)
    res = project.bin("run", "--issue", "1", check=False)
    assert res.returncode == 3, res.stdout + res.stderr
    assert last_line(res) == "limit reached; resume with factory/bin/run --task gh:1"


def test_limit_detection_is_narrow():
    review = "VERDICT: PASS\n\nWe hit a rate limit reached error in the logs.\n" + "\n".join(
        f"- finding {i}" for i in range(7))
    code = f"""
import json
from factory_core.runtimes import limit_reached as f
print(json.dumps([f("You've hit your 5-hour limit · resets 3am"), f("API Error: 429 rate_limit_error"),
                  f("VERDICT: PASS"), f({review!r}), f("Too many requests"), f("")]))
"""
    env = {"PYTHONPATH": str(KIT / "template" / "factory" / "lib"), "PATH": "/usr/bin:/bin"}
    res = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env=env, cwd=str(KIT))
    assert res.returncode == 0, res.stderr
    assert json.loads(res.stdout) == ["3am", "", None, None, "", None]
    assert len(review.splitlines()) == 10


def test_the_dashboard_timeline_renders_a_limit_event():
    html = (KIT / "template" / "factory" / "dashboard.html").read_text()
    assert 'case "limit"' in html and "hit a usage limit" in html


# ---- 4. keep rescoped leftovers ------------------------------------------------------


def leftover_comments(project, n="1"):
    return [c["body"] for c in project.gh_state()["issues"][n]["comments"] if c["body"].startswith(LEFTOVERS)]


def test_a_rescoped_job_links_its_issue_posts_leftovers_once_and_keeps_it_open(project):
    project.scene(rescoped=True)
    job_id = ready_job(project)
    job = project.job(job_id)
    assert job["pr_link"] == "Part of #1"
    assert project.gh_state()["prs"][str(job["pr"])]["body"].startswith("Part of #1")
    [comment] = leftover_comments(project)
    assert "- [ ] The second feature file" in comment and "- [ ] The docs page" in comment
    assert job["pr_url"] in comment

    project.bin("job", "merge-pr", job_id)
    assert project.job(job_id)["stage"] == "merged"
    issue = project.gh_state()["issues"]["1"]
    assert issue["state"] == "OPEN" and "factory" in issue["labels"]
    assert len(leftover_comments(project)) == 1
    rows = [r.split("\t") for r in project.bin("job", "queue").stdout.splitlines()]
    [row] = [r for r in rows if r[1] == "gh:1"]
    assert row[0] == "skip" and "merged part" in row[4], row


def test_jobs_that_were_not_rescoped_behave_as_before(project):
    job_id = ready_job(project)
    assert project.job(job_id)["pr_link"] == "Closes #1"
    project.bin("job", "merge-pr", job_id)
    assert project.gh_state()["issues"]["1"]["state"] == "CLOSED"
    assert leftover_comments(project) == []
    rows = [r.split("\t") for r in project.bin("job", "queue").stdout.splitlines()]
    assert not any(r[1] == "gh:1" and "merged part" in r[4] for r in rows)


def test_part_of_doesnt_close_an_issue_in_the_fake_gh(project):
    project.add_issue(1)
    project.add_issue(2)
    gh = project.gh_state()
    gh["prs"]["101"] = {"head": "x", "base": "main", "title": "t", "body": "Part of #1\nFixes #2",
                        "state": "OPEN", "isDraft": False, "comments": []}
    project.state.write_text(json.dumps(gh))
    sh(["gh", "pr", "merge", "101", "--squash"], project.root, project.env)
    issues = project.gh_state()["issues"]
    assert issues["1"]["state"] == "OPEN" and issues["2"]["state"] == "CLOSED"


def test_a_rescoped_local_task_stays_open_after_merge(project):
    project.scene(rescoped=True)
    key = project.bin("job", "submit", "--title", "Add a feature file", input="Please add feature.txt.").stdout.strip()
    project.bin("run", "--task", key)
    job_id = project.jobs()[0]
    assert project.job(job_id)["stage"] == "ready"
    project.bin("job", "merge-pr", job_id)
    assert project.job(job_id)["stage"] == "merged"
    ref = key.split(":", 1)[1]
    state = json.loads((project.root / "factory" / "inbox" / ".state" / f"{ref}.json").read_text())
    assert state["state"] != "done"
    assert sum("left out of this PR" in c["body"] for c in state["comments"]) == 1
    env = dict(project.env, PYTHONPATH=str(project.root / "factory" / "lib"))
    ready = sh([sys.executable, "-c", "from factory_core import sources; "
                "print([r for r, _ in sources.get('local').list_ready()])"], project.root, env).stdout
    assert ref in ready


def test_the_intake_role_forbids_splitting_a_task_that_says_not_to(project):
    text = (project.root / ".claude" / "agents" / "intake.md").read_text()
    assert "## Left out" in text
    rules = text.split("\n- ")
    assert any("one PR" in r and "NEEDS-INFO" in r and "rescope" in r for r in rules)
