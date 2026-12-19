"""The job dialog's What's asked panel: askedFiles() and pickAsked() from factory/dashboard.html, run
under node with renderMarkdown()."""

import json
import shutil
import subprocess

import pytest

from conftest import KIT

PAGE = KIT / "template" / "factory" / "dashboard.html"
BLOCKS = (("// ---- asked:begin", "// ---- asked:end"), ("// ---- markdown:begin", "// ---- markdown:end"))
RUN = """
const input = JSON.parse(require("fs").readFileSync(0, "utf8"));
const parts = pickAsked(input.job, input.files);
process.stdout.write(JSON.stringify({files: askedFiles(input.job), parts,
                                     html: parts.map(p => renderMarkdown(p.text))}));
"""


def source(html):
    out = []
    for begin, end in BLOCKS:
        assert html.count(begin) == 1 and html.count(end) == 1
        out.append(html[html.index(begin):html.index(end)])
    return "\n".join(out)


def asked(job, files):
    if shutil.which("node") is None:
        pytest.skip("node isn't installed")
    res = subprocess.run(["node", "-e", source(PAGE.read_text()) + RUN],
                         input=json.dumps({"job": job, "files": files}), capture_output=True, text=True, timeout=30)
    assert res.returncode == 0, res.stderr
    return json.loads(res.stdout)


def job(stage, rnd=2, reviews=None):
    return {"id": "001-x", "stage": stage, "round": rnd, "reviews": reviews or {}}


def parts(stage, files, **kw):
    return [(p["heading"], p["file"], p["text"]) for p in asked(job(stage, **kw), files)["parts"]]


INTAKE = "DECISION: NEEDS-INFO\nRISK: low\n\n## Questions\n1. Which colour?\n2. Which size?\n\n## Notes\nnone\n"
SPEC = ("# Colour picker\n\n## Summary\n- Adds a picker.\n\n## Context\nlots\n\n## Acceptance criteria\n"
        "1. It picks.\n\n```gherkin\nFeature: x\n```\n\n## Assumptions\nnone\n")


def test_asked_files_per_stage():
    assert asked(job("needs-info"), {})["files"] == ["intake.md"]
    assert asked(job("spec-review"), {})["files"] == ["spec.md"]
    assert asked(job("ready"), {})["files"] == ["decision.md"]
    assert asked(job("needs-human", reviews={"code": "CHANGES", "security": "PASS"}), {})["files"] == [
        "decision.md", "build.md", "round-2/checks.md", "round-2/review-code.md", "round-2/review-security.md"]
    for stage in ("intake", "spec", "build", "gate", "review", "merged", "rejected"):
        assert asked(job(stage), {})["files"] == [], stage


def test_needs_info_shows_intakes_questions():
    assert parts("needs-info", {"intake.md": INTAKE}) == [
        ("Intake's questions (intake.md)", "intake.md", "1. Which colour?\n2. Which size?")]


def test_spec_review_shows_the_digest():
    assert parts("spec-review", {"spec.md": SPEC}) == [
        ("The spec to approve (spec.md)", "spec.md", "- Adds a picker.\n\n**Acceptance criteria**\n\n1. It picks.")]


def test_needs_human_shows_the_approvers_question_first():
    decision = ("ESCALATE\n\n## Summary\nsum\n\n## Why\nThe builder is blocked: x\n\n"
                "## For the human\nShould it be blue?\n")
    assert parts("needs-human", {"decision.md": decision, "build.md": "STATUS: BLOCKED\n\n## Summary\nb\n"}) == [
        ("The approver's question (decision.md)", "decision.md", "Should it be blue?")]


def test_needs_human_blocked_builder():
    decision = "ESCALATE\n\n## Summary\ns\n\n## Why\nThe builder is blocked:\n\nno token\n"
    build = "STATUS: BLOCKED\n\n# Build\n\n## Summary\n- Needs a token.\n\n## Blocked\nno token\n"
    assert parts("needs-human", {"decision.md": decision, "build.md": build}) == [
        ("The builder is blocked (build.md)", "build.md", "- Needs a token.")]


def test_needs_human_gate_failed():
    decision = "ESCALATE\n\n## Summary\ns\n\n## Why\nThe gate failed in round 3, the last allowed round.\n"
    checks = "# Checks\n\n## Summary\n- checks.sh: FAIL\n\n## Details\nlog\n"
    assert parts("needs-human", {"decision.md": decision, "round-3/checks.md": checks}, rnd=3) == [
        ("The last round's failing checks (round-3/checks.md)", "round-3/checks.md", "- checks.sh: FAIL")]


def test_needs_human_review_rounds_exhausted():
    decision = "ESCALATE\n\n## Summary\ns\n\n## Why\nReview rounds exhausted. Outstanding CHANGES in round-3/\n"
    files = {"decision.md": decision,
             "round-3/review-code.md": "VERDICT: CHANGES\n\n## Findings\n- rename it\n",
             "round-3/review-docs.md": "VERDICT: PASS\n\n## Findings\n- fine\n",
             "round-3/review-ux.md": "VERDICT: CHANGES\n\nno findings heading\n"}
    reviews = {"code": "CHANGES", "docs": "PASS", "ux": "CHANGES", "gone": "CHANGES"}
    assert parts("needs-human", files, rnd=3, reviews=reviews) == [
        ("Review findings: code (round-3/review-code.md)", "round-3/review-code.md", "- rename it"),
        ("Review findings: ux (round-3/review-ux.md)", "round-3/review-ux.md", files["round-3/review-ux.md"])]


def test_needs_human_review_rounds_without_review_files_fall_through_to_why():
    decision = "ESCALATE\n\n## Summary\ns\n\n## Why\nReview rounds exhausted. Outstanding CHANGES\n"
    assert parts("needs-human", {"decision.md": decision}, rnd=3, reviews={"code": "CHANGES"}) == [
        ("Why it needs you (decision.md)", "decision.md", "Review rounds exhausted. Outstanding CHANGES")]


def test_needs_human_other_reason_shows_why():
    decision = "ESCALATE\n\n## Summary\ns\n\n## Why\nThe merge failed: conflicts.\n"
    assert parts("needs-human", {"decision.md": decision, "build.md": "## Summary\nb\n"}) == [
        ("Why it needs you (decision.md)", "decision.md", "The merge failed: conflicts.")]


def test_ready_shows_the_summary():
    decision = "APPROVE\n\n## Summary\n- Ships the picker.\n\n## Why\nfine\n"
    assert parts("ready", {"decision.md": decision}) == [
        ("Ready to merge (decision.md)", "decision.md", "- Ships the picker.")]


def test_a_missing_section_shows_the_whole_file():
    assert parts("needs-info", {"intake.md": "DECISION: NEEDS-INFO\n\nWhich colour?\n"}) == [
        ("Intake's questions (intake.md)", "intake.md", "DECISION: NEEDS-INFO\n\nWhich colour?\n")]
    assert parts("spec-review", {"spec.md": "# Spec\n\nno sections\n"}) == [
        ("The spec to approve (spec.md)", "spec.md", "# Spec\n\nno sections\n")]
    assert parts("ready", {"decision.md": "APPROVE\n"}) == [("Ready to merge (decision.md)", "decision.md", "APPROVE\n")]
    assert parts("needs-human", {"decision.md": "ESCALATE\n"}) == [
        ("Why it needs you (decision.md)", "decision.md", "ESCALATE\n")]
    # "## Questions" must be the whole line, as in common.section
    assert parts("needs-info", {"intake.md": "## Questionsx\nq\n"})[0][2] == "## Questionsx\nq\n"


def test_a_missing_file_gives_no_parts():
    for stage in ("needs-info", "spec-review", "needs-human", "ready", "build", "merged"):
        assert asked(job(stage), {"other.md": "## Questions\nq\n"})["parts"] == [], stage


def test_hostile_markdown_stays_text():
    hostile = ("<script>alert(1)</script>\n\nLook: <img src=x onerror=alert(1)>\n\n"
               "[click](javascript:alert(1)) and text with ## For the human inside it\n")
    decision = f"ESCALATE\n\n## Summary\n{hostile}\n## Why\nThe merge failed. {hostile}"
    cases = [("needs-human", {"decision.md": decision}, "Why it needs you (decision.md)"),
             ("needs-human", {"decision.md": decision + "\n## For the human\n" + hostile},
              "The approver's question (decision.md)"),
             ("ready", {"decision.md": decision}, "Ready to merge (decision.md)"),
             ("needs-info", {"intake.md": "## Questions\n" + hostile}, "Intake's questions (intake.md)"),
             ("spec-review", {"spec.md": "## Summary\n" + hostile}, "The spec to approve (spec.md)")]
    for stage, files, heading in cases:
        out = asked(job(stage), files)
        assert [p["heading"] for p in out["parts"]] == [heading], stage
        assert "<script" in out["parts"][0]["text"]
        [html] = out["html"]
        assert "<script" not in html and "<img" not in html, (stage, html)
        assert "href" not in html and "<a" not in html, (stage, html)  # no javascript: link
