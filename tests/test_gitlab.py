"""GitLab merge requests through the forge layer, with the fake `glab`."""

import json

MARKER = "<!-- factory -->"
BEGIN, END = "<!-- factory:subtasks:begin -->", "<!-- factory:subtasks:end -->"


def on_gitlab(project, **changes):
    """forge: gitlab, with the GitHub issue source off as INSTALL.md says for a GitLab repo."""
    cfg = json.loads((project.root / "factory" / "config.json").read_text())
    cfg["sources"]["github"]["enabled"] = False
    project.config(forge="gitlab", sources=cfg["sources"], **changes)


def run_task(project, title="Add a feature file"):
    key = project.bin("job", "submit", "--title", title, input="Please add feature.txt.").stdout.strip()
    out = project.bin("run", "--task", key).stdout
    [job_id] = project.jobs()
    return job_id, out


def only_mr(project):
    (mr,) = project.glab_state()["mrs"].values()
    return mr


def glab_calls(project, *prefix):
    return [c for c in project.glab_state().get("calls", []) if c[:len(prefix)] == list(prefix)]


def gh_pr_calls(project):
    return [c for c in project.gh_state().get("calls", []) if c[:1] == ["pr"]]


def ready_job(project, **changes):
    on_gitlab(project, **changes)
    job_id, out = run_task(project)
    assert project.job(job_id)["stage"] == "ready", out
    return job_id


# ---- Criterion 4: a GitLab job reaches ready ---------------------------------------


def test_gitlab_job_reaches_ready_with_an_mr(project):
    job_id = ready_job(project)
    job = project.job(job_id)
    mr = only_mr(project)
    assert mr["source_branch"] == job["branch"] and mr["target_branch"] == "main"
    assert mr["draft"] is False and mr["state"] == "opened"
    assert mr["description"] == "Factory task: local:add-a-feature-file"
    assert job["pr"] == mr["iid"] and job["pr_url"] == mr["web_url"]
    assert any(n["body"].startswith(MARKER) and "approved, ready to merge" in n["body"] for n in mr["notes"])
    assert gh_pr_calls(project) == []
    assert glab_calls(project, "mr", "create")[0][2:] == [
        "--draft", "--source-branch", job["branch"], "--target-branch", "main", "--title", "Add feature",
        "--description", "Factory task: local:add-a-feature-file", "--yes"]


def test_gitlab_bin_pr_exists_and_open(project):
    on_gitlab(project)
    assert project.bin("pr", "exists", "feat", check=False).returncode == 1
    out = project.bin("pr", "open", "--base", "main", "--head", "feat", "--title", "T", input="Body\n")
    mr = only_mr(project)
    assert out.stdout.strip() == mr["web_url"] and mr["draft"] is True
    assert (mr["source_branch"], mr["target_branch"], mr["title"], mr["description"]) == ("feat", "main", "T", "Body")
    assert project.bin("pr", "exists", "feat", check=False).returncode == 0


# ---- Criterion 5: sub-task progress in the MR description ---------------------------


def test_gitlab_mr_description_keeps_subtask_progress(project):
    project.scene(subtasks=2)
    job_id = ready_job(project)
    desc = only_mr(project)["description"]
    assert desc.startswith("Factory task: local:add-a-feature-file\n\n" + BEGIN), desc
    assert desc.count(BEGIN) == 1 and desc.count(END) == 1
    assert "- [x] 1. Add feature 1: done" in desc and "- [x] 2. Add feature 2: done" in desc
    edits = glab_calls(project, "mr", "update")
    assert any("--description" in c for c in edits)
    assert project.job(job_id)["stage"] == "ready"


# ---- Criterion 6: merges pinned to the approved commit ------------------------------


def test_gitlab_auto_merge_squashes_at_the_approved_commit(project):
    on_gitlab(project, auto_merge=True, merge_method="squash")
    job_id, out = run_task(project)
    job = project.job(job_id)
    assert job["stage"] == "merged", out
    assert job["approved_sha"]
    assert glab_calls(project, "mr", "merge") == [
        ["mr", "merge", str(job["pr"]), "--yes", "--squash", "--sha", job["approved_sha"]]]
    assert only_mr(project)["state"] == "merged"
    assert gh_pr_calls(project) == []


def test_gitlab_merge_pr_merges_a_ready_job(project):
    job_id = ready_job(project)
    pr = project.job(job_id)["pr"]
    out = project.bin("job", "merge-pr", job_id).stdout.strip()
    assert out == f"{job_id}: merged PR #{pr}"
    job = project.job(job_id)
    assert job["stage"] == "merged"
    assert glab_calls(project, "mr", "merge") == [
        ["mr", "merge", str(pr), "--yes", "--squash", "--sha", job["approved_sha"]]]
    assert only_mr(project)["state"] == "merged"


def test_gitlab_merge_methods_map_to_glab_flags(project):
    job_id = ready_job(project, merge_method="merge")
    project.bin("job", "merge-pr", job_id)
    [call] = glab_calls(project, "mr", "merge")
    assert "--squash" not in call and "--rebase" not in call and "--yes" in call


# ---- Criterion 7: a refused merge ----------------------------------------------------


def test_gitlab_refused_merge_leaves_the_job_ready(project):
    job_id = ready_job(project)
    s = project.glab_state()
    (iid,) = s["mrs"]
    s["mrs"][iid]["head_sha"] = "f" * 40
    project.set_glab_state(s)
    path = project.root / "factory" / "jobs" / job_id / "job.json"
    before = path.read_text()
    sha = project.job(job_id)["approved_sha"]
    res = project.bin("job", "merge-pr", job_id, check=False)
    assert res.returncode != 0, res.stdout
    assert "GitLab" in res.stderr and "approved commit" in res.stderr and sha[:7] in res.stderr, res.stderr
    assert f"MR !{iid}" in res.stderr
    assert path.read_text() == before and project.job(job_id)["stage"] == "ready"
    assert only_mr(project)["state"] == "opened"


def test_gitlab_refused_auto_merge_needs_a_human(project):
    on_gitlab(project, auto_merge=True)
    s = project.glab_state()
    s["new_mr"] = {"head_sha": "f" * 40}
    project.set_glab_state(s)
    job_id, out = run_task(project)
    job = project.job(job_id)
    assert job["stage"] == "needs-human", out
    decision = (project.root / "factory" / "jobs" / job_id / "decision.md").read_text()
    assert "GitLab" in decision and job["approved_sha"][:7] in decision
    mr = only_mr(project)
    assert mr["state"] == "opened"
    assert any(n["body"].startswith(MARKER) and "needs a human" in n["body"] for n in mr["notes"])


# ---- Criterion 8: reject closes the MR -----------------------------------------------


def test_gitlab_reject_closes_the_mr(project):
    job_id = ready_job(project)
    project.bin("job", "reject", job_id, input="Not needed.")
    assert project.job(job_id)["stage"] == "rejected"
    assert only_mr(project)["state"] == "closed"
    assert glab_calls(project, "mr", "close") == [["mr", "close", str(project.job(job_id)["pr"])]]


# ---- Criterion 9: merged outside the factory ------------------------------------------


def test_gitlab_queue_advances_a_job_merged_outside(project):
    job_id = ready_job(project)
    s = project.glab_state()
    (iid,) = s["mrs"]
    s["mrs"][iid]["state"] = "merged"
    project.set_glab_state(s)
    project.bin("job", "queue")
    assert project.job(job_id)["stage"] == "merged"
    assert gh_pr_calls(project) == []
