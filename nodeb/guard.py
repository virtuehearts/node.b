"""Bounded untrusted JSON and direct, address-pinned HTTPS board reads."""
import http.client
import ipaddress
import json
import socket
import time
from collections import deque
from urllib.parse import urlsplit

LIMIT = 1_000_000


def decode(raw):
    def unique(pairs):
        result = dict(pairs)
        if len(result) != len(pairs):
            raise ValueError("duplicate field")
        return result

    def invalid(_):
        raise ValueError("non-finite number")

    if len(raw) > LIMIT:
        raise ValueError("input too large")
    try:
        obj = json.loads(raw, object_pairs_hook=unique, parse_constant=invalid)
        if not isinstance(obj, dict):
            raise ValueError("expected object")
        json.dumps(obj, allow_nan=False, ensure_ascii=False).encode()
        return obj
    except RecursionError as exc:
        raise ValueError("excessive nesting") from exc


def read_request(handler):
    sizes = handler.headers.get_all("Content-Length", [])
    if ("Transfer-Encoding" in handler.headers or len(sizes) != 1 or
            not sizes[0].isascii() or not sizes[0].isdigit()):
        raise ValueError("one nonnegative length required")
    n = int(sizes[0])
    if n > LIMIT:
        raise ValueError("request too large")
    raw = handler.rfile.read(n)
    if len(raw) != n:
        raise ValueError("incomplete request")
    return decode(raw or b"{}")


class Rate:
    def __init__(self, limit):
        self.limit = limit
        self.recent = deque()

    def allow(self):
        now = time.monotonic()
        while self.recent and now - self.recent[0] >= 60:
            self.recent.popleft()
        if len(self.recent) >= self.limit:
            return False
        self.recent.append(now)
        return True


def fetch_board(url):
    u = urlsplit(url)
    if (u.scheme != "https" or not u.hostname or u.username is not None
            or u.port not in (None, 443) or u.path not in ("", "/")
            or u.query or u.fragment or "%" in u.netloc or "\\" in url):
        raise ValueError("use a public HTTPS board origin on port 443")
    answers = socket.getaddrinfo(u.hostname, 443, type=socket.SOCK_STREAM)
    for *_, addr in answers:
        ip = ipaddress.ip_address(addr[0])
        if (not ip.is_global or ip.is_multicast or ip.is_reserved or
                getattr(ip, "ipv4_mapped", None) or getattr(ip, "sixtofour", None)):
            raise ValueError("non-public peer refused")
    if not answers:
        raise ValueError("no peer address")
    family, kind, proto, _, address = answers[0]

    class Pinned(http.client.HTTPSConnection):
        def connect(self):
            with socket.socket(family, kind, proto) as raw:
                raw.settimeout(self.timeout)
                raw.connect(address)
                self.sock = self._context.wrap_socket(raw, server_hostname=self.host)

    conn = Pinned(u.hostname, timeout=8)
    try:
        conn.request("GET", "/board/export")
        response = conn.getresponse()
        if response.status != 200:
            raise ValueError("board unavailable or redirected")
        return decode(response.read(LIMIT + 1))
    finally:
        conn.close()
