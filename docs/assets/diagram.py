#!/usr/bin/env python3
"""Draw the README diagram in GitHub's light and dark themes.

    python3 docs/assets/diagram.py      → docs/assets/factory-flow-light.svg, factory-flow-dark.svg
"""

from html import escape
from pathlib import Path

OUT = Path(__file__).resolve().parent

THEMES = {
    "light": dict(bg="#ffffff", ink="#1f2328", muted="#59636e", line="#d0d7de", card="#f6f8fa",
                  agent="#eef0ff", agent_s="#6366f1", script="#ffffff", script_s="#8c959f",
                  teal="#0f766e", teal_bg="#e7f6f3", violet="#7c3aed", violet_bg="#f3edff",
                  amber="#b45309", amber_bg="#fff4e3", red="#cf222e", green="#1a7f37", green_bg="#e8f6ec",
                  queue="#f0f1f3"),
    "dark": dict(bg="#0d1117", ink="#e6edf3", muted="#9198a1", line="#30363d", card="#161b22",
                 agent="#1c1d3f", agent_s="#818cf8", script="#0d1117", script_s="#6e7681",
                 teal="#2dd4bf", teal_bg="#0c2a27", violet="#a78bfa", violet_bg="#21183a",
                 amber="#f5a524", amber_bg="#2b1d07", red="#ff7b72", green="#3fb950", green_bg="#0f2a18",
                 queue="#1b2029"),
}

W, H = 1200, 560
STAGE_Y, STAGE_H, STAGE_W, STEP, X0 = 96, 64, 96, 111, 300
STAGES = [  # title, subtitle, kind
    ("Intake", "Opus · triage", "agent"),
    ("Route", "picks reviewers", "script"),
    ("Spec", "spec + Gherkin", "agent"),
    ("Build", "commits · PR", "agent"),
    ("Gate", "checks · QA", "script"),
    ("Review", "parallel lenses", "agent"),
    ("Approve", "or escalate", "agent"),
    ("Ship", "merge | ready", "script"),
]
SOURCES = [
    ("GitHub issues", "gh:12", "label it factory"),
    ("Jira", "jira:KG-123", "Atlassian MCP · courier"),
    ("Local inbox", "local:slug", "chat · web form · Kiro spec"),
    ("Your script", "cmd:ref", "Linear, Trello, Slack…"),
]
TOOLS = [  # name, line 1, line 2, colour
    ("agenticOS", "team memory & lessons", "context.md for every agent", "violet"),
    ("graphskill", "code knowledge graph", "repo map · callers · index", "teal"),
    ("qa-review", "deterministic QA", "gate verdict · review packet", "amber"),
]


def sx(i):
    return X0 + STEP * i


def cx(i):
    return sx(i) + STAGE_W / 2


def svg(t):
    o = []
    a = o.append
    a(f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W} {H}" width="{W}" height="{H}" '
      f'font-family="-apple-system, BlinkMacSystemFont, \'Segoe UI\', Helvetica, Arial, sans-serif" '
      f'role="img" aria-label="agent-factory: tasks from GitHub, Jira, a local inbox or a script flow through '
      f'intake, route, spec, build, gate, review, approve and ship, built on agenticOS, graphskill and qa-review, '
      f'on Claude Code or Kiro">')
    a("<defs>")
    for name, col in (("ink", t["muted"]), ("red", t["red"]), ("violet", t["violet"]), ("green", t["green"]),
                      ("teal", t["teal"]), ("amber", t["amber"])):
        a(f'<marker id="a-{name}" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" '
          f'orient="auto-start-reverse"><path d="M0,0 L10,5 L0,10 z" fill="{col}"/></marker>')
    a("</defs>")
    a(f'<rect width="{W}" height="{H}" rx="16" fill="{t["bg"]}"/>')

    def label(x, y, text, anchor="start"):
        a(f'<text x="{x}" y="{y}" font-size="11" font-weight="600" letter-spacing="1.4" fill="{t["muted"]}" '
          f'text-anchor="{anchor}">{text}</text>')

    def text(x, y, s, size=12, fill=None, weight=400, anchor="start", mono=False, italic=False):
        fam = ' font-family="ui-monospace, SFMono-Regular, Menlo, Consolas, monospace"' if mono else ""
        st = ' font-style="italic"' if italic else ""
        a(f'<text x="{x}" y="{y}" font-size="{size}" font-weight="{weight}" fill="{fill or t["ink"]}" '
          f'text-anchor="{anchor}"{fam}{st}>{escape(s)}</text>')

    def arrow(d, col="ink", dash=None, width=1.6):
        stroke = t["muted"] if col == "ink" else t[col]
        da = f' stroke-dasharray="{dash}"' if dash else ""
        a(f'<path d="{d}" fill="none" stroke="{stroke}" stroke-width="{width}"{da} marker-end="url(#a-{col})"/>')

    # ---- section labels + legend
    label(24, 36, "TASKS")
    label(X0, 36, "PIPELINE")
    a(f'<rect x="1010" y="25" width="16" height="12" rx="3" fill="{t["agent"]}" stroke="{t["agent_s"]}" stroke-width="1.5"/>')
    text(1032, 35, "agent", 11.5, t["muted"])
    a(f'<rect x="1090" y="25" width="16" height="12" rx="3" fill="{t["script"]}" stroke="{t["script_s"]}" '
      f'stroke-width="1.5" stroke-dasharray="3 2"/>')
    text(1112, 35, "script", 11.5, t["muted"])

    # ---- sources → one queue
    for k, (title, key, sub) in enumerate(SOURCES):
        y = 56 + k * 92
        a(f'<rect x="24" y="{y}" width="200" height="78" rx="10" fill="{t["card"]}" stroke="{t["line"]}"/>')
        text(40, y + 26, title, 14, weight=600)
        text(40, y + 46, key, 12, t["agent_s"], mono=True)
        text(40, y + 64, sub, 11.5, t["muted"])
        arrow(f"M224,{y + 39} L242,{y + 39}")
    a(f'<rect x="244" y="56" width="34" height="354" rx="10" fill="{t["queue"]}" stroke="{t["line"]}"/>')
    a(f'<text transform="translate(266,233) rotate(-90)" font-size="11" font-weight="600" letter-spacing="2" '
      f'fill="{t["muted"]}" text-anchor="middle">ONE QUEUE</text>')
    arrow(f"M278,{STAGE_Y + 32} L{X0 - 2},{STAGE_Y + 32}")

    # ---- stages
    for i, (title, sub, kind) in enumerate(STAGES):
        x = sx(i)
        if kind == "agent":
            a(f'<rect x="{x}" y="{STAGE_Y}" width="{STAGE_W}" height="{STAGE_H}" rx="10" fill="{t["agent"]}" '
              f'stroke="{t["agent_s"]}" stroke-width="1.5"/>')
        else:
            a(f'<rect x="{x}" y="{STAGE_Y}" width="{STAGE_W}" height="{STAGE_H}" rx="10" fill="{t["script"]}" '
              f'stroke="{t["script_s"]}" stroke-width="1.5" stroke-dasharray="5 3"/>')
        text(x + STAGE_W / 2, STAGE_Y + 27, title, 14, weight=600, anchor="middle")
        text(x + STAGE_W / 2, STAGE_Y + 46, sub, 11, t["muted"], anchor="middle")
        if i < len(STAGES) - 1:
            arrow(f"M{x + STAGE_W + 1},{STAGE_Y + 32} L{sx(i + 1) - 2},{STAGE_Y + 32}")

    # ---- loops back to Build
    b = cx(3)
    arrow(f"M{cx(4)},{STAGE_Y} L{cx(4)},74 L{b + 10},74 L{b + 10},{STAGE_Y - 2}", "red")
    text((cx(4) + b) / 2 + 5, 68, "FAIL → next round", 11, t["red"], 600, "middle")
    arrow(f"M{cx(5)},{STAGE_Y} L{cx(5)},52 L{b - 10},52 L{b - 10},{STAGE_Y - 2}", "red")
    text((cx(5) + b) / 2, 46, "CHANGES → next round", 11, t["red"], 600, "middle")

    # ---- side notes
    text(sx(1) + 4, 186, "↳ intake may ask or reject", 11, t["muted"], italic=True)
    text(sx(6) + 4, 186, "↳ or a human decides", 11, t["muted"], italic=True)

    # ---- ship → PR → learn
    s = cx(7)
    arrow(f"M{s},{STAGE_Y + STAGE_H} L{s},206")
    a(f'<rect x="1010" y="208" width="166" height="50" rx="10" fill="{t["green_bg"]}" stroke="{t["green"]}" stroke-width="1.5"/>')
    text(1093, 230, "Pull request", 14, t["green"], 700, "middle")
    text(1093, 247, "linked to its task", 11, t["muted"], anchor="middle")
    arrow(f"M{1093},258 L{1093},290")
    a(f'<rect x="1010" y="292" width="166" height="62" rx="10" fill="{t["agent"]}" stroke="{t["agent_s"]}" stroke-width="1.5"/>')
    text(1093, 318, "Learn", 14, weight=600, anchor="middle")
    text(1093, 337, "retro → lessons", 11, t["muted"], anchor="middle")

    # ---- team tools
    tool_x = [300, 536, 772]
    for (name, l1, l2, col), x in zip(TOOLS, tool_x):
        a(f'<rect x="{x}" y="290" width="218" height="100" rx="10" fill="{t[col + "_bg"]}" stroke="{t[col]}" stroke-opacity="0.55"/>')
        a(f'<rect x="{x}" y="290" width="5" height="100" rx="2.5" fill="{t[col]}"/>')
        text(x + 20, 318, name, 15, t[col], 700)
        text(x + 20, 340, l1, 12, t["ink"])
        text(x + 20, 360, l2, 11.5, t["muted"])
    # connectors: each tool feeds the stages that use it
    arrow(f"M440,290 L{cx(0) + 22},{STAGE_Y + STAGE_H + 2}", "violet", "4 3", 1.4)  # agenticOS → Intake (context)
    arrow(f"M600,290 L{cx(2) + 18},{STAGE_Y + STAGE_H + 2}", "teal", "4 3", 1.4)   # graphskill → Spec
    arrow(f"M690,290 L{cx(3)},{STAGE_Y + STAGE_H + 2}", "teal", "4 3", 1.4)        # graphskill → Build
    arrow(f"M836,290 L{cx(4)},{STAGE_Y + STAGE_H + 2}", "amber", "4 3", 1.4)       # qa-review → Gate
    arrow(f"M930,290 L{cx(5)},{STAGE_Y + STAGE_H + 2}", "amber", "4 3", 1.4)       # qa-review → Review
    label(X0, 278, "TEAM TOOLS")
    # lessons flow back into agenticOS
    arrow(f"M1093,354 L1093,428 L409,428 L409,392", "violet", None, 1.6)
    text(751, 421, "lessons flow back into every next job", 11.5, t["violet"], 600, "middle")

    # ---- runtimes
    label(24, 478, "RUNS ON")
    pills = [("Claude Code", "/factory run · subagents"), ("Kiro", "factory/bin/run --runtime kiro"),
             ("Headless", "cron · CI · either runtime"), ("Web view", "board · queue · New task")]
    need = [44 + len(n) * 8.4 + 12 + len(sub) * 6.2 for n, sub in pills]
    gap = 16
    extra = (W - 48 - gap * (len(pills) - 1) - sum(need)) / len(pills)
    px = 24
    for (name, sub), w in zip(pills, need):
        w += extra
        a(f'<rect x="{px:.0f}" y="490" width="{w:.0f}" height="46" rx="23" fill="{t["card"]}" stroke="{t["line"]}"/>')
        text(round(px + 22), 518, name, 13.5, weight=600)
        text(round(px + 22 + len(name) * 8.4 + 12), 518, sub, 11.5, t["muted"])
        px += w + gap
    a("</svg>")
    return "\n".join(o) + "\n"


if __name__ == "__main__":
    for name, theme in THEMES.items():
        (OUT / f"factory-flow-{name}.svg").write_text(svg(theme))
        print(OUT / f"factory-flow-{name}.svg")
