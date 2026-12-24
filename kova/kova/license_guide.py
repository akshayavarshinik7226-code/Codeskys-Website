"""The guides (project license, connect GitHub): one text each, shown as a page (/help/<name>) and as plain text for AI assistants (/help/<name>.md)."""
from __future__ import annotations

import re
from urllib.parse import quote

WARNING = "Do not share your Team Pass, server request code, secret key, license key or passwords with an AI assistant."
# (id, title, kind, rows). steps: numbered lines. table: the first row is the heading.
LICENSE = [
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


GITHUB = [
    ("connect", "Connect your GitHub account", "steps", [
        "Open **New project** and select the **My repositories** tab.",
        "Select **Connect your GitHub account**.",
        "On GitHub, sign in if required and select **Authorize**. You return to {name}, and the tab shows your GitHub user name."]),
    ("access", "Give access to a private repository", "steps", [
        "Open {install}.",
        "If GitHub asks where to install the app, select your own account.",
        "Under **Repository access**, select **Only select repositories**.",
        "Open **Select repositories** and choose the repository of your project.",
        "Select **Install**, or **Save** if the app is already installed.",
        "Return to the {name} tab in which you started."]),
    ("create", "Create the project", "steps", [
        "Open **New project** and select the **Paste a URL** tab.",
        "Enter the address of your live project and select **Fetch**.",
        "Check the live project and the GitHub repository, then select **Create project**. Reading the project can take up to 2 minutes.",
        "Select **Visit Live Site** to open the project page and share its address."]),
    ("permissions", "Permissions", "table", [
        ("Permission", "Access"),
        ("Repository contents", "Read only, for the repositories you select"),
        ("Repository details", "Read only"),
        ("Changes to code, issues or settings", "None")]),
    ("remove", "Change or remove access", "steps", [
        "On GitHub, open **Settings**, **Applications**, **Installed GitHub Apps**, or go to https://github.com/settings/installations.",
        "Select **Configure** next to the app.",
        "Change the selected repositories, or select **Uninstall**."]),
    ("troubleshooting", "Troubleshooting", "table", [
        ("Issue", "Resolution"),
        ("There is no Fetch button", "Select the **Paste a URL** tab. The box in **My repositories** only searches your repositories."),
        ("The repository cannot be opened", "Give access to this repository as described above, then select **Create project** again."),
        ("GitHub shows its home page", "Open https://github.com/settings/installations and select **Configure** next to the app."),
        ("The repository belongs to another account", "Connect the GitHub account that owns the repository."),
        ("The live project is not recognised", "Open the live project in a browser, wait until it has loaded, then select **Fetch** again."),
        ("The project needs a license", "Issue the license first: {base}/help/license.")]),
]
# address: (title, lead, sections, short steps for the first message to an assistant)
GUIDES = {
    "license": ("Project license", "Issue a license key for a live project and activate it on your hosting platform.", LICENSE,
                "get my project license", "1) log in at {base}/license 2) enter live project and GitHub repository, Initialize project 3) add the variables TEAM_PASS, SERVER_CODE (Task 13) and "
                "SECRET_KEY (8 characters I create) 4) Save and connect, wait, copy the key 5) on my hosting platform add PROJECT_LICENSE_KEY with the key and deploy again."),
    "github": ("Connect GitHub", "Connect your GitHub account, give read-only access to one repository and create your project.", GITHUB,
               "connect GitHub and create my project", "1) New project, My repositories, Connect your GitHub account, Authorize 2) open {install}, Only select repositories, choose my repository, Install or Save "
               "3) New project, Paste a URL, enter my live project, Fetch 4) Create project."),
}


def _html(text: str) -> str:
    text = text.replace("&", "&amp;").replace("<", "&lt;")
    text = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", text)
    text = re.sub(r"(https?://[^\s,]+[^\s,.])", r'<a href="\1" target="_blank" rel="noopener">\1</a>', text)
    return re.sub(r"`(.+?)`", r"<code>\1</code>", text)


def _fill(sections, values):
    f = lambda t: t.format(**values)  # noqa: E731
    return [(i, n, kind, [tuple(map(f, r)) if kind == "table" else f(r) for r in rows]) for i, n, kind, rows in sections]


def markdown(key: str, values: dict) -> str:
    title, lead, sections, _, _ = GUIDES[key]
    out = [f"# {title}", "", lead, "", f"Important: {WARNING}", ""]
    for _, name, kind, rows in _fill(sections, values):
        out += [f"## {name}", ""]
        if kind == "table":
            out += ["| " + " | ".join(rows[0]) + " |", "|---|---|", *("| " + " | ".join(r) + " |" for r in rows[1:])]
        else:
            out += [(f"{i}. " if kind == "steps" else "- ") + t for i, t in enumerate(rows, 1)]
        out.append("")
    return "\n".join(out)


def prompt(key: str, values: dict) -> str:
    """Opens in the assistant. It holds the main steps too, for an assistant that cannot open the link."""
    _, _, _, aim, short = GUIDES[key]
    return (f"Guide me one step at a time to {aim}, and wait for my result after each step. Read the full guide: {values['base']}/help/{key}.md In short: "
            + short.format(**values) + " Never ask me for my codes, keys or passwords.")


def view(key: str, values: dict) -> dict:
    title, lead, sections, _, _ = GUIDES[key]
    q = quote(prompt(key, values), safe="")
    shown = [(i, n, kind, [tuple(map(_html, r)) if kind == "table" else _html(r) for r in rows]) for i, n, kind, rows in _fill(sections, values)]
    return {"key": key, "title": title, "lead": lead, "warning": WARNING, "ask_chatgpt": "https://chatgpt.com/?q=" + q, "ask_claude": "https://claude.ai/new?q=" + q,
            "canonical": f"{values['base']}/help/{key}", "sections": shown, "guides": [(k, g[0]) for k, g in GUIDES.items()]}
