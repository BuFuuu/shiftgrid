"""The console output at start: where to reach shiftGRID, the web UI password,
and the one-line messages that put an agent or an oracle to work on it.

Uvicorn only names the address it is bound to, and 0.0.0.0 is nothing another
system can open. reachable_addresses() finds this machine's own addresses.
"""
from __future__ import annotations

import ipaddress
import os
import socket
import sys

from .auth import AuthConfig, is_local_host

_ANY_HOSTS = {"", "0.0.0.0", "::"}


def _default_route_address(family: int) -> str | None:
    """The address this machine uses for outgoing traffic, normally the LAN
    one. Connecting a UDP socket only picks the route: nothing is sent, and
    the targets are reserved documentation addresses."""
    target = "2001:db8::1" if family == socket.AF_INET6 else "192.0.2.1"
    try:
        with socket.socket(family, socket.SOCK_DGRAM) as s:
            s.connect((target, 9))
            return s.getsockname()[0]
    except OSError:
        return None


def _host_addresses(family: int) -> list[str]:
    """Every address the machine's own name resolves to."""
    try:
        infos = socket.getaddrinfo(socket.gethostname(), None, family)
    except OSError:
        return []
    return [info[4][0] for info in infos]


def _usable(address: str) -> bool:
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:        # e.g. fe80::1%eth0 with a scope this Python can't parse
        return False
    return not (ip.is_loopback or ip.is_link_local or ip.is_unspecified)


def reachable_addresses(host: str) -> list[str]:
    """Addresses to reach a server bound to `host`, the likeliest first.
    A PC can have several (VPN, WSL, virtual machines): the one used for
    outgoing traffic leads, and x.x.x.1 comes last, because that is usually
    the PC's own end of a virtual network."""
    host = (host or "").strip().strip("[]")
    if host not in _ANY_HOSTS:
        return ["localhost" if is_local_host(host) and host != "::1" else host]
    family = socket.AF_INET6 if host == "::" else socket.AF_INET
    first = _default_route_address(family)
    others = sorted(_host_addresses(family), key=lambda a: a.endswith(".1"))
    found = [a for a in [first, *others] if a and _usable(a)]
    return list(dict.fromkeys(found)) or [socket.gethostname()]


def _url(address: str, port: int) -> str:
    return f"http://{f'[{address}]' if ':' in address else address}:{port}"


def _style(code: str, text: str) -> str:
    """`text` in an ANSI style, or plain when the output is not a terminal
    (piped to a file) or NO_COLOR is set."""
    if os.environ.get("NO_COLOR") or not sys.stdout.isatty():
        return text
    return f"\033[{code}m{text}\033[0m"


def bold(text: str) -> str:
    return _style("1", text)


def dim(text: str) -> str:
    return _style("2", text)


def warn(text: str) -> str:
    return _style("33", text)


def _access_note(host: str, auth: AuthConfig | None) -> str:
    """One line on who can connect."""
    if not is_local_host(host):
        return warn(f"Listening on {host}, open to the network. Traffic is plain HTTP: "
                    "use a trusted network.")
    if auth is not None:
        return dim("Only this machine can connect. Password and tokens required (--require-auth).")
    return dim("Only this machine can connect. No password or token needed.")


def start_message(host: str, web_port: int, api_port: int, auth: AuthConfig | None = None) -> str:
    """Everything the operator needs after a start. Each secret appears exactly
    once: the password under the web UI address, each token inside the message
    to paste. Those messages are un-indented and alone on their line, with the
    token last, so a triple click copies them cleanly."""
    address, *_others = reachable_addresses(host)
    api = _url(address, api_port) + "/api/v1"
    agent = f"Do the work on the shiftGRID at {api}/help"
    oracle = f"Answer consultations as an oracle on the shiftGRID: register at {api}/oracles"
    if auth is None:
        oracle += " and send this header with every request: X-Agent-Role: oracle"
    else:
        agent += f" and send this header with every request: Authorization: Bearer {auth.api_token}"
        oracle += (" and send these headers with every request: X-Agent-Role: oracle"
                   f" and Authorization: Bearer {auth.oracle_token}")

    lines = [
        f"  {_access_note(host, auth)}",
        "",
        f"  Open the web UI:  {bold(_url(address, web_port))}",
    ]
    if auth is not None:
        lines.append(f"  Password:         {bold(auth.password)}")
    lines += [
        "",
        f"  {bold('AGENT')}  {dim('runs the test, paste this to it:')}",
        agent,
        "",
        f"  {bold('ORACLE (optional)')}  {dim('only if you want one: answers consultations, paste this to it:')}",
        oracle,
        "",
        f"  {dim('Press Ctrl+C to stop.')}",
        "",
    ]
    return "\n".join(lines)
