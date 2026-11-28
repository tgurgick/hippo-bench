"""Render the report's markdown as one self-contained HTML file.

Covers the subset the report writes: headings, paragraphs, pipe tables, bullet lists,
block quotes, images, bold and inline code. Images are embedded as base64 so the file
can be moved on its own. Everything else is escaped.
"""

from __future__ import annotations

import base64
import html
import re
from pathlib import Path

_CSS = """
body{font:15px/1.5 -apple-system,Segoe UI,Helvetica,Arial,sans-serif;color:#0b0b0b;
background:#f9f9f7;max-width:1000px;margin:2rem auto;padding:0 16px}
h1,h2,h3{line-height:1.25;margin-top:2em} h1{margin-top:0}
table{border-collapse:collapse;margin:1em 0;font-size:13px;display:block;overflow-x:auto}
th,td{border-bottom:1px solid #e1e0d9;padding:4px 10px;text-align:left;vertical-align:top}
th{color:#52514e;font-weight:600}
code{background:#efeee9;padding:1px 4px;border-radius:3px;font-size:90%}
blockquote{border-left:3px solid #c3c2b7;margin:1em 0;padding:2px 12px;color:#52514e}
img{max-width:100%;height:auto;margin:1em 0}
"""
_IMAGE = re.compile(r"^!\[([^\]]*)\]\(([^)]+)\)$")
_HEADING = re.compile(r"^(#{1,6}) (.*)$")
_DIVIDER = re.compile(r"^\|[\s:|-]+\|$")


def _inline(text: str) -> str:
    out = html.escape(text, quote=False)
    out = re.sub(r"`([^`]+)`", r"<code>\1</code>", out)
    return re.sub(r"\*\*([^*]+)\*\*", r"<strong>\1</strong>", out)


def _image(alt: str, target: str, base_dir: Path) -> str:
    path = (base_dir / target).resolve()
    if base_dir.resolve() not in path.parents or not path.is_file():
        return f"<p><em>missing image: {html.escape(target)}</em></p>"
    data = base64.b64encode(path.read_bytes()).decode("ascii")
    return f'<img alt="{html.escape(alt)}" src="data:image/png;base64,{data}">'


def _cells(line: str) -> list[str]:
    return [c.strip() for c in line.strip().strip("|").split("|")]


def _table(lines: list[str]) -> str:
    head, body = lines[0], [ln for ln in lines[1:] if not _DIVIDER.match(ln)]
    out = ["<table><thead><tr>"]
    out += [f"<th>{_inline(c)}</th>" for c in _cells(head)]
    out.append("</tr></thead><tbody>")
    for line in body:
        out.append("<tr>" + "".join(f"<td>{_inline(c)}</td>" for c in _cells(line)) + "</tr>")
    out.append("</tbody></table>")
    return "".join(out)


def _block(lines: list[str], base_dir: Path) -> str:
    first = lines[0]
    if heading := _HEADING.match(first):
        level = len(heading.group(1))
        return f"<h{level}>{_inline(heading.group(2))}</h{level}>"
    if len(lines) == 1 and (image := _IMAGE.match(first)):
        return _image(image.group(1), image.group(2), base_dir)
    if all(ln.startswith("|") for ln in lines):
        return _table(lines)
    if all(ln.startswith("- ") for ln in lines):
        return "<ul>" + "".join(f"<li>{_inline(ln[2:])}</li>" for ln in lines) + "</ul>"
    if all(ln.startswith(">") for ln in lines):
        return (
            "<blockquote>" + "<br>".join(_inline(ln[1:].strip()) for ln in lines) + "</blockquote>"
        )
    return "<p>" + " ".join(_inline(ln) for ln in lines) + "</p>"


def markdown_to_html(markdown: str, base_dir: Path, title: str) -> str:
    """One HTML document for ``markdown``; images are read from inside ``base_dir`` only."""
    blocks: list[list[str]] = [[]]
    for line in markdown.splitlines():
        if not line.strip():
            blocks.append([])
        elif _HEADING.match(line):
            blocks += [[line], []]
        else:
            blocks[-1].append(line)
    body = "\n".join(_block(b, base_dir) for b in blocks if b)
    return (
        '<!doctype html>\n<html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        f"<title>{html.escape(title)}</title><style>{_CSS}</style></head>\n"
        f"<body>\n{body}\n</body></html>\n"
    )
