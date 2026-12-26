"""The agent guide (GET /api/v1/help) as the operator sees it: the same text,
for a planner, a worker, or a general agent (both), rendered as a page.

help.md uses a small markdown subset (headings, paragraphs, lists, bold,
italic, inline code, fenced code, bare links), so a tiny renderer below does
the job without another dependency. The endpoint listing is shown with the
operator docs' call rows."""

import html
import re

from flask import abort, current_app, render_template, request

from Api.help import help_parts

from ..routes import web_bp, require_loaded, _common_ctx

ROLES = {"planner": "Planner", "worker": "Worker"}

_LIST = re.compile(r"^(\s*)(-|\d+\.)\s+(.*)$")
_HEADING = re.compile(r"^(#{1,3})\s+(.*)$")
_CODE_SPAN = re.compile(r"`([^`]+)`")
_CALL = re.compile(r"^(GET|POST|PUT|PATCH|DELETE) (\S+)(.*)$")


def _indent(line: str) -> int:
    return len(line) - len(line.lstrip(" "))


def _inline(text: str) -> str:
    """Escape, then bold / italic / code / bare links. Code spans are set aside
    first so their content is never formatted."""
    codes: list[str] = []

    def keep(m):
        codes.append(m.group(1))
        return f"\x00{len(codes) - 1}\x00"

    s = _CODE_SPAN.sub(keep, text)
    s = html.escape(s, quote=False)
    s = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", s)
    s = re.sub(r"(?<![\w*])\*(?!\s)(.+?)(?<!\s)\*(?![\w*])", r"<em>\1</em>", s)
    s = re.sub(r"(https?://[^\s<)]*[^\s<).,:!?])", r'<a href="\1" target="_blank" rel="noreferrer">\1</a>', s)
    return re.sub(r"\x00(\d+)\x00", lambda m: f"<code>{html.escape(codes[int(m.group(1))])}</code>", s)


def _slug(title: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-") or "section"


def _starts_block(line: str) -> bool:
    return bool(_HEADING.match(line) or line.startswith("```") or _LIST.match(line))




def _list(lines: list[str], i: int, base: int) -> tuple[str, int]:
    first = _LIST.match(lines[i])
    ordered = first.group(2)[0].isdigit()
    items = []
    while i < len(lines):
        m = _LIST.match(lines[i])
        if not m or _indent(lines[i]) != base or m.group(2)[0].isdigit() != ordered:
            break
        content_indent = len(m.group(0)) - len(m.group(3))
        # The item's blocks in source order: text paragraphs (lists of lines)
        # and nested lists (HTML strings).
        chunks: list = [[m.group(3).strip()]]
        i += 1
        while i < len(lines):
            line = lines[i]
            if not line.strip():
                j = i + 1
                while j < len(lines) and not lines[j].strip():
                    j += 1
                if j < len(lines) and _indent(lines[j]) >= content_indent:
                    chunks.append([])
                    i = j
                    continue
                break
            if _indent(line) >= content_indent and _LIST.match(line):
                sub, i = _list(lines, i, _indent(line))
                chunks.append(sub)
                chunks.append([])
                continue
            if _indent(line) >= content_indent or (_indent(line) > base and not _LIST.match(line)):
                chunks[-1].append(line.strip())
                i += 1
                continue
            break
        body = [c for c in chunks if c]
        texts = [c for c in body if isinstance(c, list)]
        if len(texts) == 1 and body[0] is texts[0]:
            # One paragraph (and maybe nested lists after it): keep it inline.
            inner = _inline(" ".join(texts[0])) + "".join(c for c in body[1:] if isinstance(c, str))
        else:
            inner = "".join(c if isinstance(c, str) else f"<p>{_inline(' '.join(c))}</p>" for c in body)
        items.append(f"<li>{inner}</li>")
    tag = "ol" if ordered else "ul"
    return f"<{tag}>{''.join(items)}</{tag}>", i


def render_sections(text: str) -> list[dict]:
    """The text as sections, one per top-level heading: {anchor, title, html}.
    Text before the first heading is a section without a title."""
    lines = text.replace("\r\n", "\n").split("\n")
    sections: list[dict] = [{"anchor": None, "title": None, "parts": []}]
    i = 0

    def out_append(chunk):
        sections[-1]["parts"].append(chunk)
    while i < len(lines):
        line = lines[i]
        if not line.strip():
            i += 1
            continue
        if line.startswith("```"):
            j = i + 1
            buf = []
            while j < len(lines) and not lines[j].startswith("```"):
                buf.append(lines[j])
                j += 1
            out_append(f'<pre class="guide-code"><code>{html.escape(chr(10).join(buf))}</code></pre>')
            i = j + 1
            continue
        m = _HEADING.match(line)
        if m:
            title = m.group(2).strip()
            if len(m.group(1)) == 1:
                sections.append({"anchor": "guide-" + _slug(title), "title": _inline(title), "parts": []})
            else:
                out_append(f"<h3>{_inline(title)}</h3>")
            i += 1
            continue
        if _LIST.match(line):
            block, i = _list(lines, i, _indent(line))
            out_append(block)
            continue
        if line.startswith("    "):
            buf = []
            while i < len(lines) and (lines[i].startswith("    ") or not lines[i].strip()):
                buf.append(lines[i][4:])
                i += 1
            out_append(f'<pre class="guide-code"><code>{html.escape(chr(10).join(buf).rstrip())}</code></pre>')
            continue
        buf = [line.strip()]
        i += 1
        while i < len(lines) and lines[i].strip() and not _starts_block(lines[i]):
            buf.append(lines[i].strip())
            i += 1
        out_append(f"<p>{_inline(' '.join(buf))}</p>")
    return [
        {"anchor": s["anchor"], "title": s["title"], "html": "".join(s["parts"]), "calls": []}
        for s in sections if s["title"] or s["parts"]
    ]


def parse_listing(listing: str) -> list[dict]:
    """The endpoint listing as groups of calls: method, path, query, body,
    response, summary."""
    groups: list[dict] = []
    for raw in listing.split("\n"):
        m = _CALL.match(raw.strip())
        if not m:
            continue
        rest = m.group(3)
        summary = response = body = ""
        if "  - " in rest:
            rest, summary = rest.split("  - ", 1)
        if "  → " in rest:
            rest, response = rest.split("  → ", 1)
        if "  body: " in rest:
            rest, body = rest.split("  body: ", 1)
        path, _, query = m.group(2).partition("?")
        segs = [s for s in path.split("/") if s]
        name = segs[2] if len(segs) > 2 and segs[:2] == ["api", "v1"] else (segs[0] if segs else "")
        key = name[:-1] if name.endswith("s") else name   # /deepdive/{id} and /deepdives together
        if not groups or groups[-1]["key"] != key:
            groups.append({"key": key, "name": name, "calls": []})
        if name.endswith("s"):
            groups[-1]["name"] = name
        groups[-1]["calls"].append({
            "method": m.group(1), "path": path, "query": query,
            "body": body.strip(), "response": response.strip(), "summary": summary.strip(),
        })
    return groups


@web_bp.get("/project/agent-guide")
@require_loaded
def agent_guide():
    role = request.args.get("role") or None
    if role is not None and role not in ROLES:
        abort(404)
    api_app = current_app.extensions.get("shiftgrid.api_app")
    if api_app is None:
        abort(404)
    before, listing, after = help_parts(api_app, role)
    sections = render_sections(before)
    calls = parse_listing(listing)
    if calls and sections:
        sections[-1]["calls"] = calls   # the listing sits under the last heading before it
    sections += render_sections(after)
    return render_template(
        "agent_guide.html",
        section="agent_guide",
        role=role,
        roles=ROLES,
        sections=sections,
        call_count=sum(len(g["calls"]) for g in calls),
        **_common_ctx(),
    )
