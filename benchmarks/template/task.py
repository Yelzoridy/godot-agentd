"""Do one real task through the MCP bridge and time every step.

The task a user would actually ask for: "add a SpawnPoint node at (0,2,0) to Main.tscn and make
sure the game still runs."

Way A is what a client does: talk to the bridge over stdio, exactly as `.vscode/mcp.json` says.
Way B is the classic route: the agent reads the scene file, inserts the node as text, writes it
back, then runs the game to find out whether it broke anything.

Both are verified the same way - run the project and look at it - and both are timed per step.

    set GODOT_EXE=C:\\path\\to\\Godot_v4.7.2-stable_win64_console.exe
    python benchmarks/template/task.py --frames 240
"""
import argparse
import json
import os
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
sys.path.insert(0, str(ROOT / "daemon"))
sys.path.insert(0, str(HERE))
from agentd_client import token_from_log  # noqa: E402
from bench import DEMOS, SOURCE, TAG, LICENSE, fetch  # noqa: E402

GODOT = os.environ.get("GODOT_EXE", "godot")
WORK = Path(os.environ.get("TEMP", ".")) / "agentd_task"
PORT = 9701
DEMO = "squash_the_creeps"
SCENE = "res://Main.tscn"
NODE_NAME = "SpawnPoint"
NODE_POS = [0, 2, 0]

steps = []


def step(way, name, ms, detail=""):
    steps.append({"way": way, "step": name, "ms": round(ms), "detail": detail})
    print(f"  {way:8} {name:32} {ms:8.1f} ms  {detail}", flush=True)


def wait_ready(timeout=120):
    end = time.time() + timeout
    while time.time() < end:
        try:
            socket.create_connection(("127.0.0.1", PORT), timeout=1).close()
            return True
        except OSError:
            time.sleep(0.2)
    return False


def prepare(tag):
    src = ROOT.parent / "godot-demos" / DEMOS[DEMO]
    cached = Path(os.environ.get("TEMP", ".")) / "godot-demos" / DEMOS[DEMO]
    src = cached if cached.is_dir() else src
    if not src.is_dir():
        raise SystemExit(f"missing demo at {cached}; run benchmarks/template/bench.py once")
    dst = WORK / tag
    if dst.exists():
        shutil.rmtree(dst, ignore_errors=True)
    shutil.copytree(src, dst)
    (dst / "agentd").mkdir(exist_ok=True)
    shutil.copy(ROOT / "daemon" / "agentd.gd", dst / "agentd" / "agentd.gd")
    (dst / "agentd" / "token").write_text("benchtask0123456789abcdef", encoding="utf-8")
    subprocess.run([GODOT, "--headless", "--path", str(dst), "--import"],
                   capture_output=True, text=True, timeout=900)
    return dst


class Bridge:
    """A minimal MCP client over the bridge's stdio."""

    def __init__(self, project):
        self.env = dict(os.environ)
        self.env.pop("AGENTD_TOKEN", None)
        self.env["AGENTD_PORT"] = str(PORT)
        self.env["AGENTD_PROJECT"] = str(project)
        self.p = subprocess.Popen([sys.executable, str(ROOT / "mcp" / "mcp_bridge.py")],
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                  stderr=subprocess.DEVNULL, text=True, bufsize=1, env=self.env)
        self._id = 0
        self.request("initialize", {"protocolVersion": "2024-11-05", "capabilities": {},
                                    "clientInfo": {"name": "task-bench", "version": "1"}})
        self.send({"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}})

    def send(self, obj):
        self.p.stdin.write(json.dumps(obj) + "\n")
        self.p.stdin.flush()

    def request(self, method, params=None):
        self._id += 1
        self.send({"jsonrpc": "2.0", "id": self._id, "method": method, "params": params or {}})
        while True:
            line = self.p.stdout.readline()
            if not line:
                raise RuntimeError("bridge closed the pipe")
            msg = json.loads(line)
            if msg.get("id") == self._id:
                if "error" in msg:
                    raise RuntimeError(msg["error"])
                return msg["result"]

    def tool(self, name, args=None):
        r = self.request("tools/call", {"name": name, "arguments": args or {}})
        return json.loads(r["content"][0]["text"])

    def close(self):
        try:
            self.p.stdin.close()
            self.p.wait(timeout=10)
        except Exception:
            self.p.kill()


def verify_run(project, frames):
    """The only proof: the game still starts and produces no script errors."""
    t = time.perf_counter()
    proc = subprocess.run(
        [GODOT, "--headless", "--path", str(project),
         "--quit-after", str(frames), "--fixed-fps", "60"],
        capture_output=True, text=True, timeout=900)
    ms = (time.perf_counter() - t) * 1000.0
    out = proc.stdout + proc.stderr
    errors = [ln.strip() for ln in out.splitlines()
              if "SCRIPT ERROR" in ln or ln.strip().startswith("ERROR: Parse")]
    return round(ms), proc.returncode, errors[:2]


def scene_has_node(project):
    text = (project / "Main.tscn").read_text(encoding="utf-8")
    return f'name="{NODE_NAME}"' in text


def port_in_use():
    try:
        socket.create_connection(("127.0.0.1", PORT), timeout=1).close()
        return True
    except OSError:
        return False


def way_mcp(project, frames):
    # Connecting to somebody else's daemon would measure the wrong project and show up as a
    # mysterious "unauthorized" instead of a clear failure.
    if port_in_use():
        raise SystemExit(f"port {PORT} is already in use - stop the other daemon first")
    log = (WORK / "daemon.log").open("w", encoding="utf-8")
    proc = subprocess.Popen(
        [GODOT, "--headless", "--path", str(project), "--script", "res://agentd/agentd.gd"],
        stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL)
    bridge = None
    try:
        if not wait_ready():
            raise RuntimeError("daemon never opened the port")
        expected = (project / "agentd" / "token").read_text(encoding="utf-8").strip()
        served = token_from_log(WORK / "daemon.log", timeout=30)
        if served != expected:
            raise RuntimeError(f"connected daemon token {served[:6]} != expected {expected[:6]}")
        bridge = Bridge(project)

        t = time.perf_counter()
        desc = bridge.tool("godot_describe", {"scene": SCENE})
        step("mcp", "describe the scene", (time.perf_counter() - t) * 1000.0,
             f"{desc.get('count')} nodes")

        t = time.perf_counter()
        edit = bridge.tool("godot_edit", {"scene": SCENE, "ops": [
            {"op": "add_node", "parent": ".", "type": "Node3D", "name": NODE_NAME,
             "props": {"position": NODE_POS}}]})
        step("mcp", "add the node", (time.perf_counter() - t) * 1000.0,
             f"diff={len(edit.get('diff', []))} saved={edit.get('ok')}")

        t = time.perf_counter()
        again = bridge.tool("godot_describe", {"scene": SCENE})
        found = [n for n in again.get("nodes", []) if n.get("n") == NODE_NAME]
        step("mcp", "confirm it is there", (time.perf_counter() - t) * 1000.0,
             f"found={bool(found)} pos={found[0].get('pos') if found else None}")

        t = time.perf_counter()
        chk = bridge.tool("godot_check", {})
        step("mcp", "check scripts (first)", (time.perf_counter() - t) * 1000.0,
             f"ok={chk.get('ok')}")

        t = time.perf_counter()
        chk2 = bridge.tool("godot_check", {})
        step("mcp", "check scripts (again)", (time.perf_counter() - t) * 1000.0,
             f"ok={chk2.get('ok')} checked={chk2.get('checked')}")

        run_ms, code, errors = verify_run(project, frames)
        step("mcp", "run the game", run_ms, f"exit={code} errors={errors}")
        result = {"found": bool(found), "exit": code, "errors": errors,
                  "on_disk": scene_has_node(project)}
        bridge.tool("godot_ping")
        return result
    finally:
        if bridge:
            bridge.close()
        try:
            socket.create_connection(("127.0.0.1", PORT), timeout=2).close()
            subprocess.run([sys.executable, "-c", """
import json, socket, sys, pathlib
tok = pathlib.Path(r'%s').read_text().strip()
s = socket.create_connection(('127.0.0.1', 9701), timeout=5)
s.sendall((json.dumps({'jsonrpc':'2.0','id':1,'method':'shutdown','params':{},'token':tok})+'\\n').encode())
s.close()
""" % (project / "agentd" / "token")], capture_output=True, timeout=30)
        except OSError:
            pass
        try:
            proc.wait(timeout=15)
        except subprocess.TimeoutExpired:
            proc.kill()
        log.close()


def way_text(project, frames):
    t = time.perf_counter()
    main = project / "Main.tscn"
    text = main.read_text(encoding="utf-8")
    step("text", "read the scene", (time.perf_counter() - t) * 1000.0,
         f"{len(text)} chars")

    t = time.perf_counter()
    lines = text.splitlines()
    block = ['', f'[node name="{NODE_NAME}" type="Node3D" parent="."]',
             f'transform = Transform3D(1, 0, 0, 0, 1, 0, 0, 0, 1, {NODE_POS[0]}, '
             f'{NODE_POS[1]}, {NODE_POS[2]})', '']
    first_conn = next((i for i, ln in enumerate(lines) if ln.startswith("[connection")), None)
    if first_conn is None:
        lines.extend(block)
    else:
        for offset, ln in enumerate(block):
            lines.insert(first_conn + offset, ln)
    main.write_text("\n".join(lines) + "\n", encoding="utf-8")
    step("text", "insert the node and save", (time.perf_counter() - t) * 1000.0, "")

    run_ms, code, errors = verify_run(project, frames)
    step("text", "run the game", run_ms, f"exit={code} errors={errors}")
    return {"found": scene_has_node(project), "exit": code, "errors": errors,
            "on_disk": scene_has_node(project)}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--frames", type=int, default=240)
    ap.add_argument("--keep", action="store_true")
    args = ap.parse_args()

    WORK.mkdir(parents=True, exist_ok=True)
    fetch([DEMOS[DEMO]])

    print("=== way A: MCP bridge, as a client would ===", flush=True)
    a = prepare("mcp")
    res_a = way_mcp(a, args.frames)

    print("\n=== way B: edit the scene as text ===", flush=True)
    b = prepare("text")
    res_b = way_text(b, args.frames)

    print("\n=== results ===")
    def total(way, names):
        return sum(s["ms"] for s in steps if s["way"] == way and s["step"] in names)

    mcp_edit = total("mcp", {"describe the scene", "add the node", "confirm it is there"})
    mcp_check = total("mcp", {"check scripts (first)"})
    mcp_check2 = total("mcp", {"check scripts (again)"})
    mcp_run = total("mcp", {"run the game"})
    text_edit = total("text", {"read the scene", "insert the node and save"})
    text_run = total("text", {"run the game"})

    print("| Way | Edit | Script check | Run the game | Where the time went |")
    print("|---|---|---|---|---|")
    print(f"| MCP bridge | {mcp_edit:.0f} ms | {mcp_check:.0f} ms, then {mcp_check2:.0f} ms warm | "
          f"{mcp_run:.0f} ms | the run and the first check, not the edit |")
    print(f"| text edit | {text_edit:.0f} ms | not available | {text_run:.0f} ms | the run |")
    print()
    print(f"Node saved: mcp={res_a['on_disk']} text={res_b['on_disk']} | "
          f"game runs: mcp={res_a['exit'] == 0 and not res_a['errors']} "
          f"text={res_b['exit'] == 0 and not res_b['errors']}")

    (WORK / "results.json").write_text(json.dumps({"steps": steps, "mcp": res_a, "text": res_b},
                                                  indent=2), encoding="utf-8")
    print(f"\nsource {SOURCE} @ {TAG} ({LICENSE})")
    print(f"wrote {WORK / 'results.json'}")

    ok = res_a["found"] and res_a["on_disk"] and res_a["exit"] == 0 and not res_a["errors"]
    if not args.keep:
        shutil.rmtree(WORK, ignore_errors=True)
    print("\nPASS" if ok else "\nFAIL: the MCP path did not deliver the node")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
