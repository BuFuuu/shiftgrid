"""Tells testing commands apart from calls to shiftGRID itself. A command log is
the record of what was run against the targets, so an agent's own API calls
(claiming a step, uploading a capture, saving notes) don't belong in it."""
from __future__ import annotations

import os
import re
import shlex

# Programs that only feed or format an API call. Next to one, they are not testing.
_PLUMBING = frozenset({"cat", "cd", "cut", "date", "echo", "export", "grep", "head", "jq", "printf", "sleep", "tail", "tee", "tr"})
_AGENT_HEADER = re.compile(r"\bX-Agent-(Id|Alias|Role)\b", re.IGNORECASE)
_FD_REDIRECT = re.compile(r"\d*>&\d")
_ASSIGNMENT = re.compile(r"[A-Za-z_]\w*=")


def _segments(command: str) -> list[list[str]]:
    """The words of each simple command in a pipeline or chain."""
    lexer = shlex.shlex(_FD_REDIRECT.sub("", command.replace("\\\r\n", " ").replace("\\\n", " ")),
                        posix=True, punctuation_chars="|&;\n")
    lexer.whitespace = " \t\r"
    lexer.whitespace_split = True
    lexer.commenters = ""
    out: list[list[str]] = [[]]
    for word in lexer:
        if word and not word.strip("|&;\n"):
            out.append([])
        else:
            out[-1].append(word)
    return [words for words in out if words]


def is_platform_call(command: str) -> bool:
    """True when a command does nothing but talk to shiftGRID. Errs on the side of
    keeping: anything unclear, or that also runs another program, is testing."""
    port = os.environ.get("API_PORT", "8001")
    own_url = re.compile(rf"(?:localhost|127\.0\.0\.1|0\.0\.0\.0|\[::1\]):{re.escape(port)}/api/v1\b")
    try:
        segments = _segments(command)
    except ValueError:
        return False
    found = False
    for words in segments:
        while words and _ASSIGNMENT.match(words[0]):
            words = words[1:]
        if not words:
            continue
        program = words[0].replace("\\", "/").rsplit("/", 1)[-1].lower().removesuffix(".exe")
        text = " ".join(words)
        if program in ("curl", "wget", "http", "https") and (own_url.search(text) or _AGENT_HEADER.search(text)):
            found = True
        elif program not in _PLUMBING and words[1:3] != ["-m", "json.tool"]:
            return False
    return found


def target_commands(entries: list[dict] | None) -> list[dict]:
    """The entries of a stored command log that were run against targets."""
    return [e for e in entries or [] if not is_platform_call(str(e.get("command") or ""))]
