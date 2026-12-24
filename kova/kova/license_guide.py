"""The license guide: one text, shown as a page (/help/license) and as plain text for AI assistants (/help/license.md)."""
from __future__ import annotations

import re
from urllib.parse import quote

TITLE = "How to get your project license"
LEAD = "The complete guide, from your live project to the active license. An AI assistant can read this page and take you through it step by step."
WARNING = "Never paste your Team Pass, server request code, secret key or license key into an AI chat."
SECTIONS = [
    ("Before you start", [
        "Your project is live on a hosting platform and its code is on GitHub.",
        "You have your Team Pass, and the server request code from Task 13.",
        "Your live project has contacted its server at least once in the last days. Opening it once is enough."]),
    ("Get the license key", [
        "Log in at {base}/license, or open **License** in the main menu.",
        "Enter your live project and your GitHub repository, then choose **Initialize project**. This takes about 30 seconds. A project on a free hosting platform may be asleep; then it takes a few minutes.",
        "When the page shows **Project detected**, choose **Add variable** three times: `TEAM_PASS` is your Team Pass, `SERVER_CODE` is your Task 13 server request code, and `SECRET_KEY` is 8 letters or numbers that you create yourself. Do not use a password. Keep the secret key safe: it replaces a lost license key.",
        "Choose **Save and connect**. Green means the connection is successful. Yellow names the variable to correct.",
        "Keep the page open while the server connection runs. It takes 1 to 2 minutes.",
        "Copy your license key. It looks like `lk-xxxx-xxxx-xxxx` and is shown only once."]),
    ("Activate it on your hosting platform", [
        "Open your project on your hosting platform and find its environment variables. On Render this is **Environment**, on Railway **Variables**, on Vercel and Netlify it is in the project settings under **Environment variables**.",
        "Add a variable with the name `PROJECT_LICENSE_KEY` and your license key as the value.",
        "Save, and deploy the project again. The project activates the license by itself when it starts.",
        "Open your live project. The license notice at the top is gone. On the license page, **Check my license** shows the same result."]),
    ("If something does not work", [
        "**Project not detected:** open your live project once in the browser, wait until it loads, then try again. Check that the address is correct.",
        "**Connection rejected:** correct the variable named in the message. After 5 wrong attempts, wait 30 minutes.",
        "**Your live project did not answer:** open it in the browser, then choose **Save and connect** again.",
        "**License notice still visible:** check that the name is exactly `PROJECT_LICENSE_KEY`, that there is no space before or after the key, and that the project was deployed again.",
        "**Lost license key:** on the license page choose **I lost my key** and enter your live project and your secret key.",
        "**Second project:** use the same license key. One key works for up to 5 projects; connect each one on the license page."]),
]


def _html(text: str) -> str:
    text = text.replace("&", "&amp;").replace("<", "&lt;")
    text = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", text)
    return re.sub(r"`(.+?)`", r"<code>\1</code>", text)


def markdown(base: str) -> str:
    out = [f"# {TITLE}", "", LEAD, "", f"Important: {WARNING}", ""]
    for name, lines in SECTIONS:
        numbered = name.startswith(("Get", "Activate"))
        out += [f"## {name}", "", *(f"{i}. {x}" if numbered else f"- {x}" for i, x in enumerate((t.format(base=base) for t in lines), 1)), ""]
    return "\n".join(out)


def prompt(base: str) -> str:
    """Opens in the assistant. It holds the main steps too, for an assistant that cannot open the link."""
    return (f"Guide me one step at a time to get my project license, and wait for my result after each step. Read the full guide: {base}/help/license.md "
            f"In short: 1) log in at {base}/license 2) enter live project and GitHub repository, Initialize project 3) add the variables TEAM_PASS, SERVER_CODE (Task 13) and "
            "SECRET_KEY (8 characters I create) 4) Save and connect, wait, copy the key 5) on my hosting platform add PROJECT_LICENSE_KEY with the key and deploy again. "
            "Never ask me for my codes or keys.")


def view(base: str) -> dict:
    q = quote(prompt(base), safe="")
    return {"title": TITLE, "lead": LEAD, "warning": WARNING, "ask_chatgpt": "https://chatgpt.com/?q=" + q, "ask_claude": "https://claude.ai/new?q=" + q,
            "canonical": base + "/help/license", "sections": [(n, n.startswith(("Get", "Activate")), [_html(t.format(base=base)) for t in lines]) for n, lines in SECTIONS]}
