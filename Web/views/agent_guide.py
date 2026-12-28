"""The agent guide: Api/help.md as agents get it from GET /api/v1/help, and the
skills in Skills/, rendered as pages. Both are read when the page is opened, so
the page always says what the files say.

These files use a small markdown subset (headings, paragraphs, lists, bold,
italic, inline code, fenced code, bare links), so a tiny renderer below does
the job without another dependency."""

import html
import re
from pathlib import Path

from flask import abort, current_app, render_template, request, url_for

from Api.help import ENDPOINTS_TOKEN, call_reference, guide_text

from ..routes import web_bp, require_loaded, _common_ctx

SKILLS_DIR = Path(__file__).resolve().parents[2] / "Skills"

_LIST = re.compile(r"^(\s*)(-|\d+\.)\s+(.*)$")
_HEADING = re.compile(r"^(#{1,3})\s+(.*)$")
_CODE_SPAN = re.compile(r"`([^`]+)`")


def _indent(line: str) -> int:
    return len(line) - len(line.lstrip(" "))


def inline(text: str) -> str:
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
            inner = inline(" ".join(texts[0])) + "".join(c for c in body[1:] if isinstance(c, str))
        else:
            inner = "".join(c if isinstance(c, str) else f"<p>{inline(' '.join(c))}</p>" for c in body)
        items.append(f"<li>{inner}</li>")
    tag = "ol" if ordered else "ul"
    return f"<{tag}>{''.join(items)}</{tag}>", i


def render_sections(text: str, level: int = 1) -> list[dict]:
    """The text as sections, one per heading of `level` or above: {anchor, title,
    html, subs: [{anchor, title}]}, with the smaller headings inside as `subs`.
    Text before the first heading is a section without a title."""
    lines = text.replace("\r\n", "\n").split("\n")
    sections: list[dict] = [{"anchor": None, "title": None, "parts": [], "subs": []}]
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
            title, anchor = m.group(2).strip(), "guide-" + _slug(m.group(2))
            if len(m.group(1)) <= level:
                sections.append({"anchor": anchor, "title": inline(title), "parts": [], "subs": []})
            else:
                sections[-1]["subs"].append({"anchor": anchor, "title": inline(title)})
                out_append(f'<h3 id="{anchor}">{inline(title)}</h3>')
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
        out_append(f"<p>{inline(' '.join(buf))}</p>")
    return [{**s, "html": "".join(s["parts"])} for s in sections if s["title"] or s["parts"]]


def _skills() -> list[dict]:
    """The skill files: {id, name, description, text}, the general agent first.
    An installed package has no Skills folder; then there are none."""
    out = []
    for path in SKILLS_DIR.glob("*/SKILL.md"):
        text = path.read_text(encoding="utf-8").replace("\r\n", "\n")
        head = re.match(r"---\n(.*?)\n---\n", text, re.S)
        meta = dict(re.findall(r"^(\w+):\s*(.*)$", head.group(1), re.M)) if head else {}
        body = text[head.end():] if head else text
        out.append({
            "id": path.parent.name,
            "name": path.parent.name.removeprefix("shiftgrid-").replace("-", " ").capitalize(),
            "description": meta.get("description", ""),
            "text": re.sub(r"\A\s*# .*\n", "", body),     # the title is the page's own heading
        })
    first = ("shiftgrid-agent", "shiftgrid-planner", "shiftgrid-worker", "shiftgrid-oracle")
    return sorted(out, key=lambda s: (first.index(s["id"]) if s["id"] in first else len(first), s["id"]))


_CALL_SPAN = re.compile(r"<code>(GET|POST|PUT|PATCH|DELETE) (/[^\s<?]*)([^<]*)</code>")


def _link_calls(page: str, calls: dict[tuple[str, str], str]) -> str:
    """`GET /notes` in the text leads to that call on the API page."""
    def link(m):
        method, path, rest = m.groups()
        shape = re.sub(r"\{[^}]*\}", "{}", path.removeprefix("/api/v1"))
        code = f'<code><b class="api-verb is-{method.lower()}">{method}</b> {path}{rest}</code>'
        call_id = calls.get((method, shape))
        return f'<a class="guide-call-link" href="{url_for("web.api_docs")}#{call_id}">{code}</a>' if call_id else code

    # A short name stays on one line instead of breaking at its hyphens.
    page = re.sub(r"<code>([^<\s]{1,40})</code>", r'<code class="is-word">\1</code>', page)
    return _CALL_SPAN.sub(link, page)


@web_bp.get("/project/agent-guide")
@require_loaded
def agent_guide():
    api_app = current_app.extensions.get("shiftgrid.api_app")
    if api_app is None:
        abort(404)
    skills = _skills()
    skill = None
    if request.args.get("skill"):
        skill = next((s for s in skills if s["id"] == request.args["skill"]), None)
        if skill is None:
            abort(404)
    sections = render_sections(skill["text"], level=2) if skill else render_sections(guide_text(api_app))
    calls = {(c["method"], re.sub(r"\{[^}]*\}", "{}", c["short"])): c["id"] for c in call_reference(api_app)}
    for s in sections:
        s["html"] = _link_calls(s["html"], calls)
        s["listing"] = ENDPOINTS_TOKEN in s["html"]
        s["html"] = s["html"].replace(f"<p>{ENDPOINTS_TOKEN}</p>", "").replace(ENDPOINTS_TOKEN, "")
    return render_template(
        "agent_guide.html",
        section="agent_guide",
        skills=skills,
        skill=skill,
        sections=sections,
        call_count=len(calls),
        **_common_ctx(),
    )
