"""The dashboard page itself: renderMarkdown() and serverOutdated() run under node, and the contrast of its
two palettes."""

import json
import re
import shutil
import subprocess

import pytest

from conftest import KIT

PAGE = KIT / "template" / "factory" / "dashboard.html"
BEGIN, END = "// ---- markdown:begin", "// ---- markdown:end"
RUN = """
const input = JSON.parse(require("fs").readFileSync(0, "utf8"));
process.stdout.write(JSON.stringify(input.map(renderMarkdown)));
"""


def markdown_source(html):
    assert html.count(BEGIN) == 1 and html.count(END) == 1
    return html[html.index(BEGIN):html.index(END)]


def render(*texts):
    if shutil.which("node") is None:
        pytest.skip("node isn't installed")
    res = subprocess.run(["node", "-e", markdown_source(PAGE.read_text()) + RUN], input=json.dumps(texts),
                         capture_output=True, text=True, timeout=30)
    assert res.returncode == 0, res.stderr
    return json.loads(res.stdout)


def test_html_in_a_job_file_shows_as_text():
    script, img = render("<script>alert(1)</script>", "Look: <img src=x onerror=alert(1)>")
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in script and "<script" not in script
    assert "&lt;img src=x onerror=alert(1)&gt;" in img and "<img" not in img


def test_only_safe_links_get_an_href():
    for text in ("[x](javascript:alert(1))", "[x]( JavaScript:alert(1))", "[x](  jAvAsCrIpT:alert(1))",
                 "[x](data:text/html,hi)", "[x](vbscript:msgbox(1))", "[x](java\tscript:alert(1))"):
        [out] = render(text)
        assert "href" not in out and "<a" not in out, (text, out)
    [https] = render("[x](https://example.com)")
    assert '<a href="https://example.com" target="_blank" rel="noopener noreferrer">x</a>' in https
    for url in ("http://example.com/a?b=1", "#top", "/jobs/x", "spec.md"):
        [out] = render(f"[x]({url})")
        assert "href=" in out and 'rel="noopener noreferrer"' in out, (url, out)
    [quoted] = render('[x](https://e.com/" onmouseover="alert(1))')
    assert 'href="https://e.com/&quot; onmouseover=&quot;alert(1)"' in quoted or "href" not in quoted


def test_markdown_blocks():
    text = "\n".join([
        "# Title", "", "## Part", "", "> a quote", "", "Some **bold**, *italic* and `<code>`.", "",
        "- one", "- two", "  - nested", "", "1. first", "2. second", "", "| a | b |", "|---|:-:|", "| 1 | <x> |", "",
        "```", "<b>raw</b>", "  kept", "```", "", "~~~", "# not a heading", "~~~", "", "---", "after"])
    [out] = render(text)
    assert "<h1>Title</h1>" in out and "<h2>Part</h2>" in out
    assert "<blockquote><p>a quote</p></blockquote>" in out
    assert "<strong>bold</strong>" in out and "<em>italic</em>" in out and "<code>&lt;code&gt;</code>" in out
    assert "<ul><li>one</li><li>two<ul><li>nested</li></ul></li></ul>" in out
    assert "<ol><li>first</li><li>second</li></ol>" in out
    assert "<table>" in out and "<th>a</th>" in out and "<td>&lt;x&gt;</td>" in out
    assert "<pre><code>&lt;b&gt;raw&lt;/b&gt;\n  kept</code></pre>" in out
    assert "<pre><code># not a heading</code></pre>" in out
    assert "<hr>" in out and "<p>after</p>" in out
    assert "<b>" not in out


def test_markdown_handles_odd_input():
    out = render("", "```\nnever closed", "| not | a table |", "*", "**", "[](", "\u0000<\u0000")
    assert out[0] == ""
    assert out[1] == "<pre><code>never closed</code></pre>"
    assert "<table" not in out[2]
    assert all("<script" not in o and "\u0000" not in o for o in out)


def test_server_outdated_compares_the_versions():
    if shutil.which("node") is None:
        pytest.skip("node isn't installed")
    html = PAGE.read_text()
    begin, end = "// ---- version:begin", "// ---- version:end"
    assert html.count(begin) == 1 and html.count(end) == 1
    cases = [{"version": "abc123abc123", "disk_version": "abc123abc123"},
             {"version": "abc123abc123", "disk_version": "def456def456"},
             {"disk_version": "abc123abc123"},
             {"version": "", "disk_version": ""}]
    run = 'process.stdout.write(JSON.stringify(JSON.parse(require("fs").readFileSync(0, "utf8")).map(serverOutdated)));'
    res = subprocess.run(["node", "-e", html[html.index(begin):html.index(end)] + run], input=json.dumps(cases),
                         capture_output=True, text=True, timeout=30)
    assert res.returncode == 0, res.stderr
    assert json.loads(res.stdout) == [False, True, True, True]


# ---- the palettes: WCAG AA (4.5:1) for every text colour on both backgrounds, light and dark ----

TEXT = ("ink", "muted", "accent", "pass", "fail", "running", "waiting", "done")


def palettes(html):
    css = html[html.index("<style>"):html.index("</style>")]
    light = re.search(r"^\s*:root\s*\{(.*?)\}", css, re.S | re.M).group(1)
    dark = re.search(r"@media\s*\(prefers-color-scheme:\s*dark\)\s*\{\s*:root\s*\{(.*?)\}", css, re.S).group(1)
    return {name: dict(re.findall(r"--([a-z0-9-]+):\s*(#[0-9a-fA-F]{6})\b", block))
            for name, block in (("light", light), ("dark", dark))}


def luminance(hex_colour):
    def channel(c):
        c = int(c, 16) / 255
        return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4
    r, g, b = (channel(hex_colour[i:i + 2]) for i in (1, 3, 5))
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def contrast(a, b):
    hi, lo = sorted((luminance(a), luminance(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


def test_contrast_maths():
    assert round(contrast("#000000", "#ffffff"), 1) == 21.0
    assert round(contrast("#777777", "#ffffff"), 2) == 4.48


def test_both_palettes_reach_aa_contrast():
    found = palettes(PAGE.read_text())
    low = []
    for theme, colours in found.items():
        for bg in ("bg", "surface"):
            for fg in TEXT:
                ratio = contrast(colours[fg], colours[bg])
                if ratio < 4.5:
                    low.append(f"{theme}: --{fg} on --{bg} is {ratio:.2f}")
    assert not low, low
    assert found["light"]["bg"] != found["dark"]["bg"] and found["light"]["ink"] != found["dark"]["ink"]


def test_the_whats_asked_panel_uses_only_checked_theme_colours():
    html = PAGE.read_text()
    css = html[html.index("<style>"):html.index("</style>")]
    rules = re.findall(r"^\s*(\.asked[^{]*)\{([^}]*)\}", css, re.M)
    assert rules and any(sel.strip().startswith(".asked-part h4") for sel, _ in rules), rules
    found = palettes(html)
    for selector, body in rules:
        assert not re.search(r"#[0-9a-fA-F]{3,8}\b|rgba?\(|hsla?\(", body), (selector, body)
        for prop, value in re.findall(r"([a-z-]+)\s*:\s*([^;]+)", body):
            if prop == "color" or prop.startswith(("background", "border")):
                for name in re.findall(r"var\(--([a-z0-9-]+)\)", value):
                    # text colours the contrast test checks, or the surfaces and lines it checks them on
                    assert name in TEXT or name in ("bg", "surface", "line"), (selector, prop, name)
                    assert name in found["light"] and name in found["dark"], (selector, name)
    assert '<section class="dlg-section asked" id="dlg-asked" hidden>' in html
    assert html.index('id="dlg-asked"') < html.index('id="dlg-actions"')
