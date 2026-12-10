"""GitLab merge requests through the forge layer, with the fake `glab`."""

import json

import pytest

from conftest import sh

MARKER = "<!-- factory -->"
BEGIN, END = "<!-- factory:subtasks:begin -->", "<!-- factory:subtasks:end -->"
ORIGIN = "https://gitlab.test/g/p.git"
REPO = "https://gitlab.test/g/p"  # what every `glab mr` call gets as -R
API = "projects/g%2Fp"  # origin's project in `glab api` paths


def gitlab_origin(project, url=ORIGIN):
    """Give origin a GitLab URL that git rewrites (insteadOf) to the local bare repo."""
    bare = project.root.parent / "origin.git"
    sh(["git", "config", "remote.origin.url", url], project.root)
    sh(["git", "config", f"url.{bare}.insteadOf", url], project.root)


def on_gitlab(project, **changes):
    """forge: gitlab on a GitLab origin, with the GitHub issue source off as INSTALL.md says."""
    gitlab_origin(project)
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
        "--description", "Factory task: local:add-a-feature-file", "--yes", "-R", REPO]


def test_gitlab_bin_pr_exists_and_open(project):
    on_gitlab(project)
    assert project.bin("pr", "exists", "feat", check=False).returncode == 1
    out = project.bin("pr", "open", "--base", "main", "--head", "feat", "--title", "T", input="Body\n")
    mr = only_mr(project)
    assert out.stdout.strip() == mr["web_url"] and mr["draft"] is True
    assert (mr["source_branch"], mr["target_branch"], mr["title"], mr["description"]) == ("feat", "main", "T", "Body")
    assert project.bin("pr", "exists", "feat", check=False).returncode == 0



# ---- only MRs from origin's own project --------------------------------------------


def seed_mr(project, iid, branch, **fields):
    s = project.glab_state()
    s["mrs"][str(iid)] = dict({"iid": iid, "source_branch": branch, "target_branch": "main", "title": "fork",
                               "description": "", "state": "opened", "draft": False,
                               "web_url": f"https://gitlab.test/g/p/-/merge_requests/{iid}", "notes": []},
                              **fields)
    project.set_glab_state(s)


def test_gitlab_fork_mr_on_the_job_branch_is_not_adopted(project):
    on_gitlab(project)
    branch = "factory/001-add-a-feature-file"
    seed_mr(project, 1, branch, source_project_id=99, target_project_id=1)
    job_id, out = run_task(project)
    job = project.job(job_id)
    assert job["branch"] == branch and job["stage"] == "ready", out
    mrs = project.glab_state()["mrs"]
    assert set(mrs) == {"1", "2"} and mrs["2"]["source_branch"] == branch
    assert mrs["2"]["source_project_id"] == mrs["2"]["target_project_id"] == 1
    assert job["pr"] == 2 and job["pr_url"] == mrs["2"]["web_url"]
    assert mrs["1"]["notes"] == [], "the fork MR is never touched"


@pytest.mark.parametrize("fields, found", [
    ({"source_project_id": 99, "target_project_id": 1}, False),
    ({"source_project_id": 1, "target_project_id": 1}, True),
    ({"target_project_id": 1}, False),
    ({"source_project_id": 1}, False),
    ({}, False),
    ({"source_project_id": "1", "target_project_id": "1"}, False),
    ({"source_project_id": True, "target_project_id": True}, False),
    ({"source_project_id": 1, "target_project_id": True}, False),
    ({"source_project_id": 0, "target_project_id": 0}, False),
])
def test_gitlab_pr_exists_only_for_origin_mrs(project, fields, found):
    on_gitlab(project)
    seed_mr(project, 1, "factory/x", **fields)
    assert project.bin("pr", "exists", "factory/x", check=False).returncode == (0 if found else 1)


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
        ["mr", "merge", str(job["pr"]), "--yes", "--auto-merge=false", "--squash", "--sha", job["approved_sha"],
         "-R", REPO]]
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
        ["mr", "merge", str(pr), "--yes", "--auto-merge=false", "--squash", "--sha", job["approved_sha"], "-R", REPO]]
    assert only_mr(project)["state"] == "merged"


def test_gitlab_merge_methods_map_to_glab_flags(project):
    job_id = ready_job(project, merge_method="merge")
    project.bin("job", "merge-pr", job_id)
    [call] = glab_calls(project, "mr", "merge")
    assert "--squash" not in call and "--rebase" not in call and "--yes" in call and "--auto-merge=false" in call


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
    assert glab_calls(project, "mr", "close") == [["mr", "close", str(project.job(job_id)["pr"]), "-R", REPO]]


# ---- Criterion 9: merged outside the factory ------------------------------------------


def test_gitlab_merge_never_waits_for_a_pipeline(project):
    job_id = ready_job(project, merge_method="rebase")
    project.bin("job", "merge-pr", job_id)
    [call] = glab_calls(project, "mr", "merge")
    assert "--auto-merge=false" in call and "--rebase" in call and "--sha" in call


# ---- Every glab call is pinned to origin's project --------------------------------------


def test_gitlab_calls_are_pinned_to_origin_not_another_remote(project):
    sh(["git", "remote", "add", "upstream", "https://gitlab.test/other/fork.git"], project.root)
    s = project.glab_state()
    s["members"]["7"] = 30
    project.set_glab_state(s)
    job_id = ready_job(project)
    note(project, 7, "/factory Use tabs.", username="dev")
    project.bin("job", "queue")
    assert project.job(job_id)["stage"] == "build"
    calls = [c for c in project.glab_state()["calls"] if c[:2] != ["auth", "status"]]
    kinds = {tuple(c[:2]) for c in calls}
    assert {("mr", "create"), ("mr", "list"), ("mr", "view"), ("mr", "update"), ("mr", "note")} <= kinds, kinds
    assert any(c[:2] == ["api", f"{API}/merge_requests/1/notes?per_page=100"] for c in calls)
    assert any(c[:2] == ["api", f"{API}/members/all/7"] for c in calls)
    for c in calls:
        if c[0] == "mr":
            assert c[-2:] == ["-R", REPO], c
        else:
            assert c[-2:] == ["--hostname", "gitlab.test"], c
            assert c[1] == "user" or c[1].startswith(API + "/"), c
        assert not any("other/fork" in a or ":fullpath" in a for a in c), c


def test_gitlab_https_origin_keeps_its_port(project):
    gitlab_origin(project, "https://gitlab.test:8443/g/p.git")
    s = project.glab_state()
    s["project"] = "gitlab.test:8443/g/p"
    project.set_glab_state(s)
    project.config(forge="gitlab")
    project.bin("pr", "open", "--base", "main", "--head", "feat", "--title", "T", input="Body\n")
    [call] = glab_calls(project, "mr", "create")
    assert call[-2:] == ["-R", "https://gitlab.test:8443/g/p"]
    code = "from factory_core import forge; print(forge.get().operator())"
    env = dict(project.env, PYTHONPATH=str(project.root / "factory" / "lib"))
    assert sh(["python3", "-c", code], project.root, env).stdout.strip() == "1"
    [api] = glab_calls(project, "api", "user")
    assert api[-2:] == ["--hostname", "gitlab.test:8443"]


def test_gitlab_nested_group_and_ssh_origin(project):
    gitlab_origin(project, "git@gitlab.test:g/sub/p.git")
    s = project.glab_state()
    s["project"] = "gitlab.test/g/sub/p"
    project.set_glab_state(s)
    project.config(forge="gitlab")
    project.bin("pr", "open", "--base", "main", "--head", "feat", "--title", "T", input="Body\n")
    [call] = glab_calls(project, "mr", "create")
    assert call[-2:] == ["-R", "https://gitlab.test/g/sub/p"]


def test_gitlab_refuses_an_origin_that_isnt_a_gitlab_project(project):
    project.config(forge="gitlab")  # origin stays a local path
    res = project.bin("pr", "exists", "feat", check=False)
    assert res.returncode == 2 and "isn't a GitLab project URL" in res.stderr, res.stderr
    assert not project.glab_state().get("calls"), "glab never runs without origin's project"


def test_gitlab_queue_advances_a_job_merged_outside(project):
    job_id = ready_job(project)
    s = project.glab_state()
    (iid,) = s["mrs"]
    s["mrs"][iid]["state"] = "merged"
    project.set_glab_state(s)
    project.bin("job", "queue")
    assert project.job(job_id)["stage"] == "merged"
    assert gh_pr_calls(project) == []


# ---- Criteria 10 and 11: MR notes steer by user id ----------------------------------


def note(project, uid, body, username=None, system=False):
    """Add a note to the job's MR in the fake glab, far in the future so it counts."""
    s = project.glab_state()
    (iid,) = s["mrs"]
    notes = s["mrs"][iid]["notes"]
    notes.append({"id": 5000 + len(notes), "body": body, "system": system,
                  "author": {"id": uid, "username": username or f"user{uid}"},
                  "created_at": f"2999-01-01T00:00:{len(notes):02d}Z"})
    project.set_glab_state(s)


def members(project, **levels):
    s = project.glab_state()
    s["members"].update({k.lstrip("u"): v for k, v in levels.items()})
    project.set_glab_state(s)


def member_calls(project, uid):
    return glab_calls(project, "api", f"{API}/members/all/{uid}")


def folder(project, job_id):
    return project.root / "factory" / "jobs" / job_id


def test_gitlab_operator_note_steers_by_id(project):
    job_id = ready_job(project)
    note(project, 1, "/factory Use tabs.", username="someone-else")
    project.bin("job", "queue")
    job = project.job(job_id)
    assert job["stage"] == "build" and job["round"] == 2
    text = (folder(project, job_id) / "feedback-1.md").read_text()
    assert "Use tabs." in text and f"PR #{job['pr']}" in text
    assert not glab_calls(project, "api", f"{API}/members/all/1"), "the operator needs no lookup"


def test_gitlab_developer_note_steers(project):
    job_id = ready_job(project)
    members(project, u7=30)
    note(project, 7, "/factory Use tabs.", username="dev")
    project.bin("job", "queue")
    assert project.job(job_id)["stage"] == "build"
    assert "@dev" in (folder(project, job_id) / "feedback-1.md").read_text()
    assert len(member_calls(project, 7)) == 1


def test_gitlab_maintainer_note_steers_a_needs_human_job(project):
    on_gitlab(project, auto_merge=True)
    s = project.glab_state()
    s["new_mr"] = {"head_sha": "f" * 40}
    project.set_glab_state(s)
    job_id, out = run_task(project)
    assert project.job(job_id)["stage"] == "needs-human", out
    members(project, u8=40)
    note(project, 8, "/factory Rebase it.", username="maint")
    project.bin("job", "queue")
    assert project.job(job_id)["stage"] == "build"
    assert "Rebase it." in (folder(project, job_id) / "feedback-1.md").read_text()


def test_gitlab_untrusted_notes_dont_steer(project):
    job_id = ready_job(project)
    members(project, u20=20, u404="404", u30=None)
    note(project, 20, "/factory Use tabs.", username="reporter")
    note(project, 20, "/factory reject Nope.", username="reporter")
    note(project, 404, "/factory approve", username="gone")
    note(project, 30, "/factory Use tabs.", username="no-level")
    note(project, 99, "/factory reject Mine now.", username="operator")  # the operator's username, not its id
    note(project, "1", "/factory Use tabs.", username="operator")  # an id that isn't an integer
    note(project, 1, "/factory reject System.", system=True)
    note(project, 1, f"{MARKER}\n/factory reject Marked.")
    for _ in range(2):
        project.bin("job", "queue")
    job = project.job(job_id)
    assert job["stage"] == "ready"
    assert not list(folder(project, job_id).glob("feedback-*.md"))
    assert not (folder(project, job_id) / "rejection.md").exists()
    assert only_mr(project)["state"] == "opened"
    for uid in (20, 404, 30, 99):  # each id that sent a live command is asked about once, then cached
        assert len(member_calls(project, uid)) == 1, uid
    assert not member_calls(project, 1) and not member_calls(project, "1")
    assert all(not c[1].startswith(f"{API}/members/all/") or c[1].rsplit("/", 1)[1] in {"20", "404", "30", "99"}
               for c in glab_calls(project, "api"))


def test_gitlab_member_lookups_are_cached_per_process(project):
    job_id = ready_job(project)
    members(project, u20=20)
    note(project, 20, "/factory Use tabs.", username="reporter")
    note(project, 20, "/factory Use spaces.", username="reporter")
    project.bin("job", "queue")
    assert len(member_calls(project, 20)) == 1
    assert project.job(job_id)["stage"] == "ready"
