"""Robustness: malformed input must never kill the daemon, and one bad request must not
poison the connection for the next one."""
import json
import os
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path

CLONE = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(os.environ["TEMP"]) / "agentd-clone"
sys.path.insert(0, str(CLONE / "daemon"))
from agentd_client import Agentd, token_from_log  # noqa: E402

GODOT = os.environ.get("GODOT_EXE", "godot")
WORK = Path(os.environ.get("TEMP", ".")) / "agentd_robust"
PROJECT = WORK / "project"
LOG = WORK / "daemon.log"
PORT = 9701

rows = []


def rec(name, ok, detail=""):
    rows.append((name, "OK" if ok else "FAIL", str(detail)[:140]))
    print(f"  {'OK  ' if ok else 'FAIL'} {name} {'' if ok else detail}", flush=True)


def setup():
    if not (CLONE / "daemon" / "agentd.gd").is_file():
        sys.exit(f"no agentd.gd under {CLONE}\n"
                 f"pass a checkout: python test_robustness.py <repo-root>\n"
                 f"or clone first: git clone <url> {CLONE}")
    if WORK.exists():
        shutil.rmtree(WORK, ignore_errors=True)
    (PROJECT / "agentd").mkdir(parents=True)
    (PROJECT / "scenes").mkdir()
    (PROJECT / "scripts").mkdir()
    shutil.copy(CLONE / "daemon" / "agentd.gd", PROJECT / "agentd" / "agentd.gd")
    (PROJECT / "project.godot").write_text(
        'config_version=5\n\n[application]\nconfig/name="Robust"\n'
        'run/main_scene="res://scenes/main.tscn"\n'
        'config/features=PackedStringArray("4.7", "Forward Plus")\n', encoding="utf-8")
    (PROJECT / "scenes" / "main.tscn").write_text(
        '[gd_scene format=3]\n\n[node name="Main" type="Node3D"]\n', encoding="utf-8")
    # scene that references a script which does not parse
    (PROJECT / "scripts" / "bad.gd").write_text(
        'extends Node3D\n\n\nfunc _ready() -> void:\n\tvar x: int = "nope"\n', encoding="utf-8")
    (PROJECT / "scenes" / "badscene.tscn").write_text(
        '[gd_scene load_steps=2 format=3]\n\n'
        '[ext_resource type="Script" path="res://scripts/bad.gd" id="1"]\n\n'
        '[node name="Root" type="Node3D"]\nscript = ExtResource("1")\n', encoding="utf-8")


def raw(token, payload, timeout=10):
    s = socket.create_connection(("127.0.0.1", PORT), timeout=timeout)
    s.settimeout(timeout)
    s.sendall(payload)
    try:
        data = s.recv(65536)
    except socket.timeout:
        data = b""
    s.close()
    return data.decode("utf-8", "replace")


def main():
    setup()
    log = LOG.open("w", encoding="utf-8")
    proc = subprocess.Popen(
        [GODOT, "--headless", "--path", str(PROJECT), "--script", "res://agentd/agentd.gd"],
        stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL)
    try:
        tok = token_from_log(LOG, timeout=60)
        c = Agentd(port=PORT, token=tok, timeout=30)
        rec("daemon up", c.call("ping").get("ok") is True)

        # --- malformed payloads
        r = raw(tok, b"this is not json\n")
        rec("garbage line -> parse error", "-32700" in r, r[:100])

        r = raw(tok, b'{"jsonrpc":"2.0","id":1,"method":"nope","token":"%s"}\n' % tok.encode())
        rec("unknown method -> -32601", "-32601" in r, r[:100])

        r = raw(tok, b'{"jsonrpc":"2.0","id":1,"method":"ping","params":{}}\n')
        rec("no token -> unauthorized", "-32001" in r, r[:100])

        # params of the wrong type must not crash the handler
        r = raw(tok, json.dumps({"jsonrpc": "2.0", "id": 2, "method": "describe",
                                 "params": "not-an-object", "token": tok}).encode() + b"\n")
        rec("params as string -> no crash", "jsonrpc" in r, r[:100])

        # a half-written request must not be executed as garbage
        r = raw(tok, b'{"jsonrpc":"2.0","id":3,"method":"pi\n')
        rec("truncated json handled", r == "" or "-32700" in r or "jsonrpc" in r, r[:80])

        # --- daemon must still be alive and correct after all that
        p = c.call("ping")
        rec("still alive after abuse", p.get("ok") is True)

        # --- malformed edit payloads
        e = c.call("edit", {"scene": "res://scenes/main.tscn", "ops": "not-a-list"})
        rec("ops not a list -> clean error", e.get("ok") is False, e.get("error"))

        e = c.call("edit", {"scene": "res://scenes/main.tscn", "ops": [{"op": "nope"}]})
        rec("unknown op -> clean error", e.get("ok") is False, e.get("error"))

        e = c.call("edit", {"scene": "res://scenes/main.tscn",
                            "ops": [{"op": "add_node", "type": "NotAClass", "name": "X"}]})
        rec("unknown class -> clean error", e.get("ok") is False, e.get("error"))

        e = c.call("edit", {"scene": "res://scenes/main.tscn",
                            "ops": [{"op": "set_resource", "node": ".", "prop": "nope",
                                     "type": "BoxShape3D"}]})
        rec("bad property -> clean error", e.get("ok") is False, e.get("error"))

        # --- a scene whose script does not parse must not kill describe
        d = c.call("describe", {"scene": "res://scenes/badscene.tscn"})
        rec("describe scene w/ broken script", isinstance(d, dict) and "ok" in d,
            {k: d.get(k) for k in ("ok", "count", "error")})

        # --- missing scene / bad path
        d = c.call("describe", {"scene": "res://nope.tscn"})
        rec("missing scene -> clean error", d.get("ok") is False, d.get("error"))

        # --- path escape attempts
        for bad in ["../evil.tscn", "/etc/passwd", "res://../evil.tscn"]:
            e = c.call("edit", {"scene": bad, "ops": [{"op": "rename", "node": ".", "name": "X"}]})
            rec(f"rejects scene path '{bad}'", e.get("ok") is False, e.get("error"))

        # --- oversized line is refused without killing the daemon
        big = b'{"jsonrpc":"2.0","id":9,"method":"ping","token":"%s","pad":"%s"}\n' % (
            tok.encode(), b"x" * (2 << 20))
        r = raw(tok, big, timeout=20)
        rec("2 MB line refused", "-32600" in r or r == "", r[:80])
        p = c.call("ping")
        rec("alive after oversized line", p.get("ok") is True)

        # --- concurrent connections
        socks = []
        try:
            for _ in range(3):
                s = socket.create_connection(("127.0.0.1", PORT), timeout=10)
                socks.append(s)
            for i, s in enumerate(socks):
                s.sendall(json.dumps({"jsonrpc": "2.0", "id": 100 + i, "method": "ping",
                                      "params": {}, "token": tok}).encode() + b"\n")
            got = 0
            for s in socks:
                try:
                    if b'"ok":true' in s.recv(65536):
                        got += 1
                except socket.timeout:
                    pass
            rec("3 concurrent clients served", got == 3, f"{got}/3")
        finally:
            for s in socks:
                s.close()

        c.call("shutdown")
        c.close()
    finally:
        ids = subprocess.run(
            ["powershell", "-NoProfile", "-Command",
             "(Get-CimInstance Win32_Process -Filter \"Name LIKE '%Godot%'\" | "
             "Where-Object { $_.CommandLine -like '*agentd_robust*' }).ProcessId"],
            capture_output=True, text=True).stdout.split()
        for pid in ids:
            subprocess.run(["powershell", "-NoProfile", "-Command",
                            f"Stop-Process -Id {pid} -Force -ErrorAction SilentlyContinue"],
                           capture_output=True)
        try:
            log.close()
        except Exception:
            pass

    print("\n=== SUMMARY ===")
    for name, status, detail in rows:
        print(f"{status:4} {name:38} {'' if status == 'OK' else detail}")
    ok = [r for r in rows if r[1] == "OK"]
    print(f"\n{len(ok)}/{len(rows)} robustness checks passed")
    return 0 if len(ok) == len(rows) else 1


if __name__ == "__main__":
    sys.exit(main())
