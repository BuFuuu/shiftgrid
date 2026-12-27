"""Console lines printed at start: where to reach shiftGRID, and the one-line
message that puts an agent to work on it.

Uvicorn only names the address it is bound to, and 0.0.0.0 is nothing another
system can open. reachable_addresses() finds this machine's own addresses.
"""
from __future__ import annotations

import ipaddress
import socket

from auth import is_local_host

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


def start_message(host: str, web_port: int, api_port: int) -> str:
    bold, reset = "\033[1m", "\033[0m"
    address, *_others = reachable_addresses(host)
    api = _url(address, api_port)
    # Each copyable message is un-indented and alone on its line, so a triple
    # click selects exactly that message and nothing else.
    lines = [
        f"  Open the web UI:  {bold}{_url(address, web_port)}{reset}",
        "",
        "  For an AGENT that runs the test (triple click to select the line):",
        "",
        f"{bold}Do the work on the shiftGRID at {api}/api/v1/help{reset}",
        "",
        "  For an ORACLE that answers consultations (triple click to select the line):",
        "",
        f"{bold}Answer consultations as an oracle on the shiftGRID: register at {api}/api/v1/oracles and send header X-Agent-Role: oracle{reset}",
        "",
    ]
    return "\n".join(lines)
