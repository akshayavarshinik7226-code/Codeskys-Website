"""Documentation hosting: Markdown, text and notebooks turned into a small static website.

Used only when the person who uploaded a documentation-only project chooses "Publish as
documentation" and confirms the documents may be public (``readiness`` never does it by itself).

Safety: the renderer escapes every character of the source first and only then adds the few
tags it knows (headings, lists, code, links...). Raw HTML in a Markdown file is shown as text,
never passed through, so a document cannot inject a script. Links keep only http(s), mailto,
in-page and relative targets. Notebook outputs are text or PNG/JPEG images; HTML and JavaScript
outputs are left out and nothing in a notebook is executed. Every generated page also carries a
Content-Security-Policy that allows no scripts at all.
"""
from __future__ import annotations

import csv
import html
import io
import json
import posixpath
import re
import zipfile

DATA = (".csv", ".tsv", ".json")
RENDERED = (".md", ".markdown", ".mdown", ".txt", ".ipynb") + DATA
MAX_TABLE_ROWS = 500
LINKED = (".pdf", ".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg")
MAX_RENDER_BYTES = 2 * 1024 * 1024        # per document
MAX_TOTAL_BYTES = 40 * 1024 * 1024        # everything copied into the site
MAX_DOCS = 200

CSP = "default-src 'none'; style-src 'unsafe-inline'; img-src 'self' data:; base-uri 'none'; form-action 'none'"
_STYLE = ("body{font:16px/1.65 system-ui,-apple-system,Segoe UI,sans-serif;max-width:880px;margin:0 auto;"
          "padding:24px 16px;color:#1d2330;background:#fff}a{color:#2456d6}pre{background:#f4f6fa;padding:12px;"
          "overflow:auto;border-radius:6px}code{font:14px ui-monospace,Consolas,monospace}"
          "table{border-collapse:collapse;display:block;overflow:auto}td,th{border:1px solid #ccd;padding:4px 8px}"
          "blockquote{border-left:4px solid #ccd;margin:0;padding:0 14px;color:#555}img{max-width:100%}"
          "nav{font-size:14px;margin-bottom:18px}.out{background:#fbfbf4}.cell{margin:14px 0}"
          "@media(prefers-color-scheme:dark){body{background:#11151c;color:#dde3ee}pre{background:#1b212b}"
          ".out{background:#1a1d16}a{color:#7aa5ff}td,th{border-color:#334}}")

_SAFE_URL = re.compile(r"^(?:https?://|mailto:|#|(?![a-zA-Z][a-zA-Z0-9+.-]*:)[^\s]*$)")
_INLINE_CODE = re.compile(r"`([^`]+)`")
_IMAGE = re.compile(r"!\[([^\]]*)\]\(([^)\s]+)(?:\s+&quot;[^)]*&quot;)?\)")
_LINK = re.compile(r"\[([^\]]+)\]\(([^)\s]+)(?:\s+&quot;[^)]*&quot;)?\)")
_BOLD = re.compile(r"(\*\*|__)(?=\S)(.+?)(?<=\S)\1")
_ITALIC = re.compile(r"(?<![\w*])([*_])(?=\S)(.+?)(?<=\S)\1(?![\w*])")
_HEADING = re.compile(r"^(#{1,6})\s+(.*?)\s*#*\s*$")
_ULIST = re.compile(r"^\s*[-*+]\s+(.*)$")
_OLIST = re.compile(r"^\s*\d{1,9}[.)]\s+(.*)$")
_HR = re.compile(r"^\s*(?:[-*_]\s*){3,}$")
_TABLE_SEP = re.compile(r"^\s*\|?\s*:?-{2,}:?\s*(?:\|\s*:?-{2,}:?\s*)*\|?\s*$")


def _url(raw: str, links: dict) -> str | None:
    """A safe href for an (already escaped) Markdown link target, or None to drop the link."""
    target = html.unescape(raw).strip()
    if not _SAFE_URL.match(target) or target.lower().startswith(("javascript", "data", "vbscript")):
        return None
    path, sep, frag = target.partition("#")
    if path in links:               # another document of this project: point at its rendered page
        target = links[path] + (sep + frag if sep else "")
    return html.escape(target, quote=True)


def _inline(text: str, links: dict) -> str:
    """Inline Markdown on one line of source. Everything is escaped first."""
    text = html.escape(text, quote=True)
    codes = []

    def keep(m):
        codes.append(f"<code>{m.group(1)}</code>")
        return f"\x00{len(codes) - 1}\x00"
    text = _INLINE_CODE.sub(keep, text)

    def image(m):
        href = _url(m.group(2), links)
        alt = m.group(1) or "image"
        return f'<a href="{href}">[{alt}]</a>' if href else alt
    text = _IMAGE.sub(image, text)

    def link(m):
        href = _url(m.group(2), links)
        return f'<a href="{href}" rel="noopener noreferrer">{m.group(1)}</a>' if href else m.group(1)
    text = _LINK.sub(link, text)
    text = _BOLD.sub(r"<strong>\2</strong>", text)
    text = _ITALIC.sub(r"<em>\2</em>", text)
    return re.sub(r"\x00(\d+)\x00", lambda m: codes[int(m.group(1))], text)


def _cells(line: str) -> list:
    return [c.strip() for c in line.strip().strip("|").split("|")]


def markdown_to_html(source: str, links: dict | None = None) -> str:
    """A safe HTML fragment for a Markdown document (CommonMark's common subset)."""
    links = links or {}
    lines = source.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    out, para, i = [], [], 0

    def flush():
        if para:
            out.append("<p>" + " ".join(_inline(p.strip(), links) for p in para) + "</p>")
            para.clear()
    while i < len(lines):
        line = lines[i]
        fence = re.match(r"^\s*(```|~~~)", line)
        if fence:
            flush()
            body, i = [], i + 1
            while i < len(lines) and not lines[i].lstrip().startswith(fence.group(1)):
                body.append(lines[i])
                i += 1
            out.append("<pre><code>" + html.escape("\n".join(body)) + "</code></pre>")
            i += 1
            continue
        if not line.strip():
            flush()
            i += 1
            continue
        heading = _HEADING.match(line)
        if heading:
            flush()
            level = len(heading.group(1))
            out.append(f"<h{level}>{_inline(heading.group(2), links)}</h{level}>")
            i += 1
            continue
        if _HR.match(line) and not para:
            out.append("<hr>")
            i += 1
            continue
        if "|" in line and i + 1 < len(lines) and _TABLE_SEP.match(lines[i + 1]):
            flush()
            head = "".join(f"<th>{_inline(c, links)}</th>" for c in _cells(line))
            rows, i = [], i + 2
            while i < len(lines) and "|" in lines[i] and lines[i].strip():
                rows.append("<tr>" + "".join(f"<td>{_inline(c, links)}</td>" for c in _cells(lines[i])) + "</tr>")
                i += 1
            out.append(f"<table><thead><tr>{head}</tr></thead><tbody>{''.join(rows)}</tbody></table>")
            continue
        if line.startswith(">"):
            flush()
            quote = []
            while i < len(lines) and lines[i].startswith(">"):
                quote.append(lines[i][1:].removeprefix(" "))
                i += 1
            out.append("<blockquote>" + markdown_to_html("\n".join(quote), links) + "</blockquote>")
            continue
        for pattern, tag in ((_ULIST, "ul"), (_OLIST, "ol")):
            if pattern.match(line):
                flush()
                items = []
                while i < len(lines) and pattern.match(lines[i]):
                    items.append("<li>" + _inline(pattern.match(lines[i]).group(1), links) + "</li>")
                    i += 1
                out.append(f"<{tag}>{''.join(items)}</{tag}>")
                break
        else:
            if line.startswith("    ") and not para:
                body = []
                while i < len(lines) and (lines[i].startswith("    ") or not lines[i].strip()):
                    body.append(lines[i][4:])
                    i += 1
                out.append("<pre><code>" + html.escape("\n".join(body).rstrip("\n")) + "</code></pre>")
                continue
            para.append(line)
            i += 1
    flush()
    return "\n".join(out)


def _text(value) -> str:
    return "".join(value) if isinstance(value, list) else str(value or "")


def notebook_to_html(raw: str, links: dict | None = None) -> str:
    """Markdown cells, code cells and their saved text/image outputs. Nothing is executed."""
    try:
        nb = json.loads(raw)
    except ValueError:
        return "<p><em>This notebook could not be read (invalid JSON).</em></p>"
    out = []
    for cell in (nb.get("cells") or [])[:2000] if isinstance(nb, dict) else []:
        if not isinstance(cell, dict):
            continue
        source = _text(cell.get("source"))
        if cell.get("cell_type") == "markdown":
            out.append('<div class="cell">' + markdown_to_html(source, links) + "</div>")
            continue
        if cell.get("cell_type") != "code":
            continue
        out.append('<div class="cell"><pre><code>' + html.escape(source) + "</code></pre>")
        for o in cell.get("outputs") or []:
            if not isinstance(o, dict):
                continue
            data = o.get("data") or {}
            if o.get("output_type") == "stream":
                out.append('<pre class="out">' + html.escape(_text(o.get("text"))[:100_000]) + "</pre>")
            elif o.get("output_type") == "error":
                out.append('<pre class="out">' + html.escape(f"{o.get('ename')}: {o.get('evalue')}"[:2000]) + "</pre>")
            elif isinstance(data, dict):
                for mime in ("image/png", "image/jpeg"):
                    b64 = re.sub(r"\s", "", _text(data.get(mime)))
                    if b64 and len(b64) < 4_000_000 and re.fullmatch(r"[A-Za-z0-9+/=]+", b64):
                        out.append(f'<img alt="output" src="data:{mime};base64,{b64}">')
                        break
                else:
                    if "text/plain" in data:
                        out.append('<pre class="out">' + html.escape(_text(data["text/plain"])[:100_000]) + "</pre>")
        out.append("</div>")
    return "\n".join(out) or "<p><em>This notebook has no cells.</em></p>"


def page(title: str, body: str, nav: str = "") -> str:
    return ('<!doctype html><html lang="en"><head><meta charset="utf-8">'
            f'<meta http-equiv="Content-Security-Policy" content="{CSP}">'
            '<meta name="viewport" content="width=device-width,initial-scale=1">'
            f"<title>{html.escape(title)}</title><style>{_STYLE}</style></head><body>"
            f"{nav}{body}</body></html>")


def _page_name(path: str) -> str:
    # Data keeps its extension in the name: sales.csv and sales.md are two pages.
    base = path if path.lower().endswith(DATA) else path.rsplit(".", 1)[0]
    stem = re.sub(r"[^A-Za-z0-9._-]+", "-", base).strip("-") or "document"
    return f"docs/{stem}.html"


def table_to_html(raw: str, delimiter: str = ",") -> str:
    """A CSV/TSV file as an escaped table: the first MAX_TABLE_ROWS rows and how many there are."""
    rows = list(csv.reader(io.StringIO(raw), delimiter=delimiter))
    if not rows:
        return "<p><em>This file is empty.</em></p>"
    head, body = rows[0], rows[1:]
    cells = lambda r, tag: "".join(f"<{tag}>{html.escape(c)}</{tag}>" for c in r)
    note = (f"<p>{len(body):,} row{'s' if len(body) != 1 else ''}, {len(head)} column{'s' if len(head) != 1 else ''}"
            + (f"; the first {MAX_TABLE_ROWS:,} are shown" if len(body) > MAX_TABLE_ROWS else "") + ".</p>")
    return (note + '<div style="overflow-x:auto"><table><thead><tr>' + cells(head, "th") + "</tr></thead><tbody>"
            + "".join("<tr>" + cells(r, "td") + "</tr>" for r in body[:MAX_TABLE_ROWS]) + "</tbody></table></div>")


def _render(path: str, raw: str, links: dict) -> str:
    lower = path.lower()
    if lower.endswith((".csv", ".tsv")):
        return table_to_html(raw, "\t" if lower.endswith(".tsv") else ",")
    if lower.endswith(".json"):
        try:
            raw = json.dumps(json.loads(raw), indent=2, ensure_ascii=False)
        except ValueError:
            pass
        return "<pre>" + html.escape(raw) + "</pre>"
    if lower.endswith(".ipynb"):
        return notebook_to_html(raw, links)
    if lower.endswith(".txt"):
        return "<pre>" + html.escape(raw) + "</pre>"
    return markdown_to_html(raw, links)


def build(files: dict, title: str) -> dict:
    """The documentation site for ``files`` ({path: bytes}): ``{"site": {published path: bytes}, ...}``.

    Rendered: Markdown, text, notebooks and data (CSV/TSV as tables, JSON as text). Copied as they are and
    linked: PDFs and images.
    Everything else (Word, slides, data...) is listed in ``skipped`` and not published."""
    docs = sorted(p for p in files if p.lower().endswith(RENDERED))[:MAX_DOCS]
    copied = sorted(p for p in files if p.lower().endswith(LINKED))[:MAX_DOCS]
    site, total, entries = {}, 0, []
    from_docs = {p: posixpath.basename(_page_name(p)) for p in docs}     # links between documents
    from_root = {p: _page_name(p) for p in docs}                         # links on the index page
    for path in copied:
        data = files[path]
        if total + len(data) > MAX_TOTAL_BYTES:
            break
        total += len(data)
        site["files/" + path] = data
        from_docs[path], from_root[path] = "../files/" + path, "files/" + path
    copied = [p for p in copied if "files/" + p in site]
    texts = {p: files[p][:MAX_RENDER_BYTES].decode("utf-8", errors="replace") for p in docs}
    for path in docs:
        nav = '<nav><a href="../index.html">&larr; All documents</a></nav>'
        body = f"<h1>{html.escape(path)}</h1>" + _render(path, texts[path], from_docs)
        site[_page_name(path)] = page(path, body, nav).encode()
        entries.append((path, _page_name(path)))
    entries += [(p, "files/" + p) for p in copied]
    readme = next((p for p in docs if posixpath.basename(p).lower().startswith("readme")), None)
    lead = docs[0] if len(docs) == 1 else readme
    listing = "".join(f'<li><a href="{html.escape(href, quote=True)}">{html.escape(name)}</a></li>'
                      for name, href in entries)
    body = (f"<h1>{html.escape(title)}</h1><p>Project documentation published with Codeskys "
            "documentation hosting. This project contains documents and data only, no application.</p>")
    if entries:
        body += f"<h2>Documents</h2><ul>{listing}</ul>"
    if lead:
        body += "<hr>" + _render(lead, texts[lead], from_root)
    site["index.html"] = page(title, body).encode()
    return {"site": site, "rendered": docs, "copied": copied,
            "skipped": sorted(set(files) - set(docs) - set(copied))}


def to_zip(site: dict) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in sorted(site.items()):
            zf.writestr(name, data)
    return buf.getvalue()

