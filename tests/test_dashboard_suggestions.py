"""Accepting triaged suggestions from the dashboard: POST /api/jobs/<job>/accept and the
dialog's Suggestions section (suggestionList() from factory/dashboard.html, run under node)."""

import json
import re
import shutil
import subprocess

import pytest

from conftest import KIT
from test_dashboard import dashboard, post
from test_flow import flow_source
from test_steer import job_folder
from test_triage import SUMMARY, posted_suggestion, suggestions


def feedback_files(project, job_id):
    return sorted(p.name for p in job_folder(project, job_id).glob("*feedback-*.md"))


# ---- POST /api/jobs/<job>/accept ---------------------------------------------------


def test_dashboard_accept_matches_the_cli(project):
    job_id = posted_suggestion(project)
    with dashboard(project) as base:
        code, res = post(f"{base}/api/jobs/{job_id}/accept", {"k": 1})
    assert code == 200 and "suggestion 1 accepted" in res["output"], (code, res)
    text = (job_folder(project, job_id) / "spec-feedback-1.md").read_text()
    assert SUMMARY in text and "Use tabs everywhere" not in text
    job = project.job(job_id)
    assert job["stage"] == "spec" and job["steer"]["suggestions"][0]["status"] == "accepted"


def test_dashboard_accept_refuses_a_bad_k_before_running_anything(project):
    job_id = posted_suggestion(project)
    path = job_folder(project, job_id) / "job.json"
    before = path.read_bytes()
    with dashboard(project) as base:
        for body in ({}, {"k": None}, {"k": 0}, {"k": -1}, {"k": 1.5}, {"k": "1"}, {"k": True}):
            code, res = post(f"{base}/api/jobs/{job_id}/accept", body)
            assert (code, res) == (400, {"error": "k must be a positive integer"}), (body, code, res)
            assert path.read_bytes() == before, body
    assert feedback_files(project, job_id) == []


def test_dashboard_accept_that_cant_apply_changes_nothing(project):
    job_id = posted_suggestion(project)
    path = job_folder(project, job_id) / "job.json"
    with dashboard(project) as base:
        url = f"{base}/api/jobs/{job_id}/accept"
        before = path.read_bytes()
        code, res = post(url, {"k": 9})
        assert code == 409 and "no suggestion 9" in res["error"] and not res["error"].startswith("job: "), res
        assert path.read_bytes() == before and feedback_files(project, job_id) == []
        code, res = post(url, {"k": 1})
        assert code == 200, res
        # the spec agent answers the feedback, so the job waits on a human again
        project.bin("run", "--issue", "1")
        assert project.job(job_id)["stage"] == "spec-review"
        before, files = path.read_bytes(), feedback_files(project, job_id)
        assert files == ["spec-feedback-1.md"]
        code, res = post(url, {"k": 1})
        assert code == 409 and "suggestion 1 is accepted, not posted" in res["error"], res
        assert path.read_bytes() == before and feedback_files(project, job_id) == files


def test_dashboard_accept_keeps_the_job_action_protections(project):
    job_id = posted_suggestion(project)
    path = job_folder(project, job_id) / "job.json"
    before = path.read_bytes()
    with dashboard(project) as base:
        url = f"{base}/api/jobs/{job_id}/accept"
        cases = [
            (403, url, {"Origin": "http://evil.test"}, None),
            (403, url, {"X-Factory": None}, None),
            (403, url, {"Host": "evil.test"}, None),
            (415, url, {"Content-Type": "text/plain"}, b'{"k": 1}'),
            (404, f"{base}/api/jobs/999-nope/accept", {}, None),
        ]
        for status, u, headers, raw in cases:
            code, res = post(u, {"k": 1}, headers, raw)
            assert code == status, (u, headers, code, res)
            assert path.read_bytes() == before, (u, headers)
    assert suggestions(project, job_id)[0]["status"] == "posted"
    assert feedback_files(project, job_id) == []


# ---- suggestionList(job, canAccept) under node ---------------------------------------


def suggestion_list(job, can_accept):
    if shutil.which("node") is None:
        pytest.skip("node isn't installed")
    html = (KIT / "template" / "factory" / "dashboard.html").read_text()
    run = """
const input = JSON.parse(require("fs").readFileSync(0, "utf8"));
process.stdout.write(JSON.stringify(suggestionList(input.job, input.canAccept)));
"""
    res = subprocess.run(["node", "-e", flow_source(html) + run], capture_output=True, text=True, timeout=30,
                         input=json.dumps({"job": job, "canAccept": can_accept}))
    assert res.returncode == 0, res.stderr
    return json.loads(res.stdout)


def entry(k, status, **kw):
    return dict({"k": k, "who": "@mallory", "where": "gh:1", "at": "2026-12-01T10:00:00Z", "url": None,
                 "fingerprint": f"f{k}", "status": status, "summary": None}, **kw)


def test_suggestion_text_is_shown_as_text():
    bad = entry(1, "posted", who="@<b>x</b>", summary="<img src=x onerror=alert(1)>", url="javascript:alert(1)")
    out = suggestion_list({"id": "001-x", "steer": {"suggestions": [bad]}}, True)
    assert "<img" not in out and "<b>" not in out, out
    assert "&lt;img" in out and "&lt;b&gt;" in out, out
    assert 'href="javascript' not in out.lower(), out
    good = entry(1, "posted", url="https://github.com/o/r/issues/1#issuecomment-1", summary="ok")
    out = suggestion_list({"id": "001-x", "steer": {"suggestions": [good]}}, True)
    links = re.findall(r"<a [^>]*>", out)
    assert len(links) == 1, out
    assert 'href="https://github.com/o/r/issues/1#issuecomment-1"' in links[0]
    assert 'rel="noopener noreferrer"' in links[0]


def test_accept_buttons_only_on_posted_suggestions_when_allowed():
    job = {"id": "001-x", "steer": {"suggestions": [
        entry(1, "triage"),
        entry(2, "posted", summary="Posted summary.\nSecond line."),
        entry(3, "accepted", summary="Accepted summary."),
        entry(4, "not-relevant", summary="Hidden reason."),
    ]}}
    out = suggestion_list(job, True)
    buttons = re.findall(r"<button [^>]*>([^<]*)</button>", out)
    assert buttons == ["Accept"], out
    assert re.findall(r'data-k="([^"]*)"', out) == ["2"], out
    assert suggestion_list(job, False).count("<button") == 0
    items = re.findall(r"<li [^>]*>.*?</li>", out, re.S)
    assert len(items) == 4
    assert "Posted summary.\nSecond line." in items[1] and "Accepted summary." in items[2]
    assert "sugg-summary" not in items[0] and "Hidden reason." not in items[3]
    assert suggestion_list({"id": "001-x"}, True) == ""
    assert suggestion_list({"id": "001-x", "steer": {"suggestions": []}}, True) == ""


# ---- the page and the docs -------------------------------------------------------------


def test_the_page_accepts_through_the_action_flow():
    html = (KIT / "template" / "factory" / "dashboard.html").read_text()
    assert 'act(job, [`Accept suggestion ${k}`, "accept", false, false], {k})' in html
    assert 'suggestionList(job, API && STEERABLE.includes(job.stage))' in html
    assert 'const STEERABLE = ["spec-review", "needs-human", "ready"]' in html


def test_the_docs_cover_accepting_from_the_dashboard(project):
    out = project.bin("dashboard", "--help").stdout
    assert "accept" in out and '{"k": n}' in out
    expected = {
        "README.md": "**Accept** button in the dashboard's job dialog",
        "DESIGN.md": "accepting from the dashboard posts",
        "INSTALL.md": "accepts a posted suggestion (`job accept`)",
        "docs/PLAN.md": "Accepting a suggestion from the dashboard",
        "template/.claude/skills/factory/SKILL.md": "accept one from the dashboard's job dialog",
        "template/.kiro/steering/factory.md": "accept one from the dashboard's job dialog",
    }
    for doc, phrase in expected.items():
        assert phrase in " ".join((KIT / doc).read_text().split()), doc
