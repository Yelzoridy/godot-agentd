"""Verify the MCP bridge end to end: real MCP handshake, real tool calls against a live daemon."""
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).parent
sys.path.insert(0, str(HERE.parent / "daemon"))
from agentd_client import token_from_log  # noqa: E402

GODOT = os.environ.get("GODOT_EXE", "godot")
WORK = Path(os.environ.get("TEMP", ".")) / "agentd_mcp_test"
PROJECT = WORK / "project"
LOG = WORK / "daemon.log"
PORT = 9701

rows = []


def rec(name, ok, detail="", ms=0):
    rows.append((name, "OK" if ok else "FAIL", ms, str(detail)[:150]))
    print(f"  {'OK  ' if ok else 'FAIL'} {name} ({ms} ms) {'' if ok else detail}", flush=True)


def setup():
    if WORK.exists():
        shutil.rmtree(WORK, ignore_errors=True)
    (PROJECT / "agentd").mkdir(parents=True)
    (PROJECT / "scenes").mkdir()
    shutil.copy(HERE.parent / "daemon" / "agentd.gd", PROJECT / "agentd" / "agentd.gd")
    (PROJECT / "project.godot").write_text(
        'config_version=5\n\n[application]\nconfig/name="McpTest"\n'
        'run/main_scene="res://scenes/main.tscn"\n'
        'config/features=PackedStringArray("4.7", "Forward Plus")\n', encoding="utf-8")
    (PROJECT / "scripts").mkdir()
    (PROJECT / "scripts" / "tick.gd").write_text(
        "extends Node\n\nvar t: float = 0.0\n\n\n"
        "func _process(delta: float) -> void:\n\tt += delta\n", encoding="utf-8")
    (PROJECT / "scenes" / "main.tscn").write_text(
        '[gd_scene format=3]\n\n[node name="Main" type="Node3D"]\n', encoding="utf-8")


class Bridge:
    """Speaks MCP over the bridge's stdio."""

    def __init__(self, token):
        env = dict(os.environ)
        env["AGENTD_PORT"] = str(PORT)
        env["AGENTD_TOKEN"] = token
        self.p = subprocess.Popen([sys.executable, str(HERE / "mcp_bridge.py")],
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                  stderr=subprocess.PIPE, text=True, bufsize=1, env=env)
        self._id = 0

    def send(self, obj):
        self.p.stdin.write(json.dumps(obj) + "\n")
        self.p.stdin.flush()

    def wait(self, want, timeout=120):
        end = time.time() + timeout
        while time.time() < end:
            line = self.p.stdout.readline()
            if not line:
                return None
            try:
                msg = json.loads(line)
            except json.JSONDecodeError:
                continue
            if msg.get("id") == want:
                return msg
        return None

    def request(self, method, params=None, timeout=120):
        self._id += 1
        self.send({"jsonrpc": "2.0", "id": self._id, "method": method, "params": params or {}})
        return self.wait(self._id, timeout)

    def close(self):
        try:
            self.p.stdin.close()
            self.p.wait(timeout=10)
        except Exception:
            pass


def main():
    setup()
    log = LOG.open("w", encoding="utf-8")
    daemon = subprocess.Popen(
        [GODOT, "--headless", "--path", str(PROJECT), "--script", "res://agentd/agentd.gd"],
        stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL)
    try:
        token = token_from_log(LOG, timeout=60)
        b = Bridge(token)

        t = time.time()
        init = b.request("initialize", {"protocolVersion": "2024-11-05", "capabilities": {},
                                        "clientInfo": {"name": "t", "version": "1"}})
        info = (init or {}).get("result", {}).get("serverInfo", {})
        rec("MCP initialize", info.get("name") == "godot-agentd", info,
            int((time.time() - t) * 1000))

        b.send({"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}})

        t = time.time()
        tl = b.request("tools/list")
        names = [x["name"] for x in (tl or {}).get("result", {}).get("tools", [])]
        want = {"godot_ping", "godot_describe", "godot_query", "godot_edit", "godot_read",
                "godot_write", "godot_check", "godot_run", "godot_tx",
                "godot_capture", "godot_project"}
        rec("MCP tools/list", set(names) == want, names, int((time.time() - t) * 1000))

        t = time.time()
        r = b.request("tools/call", {"name": "godot_ping", "arguments": {}})
        payload = json.loads(r["result"]["content"][0]["text"])
        rec("tool godot_ping", payload.get("ok") is True, payload.get("engine"),
            int((time.time() - t) * 1000))

        t = time.time()
        r = b.request("tools/call", {"name": "godot_edit", "arguments": {
            "scene": "res://scenes/main.tscn",
            "ops": [
                {"op": "add_node", "parent": ".", "type": "Node3D", "name": "Marker",
                 "props": {"position": [1, 2, 3]}},
                {"op": "add_group", "node": "Marker", "group": "waypoints"},
            ]}})
        payload = json.loads(r["result"]["content"][0]["text"])
        rec("tool godot_edit + add_group", payload.get("ok") is True,
            {"diff": len(payload.get("diff", []))}, int((time.time() - t) * 1000))

        t = time.time()
        r = b.request("tools/call", {"name": "godot_describe",
                                     "arguments": {"scene": "res://scenes/main.tscn"}})
        payload = json.loads(r["result"]["content"][0]["text"])
        marker = [n for n in payload.get("nodes", []) if n.get("n") == "Marker"]
        rec("groups visible in describe", bool(marker) and "waypoints" in marker[0].get("groups", []),
            marker, int((time.time() - t) * 1000))

        t = time.time()
        r = b.request("tools/call", {"name": "godot_check", "arguments": {}})
        payload = json.loads(r["result"]["content"][0]["text"])
        rec("scan check clean project", payload.get("ok") is True and payload.get("mode") == "scan"
            and payload.get("checked") == 1,
            {"checked": payload.get("checked"), "mode": payload.get("mode")},
            int((time.time() - t) * 1000))

        (PROJECT / "scripts" / "broken.gd").write_text(
            'extends Node\n\n\nfunc _ready() -> void:\n\tvar x: int = "nope"\n',
            encoding="utf-8")
        t = time.time()
        r = b.request("tools/call", {"name": "godot_check", "arguments": {}})
        payload = json.loads(r["result"]["content"][0]["text"])
        caught = any("broken.gd" in str(f.get("file", "")) for f in payload.get("failures", []))
        rec("scan check catches error", payload.get("ok") is False and caught,
            payload.get("failures", [])[:1], int((time.time() - t) * 1000))
        (PROJECT / "scripts" / "broken.gd").unlink()

        t = time.time()
        r = b.request("tools/call", {"name": "godot_write", "arguments": {
            "path": "res://scripts/from_mcp.gd", "text": "extends Node\nconst A := 1\n"}})
        w = json.loads(r["result"]["content"][0]["text"])
        r = b.request("tools/call", {"name": "godot_read",
                                     "arguments": {"path": "res://scripts/from_mcp.gd"}})
        rd = json.loads(r["result"]["content"][0]["text"])
        rec("tools godot_write + godot_read", w.get("ok") is True
            and "const A := 1" in "\n".join(rd.get("lines", [])),
            {"write": w.get("ok"), "lines": rd.get("total_lines")},
            int((time.time() - t) * 1000))

        t = time.time()
        rl = b.request("resources/list")
        uris = [x["uri"] for x in (rl or {}).get("result", {}).get("resources", [])]
        main_uri = next((u for u in uris if u.endswith("scenes/main.tscn")), None)
        rec("MCP resources/list exposes scenes", main_uri is not None,
            {"count": len(uris)}, int((time.time() - t) * 1000))

        t = time.time()
        rr = b.request("resources/read", {"uri": main_uri or "godot://scene/nope.tscn"})
        body = (rr or {}).get("result", {}).get("contents", [{}])[0].get("text", "")
        rec("MCP resources/read returns scene text",
            "node name=" in body, {"chars": len(body)}, int((time.time() - t) * 1000))

        t = time.time()
        rr = b.request("resources/read", {"uri": "godot://scene/../../../etc/passwd"})
        rec("MCP resources/read refuses escapes",
            "error" in (rr or {}), (rr or {}).get("error"), int((time.time() - t) * 1000))

        t = time.time()
        pl = b.request("prompts/list")
        pnames = [x["name"] for x in (pl or {}).get("result", {}).get("prompts", [])]
        pg = b.request("prompts/get", {"name": "build_player",
                                       "arguments": {"scene": "res://scenes/main.tscn"}})
        msg = ((pg or {}).get("result", {}).get("messages") or [{}])[0]
        rec("MCP prompts/list + prompts/get",
            {"build_player", "add_collision", "fix_errors"} == set(pnames)
            and "godot_run" in msg.get("content", {}).get("text", ""),
            pnames, int((time.time() - t) * 1000))

        t = time.time()
        r = b.request("tools/call", {"name": "godot_tx",
                                     "arguments": {"action": "checkpoint", "tag": "v1"}})
        payload = json.loads(r["result"]["content"][0]["text"])
        rec("tx snapshots tscn + gd", payload.get("ok") is True and payload.get("files") >= 2,
            payload, int((time.time() - t) * 1000))

        t = time.time()
        r = b.request("tools/call", {"name": "godot_run", "arguments": {"frames": 30}})
        payload = json.loads(r["result"]["content"][0]["text"])
        rec("tool godot_run", payload.get("ok") is True, payload.get("exit_code"),
            int((time.time() - t) * 1000))

        # a broken token must surface as a tool error, not a crash
        b2 = Bridge("wrong-token")
        b2.request("initialize", {"protocolVersion": "2024-11-05", "capabilities": {},
                                  "clientInfo": {"name": "t", "version": "1"}})
        r = b2.request("tools/call", {"name": "godot_ping", "arguments": {}})
        err = (r or {}).get("result", {})
        rec("bad token -> tool error", err.get("isError") is True,
            err.get("content", [{}])[0].get("text", "")[:80])
        b2.close()

        t = time.time()
        for _ in range(10):
            b.request("tools/call", {"name": "godot_ping", "arguments": {}})
        per = (time.time() - t) * 1000 / 10
        rec("10 calls through MCP", per < 100, f"{per:.1f} ms/call", int(per * 10))

        b.close()
    finally:
        ids = subprocess.run(
            ["powershell", "-NoProfile", "-Command",
             "(Get-CimInstance Win32_Process -Filter \"Name LIKE '%Godot%'\" | "
             "Where-Object { $_.CommandLine -like '*agentd_mcp_test*' }).ProcessId"],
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
    for name, status, ms, detail in rows:
        print(f"{status:4} {name:34} {ms:>6} ms  {'' if status == 'OK' else detail}")
    ok = [r for r in rows if r[1] == "OK"]
    print(f"\n{len(ok)}/{len(rows)} MCP bridge checks passed")
    return 0 if len(ok) == len(rows) else 1


if __name__ == "__main__":
    sys.exit(main())
