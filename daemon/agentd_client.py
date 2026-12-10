"""Minimal client for agentd - used by the test suite and handy for manual probing."""
import json
import socket
import time

DEFAULT = ("127.0.0.1", 9701)


class Agentd:
    def __init__(self, host=DEFAULT[0], port=DEFAULT[1], timeout=120, token=""):
        self.sock = socket.create_connection((host, port), timeout=10)
        self.sock.settimeout(timeout)
        self._buf = b""
        self._id = 0
        self.token = token

    def call(self, method, params=None, timeout=120):
        self._id += 1
        req = {"jsonrpc": "2.0", "id": self._id, "method": method, "params": params or {}}
        if self.token:
            req["token"] = self.token
        self.sock.sendall(json.dumps(req).encode() + b"\n")
        self.sock.settimeout(timeout)
        while b"\n" not in self._buf:
            chunk = self.sock.recv(65536)
            if not chunk:
                raise ConnectionError("daemon closed the connection")
            self._buf += chunk
        line, self._buf = self._buf.split(b"\n", 1)
        msg = json.loads(line)
        if "error" in msg:
            raise RuntimeError(f"{method}: {msg['error']}")
        return msg["result"]

    def close(self):
        try:
            self.sock.close()
        except OSError:
            pass


def token_from_log(path, timeout=60):
    """Read the token out of the daemon's AGENTD_READY line."""
    import re
    end = time.time() + timeout
    while time.time() < end:
        try:
            text = open(path, encoding="utf-8", errors="replace").read()
        except OSError:
            text = ""
        m = re.search(r"AGENTD_READY port=\d+ token=(\S*)", text)
        if m:
            return m.group(1)
        time.sleep(0.2)
    raise RuntimeError(f"no AGENTD_READY line in {path}")


def wait_ready(host, port, timeout=60):
    end = time.time() + timeout
    while time.time() < end:
        try:
            s = socket.create_connection((host, port), timeout=1)
            s.close()
            return True
        except OSError:
            time.sleep(0.25)
    return False
