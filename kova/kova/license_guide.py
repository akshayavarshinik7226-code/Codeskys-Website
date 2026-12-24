"""The license guide: one text, shown as a page (/help/license) and as plain text for AI assistants (/help/license.md)."""
from __future__ import annotations

import re
from urllib.parse import quote

TITLE = "Project license"
LEAD = "Issue a license key for a live project and activate it on your hosting platform."
WARNING = "Do not share your Team Pass, server request code, secret key or license key with an AI assistant."
# (id, title, kind, rows). steps: numbered lines. table: the first row is the heading.
SECTIONS = [
    ("requirements", "Requirements", "list", [
        "A live project on any hosting platform, with its source code on GitHub.",
        "Your Team Pass, and the server request code from Task 13.",
        "The live project has contacted its server within the last 3 days. Opening the project once is sufficient."]),
    ("issue", "Issue a license key", "steps", [
        "Sign in and open **License** in the main menu, or go to {base}/license.",
        "Enter the live project and the GitHub repository, then select **Initialize project**. A project on a free hosting plan may need a few minutes to start.",
        "Select **Add variable** and add each variable listed below.",
        "Select **Save and connect**. If a value does not match, the message names the variable to correct.",
        "Keep the page open until the server connection is complete, then copy the license key. The key has the format `lk-xxxx-xxxx-xxxx` and is shown once."]),
    ("variables", "Variables", "table", [
        ("Variable", "Value"),
        ("`TEAM_PASS`", "The Team Pass issued for your project."),
        ("`SERVER_CODE`", "The server request code from Task 13."),
        ("`SECRET_KEY`", "8 letters or numbers of your choice. Do not use a password. It is required to replace a lost license key.")]),
    ("activate", "Activate the license", "steps", [
        "Open the project on your hosting platform and go to its environment variables.",
        "Add `PROJECT_LICENSE_KEY` with the license key as its value.",
        "Save and redeploy the project. The license is activated when the project starts, and the license notice is removed."]),
    ("platforms", "Environment variables by platform", "table", [
        ("Platform", "Location"),
        ("Render", "Service, Environment"),
        ("Railway", "Service, Variables"),
        ("Vercel", "Project settings, Environment Variables"),
        ("Netlify", "Project configuration, Environment variables"),
        ("Other platforms", "Project or service settings, environment variables")]),
    ("troubleshooting", "Troubleshooting", "table", [
        ("Issue", "Resolution"),
        ("Project validation incomplete", "Open the live project in a browser, wait until it has loaded, confirm the address and initialize it again."),
        ("Connection rejected", "Correct the variable named in the message. After 5 incorrect attempts, entry is locked for 30 minutes."),
        ("Live project did not answer", "Open the live project in a browser, then select **Save and connect** again."),
        ("License notice still displayed", "Confirm that the variable name is `PROJECT_LICENSE_KEY`, that the value has no spaces, and that the project was redeployed."),
        ("License key lost", "On the license page, select **I lost my key** and enter the live project and the secret key."),
        ("Second project", "Use the same license key. One key covers up to 5 projects; each project is connected on the license page.")]),
]


def _html(text: str) -> str:
    text = text.replace("&", "&amp;").replace("<", "&lt;")
    text = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", text)
    return re.sub(r"`(.+?)`", r"<code>\1</code>", text)


def markdown(base: str) -> str:
    out = [f"# {TITLE}", "", LEAD, "", f"Important: {WARNING}", ""]
    for _, name, kind, rows in SECTIONS:
        out += [f"## {name}", ""]
        if kind == "table":
            out += ["| " + " | ".join(rows[0]) + " |", "|---|---|", *("| " + " | ".join(r) + " |" for r in rows[1:])]
        else:
            out += [(f"{i}. " if kind == "steps" else "- ") + t.format(base=base) for i, t in enumerate(rows, 1)]
        out.append("")
    return "\n".join(out)


def prompt(base: str) -> str:
    """Opens in the assistant. It holds the main steps too, for an assistant that cannot open the link."""
    return (f"Guide me one step at a time to get my project license, and wait for my result after each step. Read the full guide: {base}/help/license.md "
            f"In short: 1) log in at {base}/license 2) enter live project and GitHub repository, Initialize project 3) add the variables TEAM_PASS, SERVER_CODE (Task 13) and "
            "SECRET_KEY (8 characters I create) 4) Save and connect, wait, copy the key 5) on my hosting platform add PROJECT_LICENSE_KEY with the key and deploy again. "
            "Never ask me for my codes or keys.")


def view(base: str) -> dict:
    q = quote(prompt(base), safe="")
    sections = [(i, n, kind, [tuple(map(_html, x)) if kind == "table" else _html(x.format(base=base)) for x in rows]) for i, n, kind, rows in SECTIONS]
    return {"title": TITLE, "lead": LEAD, "warning": WARNING, "ask_chatgpt": "https://chatgpt.com/?q=" + q, "ask_claude": "https://claude.ai/new?q=" + q,
            "canonical": base + "/help/license", "sections": sections}
