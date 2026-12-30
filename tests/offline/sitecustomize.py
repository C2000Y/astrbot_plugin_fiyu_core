"""Opt in via PYTHONPATH before discovery, including SDK imports and workers."""
import atexit
import ipaddress
import socket
import sys
import traceback
from collections import Counter


class NetworkGuard:
    def __init__(self):
        self.counts = Counter()

    def audit(self, event, args):
        if event == "fiyu.mock_http":
            self.counts["mock"] += 1
            return
        if event in ("socket.getaddrinfo", "socket.gethostbyname", "socket.gethostbyaddr"):
            host = args[0]
            if host is None:
                return
        elif event in ("socket.connect", "socket.sendto", "socket.sendmsg", "socket.getnameinfo"):
            address = args[0] if event == "socket.getnameinfo" else args[1]
            if not isinstance(address, tuple):
                return
            host = address[0]
        else:
            return
        if isinstance(host, bytes):
            host = host.decode("ascii", "replace")
        try:
            local = ipaddress.ip_address(host).is_loopback
        except ValueError:
            local = host in ("localhost", "localhost.")
        if local:
            if event == "socket.connect":
                self.counts["loopback"] += 1
            return
        self.counts["blocked"] += 1
        frames = traceback.extract_stack(limit=10)[:-1]
        location = " > ".join(f"{frame.name}:{frame.lineno}" for frame in frames)
        print(f"offline blocked {event} {host!r} {location}", file=sys.stderr)
        raise socket.gaierror(socket.EAI_NONAME, "offline test blocked a non-loopback address")

    def report(self):
        print("offline audit", *(f"{key}={self.counts[key]}" for key in
                                 ("mock", "loopback", "blocked")), file=sys.stderr)


def guard_proactor(proactor, guard):
    # Windows ConnectEx and WSASendTo can bypass socket.connect/sendto audit events.
    connect, sendto = proactor.connect, proactor.sendto

    def checked_connect(self, conn, address):
        guard.audit("socket.connect", (conn, address))
        return connect(self, conn, address)

    def checked_sendto(self, conn, buf, flags=0, addr=None):
        guard.audit("socket.sendto", (conn, addr))
        return sendto(self, conn, buf, flags, addr)

    proactor.connect = checked_connect
    proactor.sendto = checked_sendto


if __name__ == "sitecustomize":
    guard = NetworkGuard()
    sys.addaudithook(guard.audit)
    if sys.platform == "win32":
        from asyncio.windows_events import IocpProactor
        guard_proactor(IocpProactor, guard)
    atexit.register(guard.report)
