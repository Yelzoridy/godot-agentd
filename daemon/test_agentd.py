"""End-to-end test for agentd.

Runs the daemon in a scratch project, proves it can build a *playable* scene from an empty one,
then that the official Godot binary loads the result without error.

Harness rules learned the hard way:
- daemon output goes to a FILE, never an undrained pipe (deadlock)
- every call has a hard timeout
- the daemon is killed by PID in `finally`
"""
import subprocess
import sys
import time
import shutil
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from agentd_client import Agentd, wait_ready, token_from_log

import os
import tempfile

GODOT = os.environ.get("GODOT_EXE", "godot")
_WORK = Path(tempfile.gettempdir()) / "agentd_test"
ROOT = _WORK / "project"
LOG = _WORK / "daemon.log"
PORT = 9701
T = 45

rows = []


def rec(name, ok, detail="", ms=0):
    rows.append((name, "OK" if ok else "FAIL", ms, str(detail)[:150]))
    print(f"  {'OK  ' if ok else 'FAIL'} {name} ({ms} ms) {'' if ok else detail}", flush=True)


def build_project():
    if _WORK.exists():
        shutil.rmtree(_WORK, ignore_errors=True)
    (ROOT / "agentd").mkdir(parents=True)
    (ROOT / "scripts").mkdir()
    (ROOT / "scenes").mkdir()
    shutil.copy(Path(__file__).parent / "agentd.gd", ROOT / "agentd" / "agentd.gd")

    (ROOT / "project.godot").write_text(
        'config_version=5\n\n'
        '[application]\nconfig/name="AgentdTest"\nrun/main_scene="res://scenes/main.tscn"\n'
        'config/features=PackedStringArray("4.7", "Forward Plus")\n\n'
        '[physics]\n3d/physics_engine="Jolt Physics"\n', encoding="utf-8")

    (ROOT / "scripts" / "player.gd").write_text(
        "extends CharacterBody3D\n\n"
        "var gravity: float = 9.8\n"
        "var frame: int = 0\n"
        "var landed: bool = false\n\n\n"
        "func _physics_process(delta: float) -> void:\n"
        "\tframe += 1\n"
        "\tif not is_on_floor():\n"
        "\t\tvelocity.y -= gravity * delta\n"
        "\telif not landed:\n"
        "\t\tlanded = true\n"
        "\t\tprint(\"LANDED frame=\", frame, \" y=\", snappedf(global_position.y, 0.01))\n"
        "\tmove_and_slide()\n", encoding="utf-8")

    (ROOT / "scripts" / "hud.gd").write_text(
        "extends CanvasLayer\n\n\n"
        "func show_pickup(body: Node) -> void:\n"
        "\tprint(\"HUD_PICKUP \", body.name)\n\n\n"
        "func too_many(a: Node, b: int, c: int) -> void:\n"
        "\tprint(a, b, c)\n", encoding="utf-8")

    (ROOT / "scenes" / "main.tscn").write_text(
        '[gd_scene format=3]\n\n[node name="Main" type="Node3D"]\n', encoding="utf-8")


def start():
    LOG.parent.mkdir(parents=True, exist_ok=True)
    log = LOG.open("w", encoding="utf-8")
    proc = subprocess.Popen(
        [GODOT, "--headless", "--path", str(ROOT), "--script", "res://agentd/agentd.gd"],
        stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL)
    if not wait_ready("127.0.0.1", PORT, timeout=60):
        log.close()
        raise RuntimeError("daemon did not open port\n--- log ---\n"
                           + LOG.read_text(encoding="utf-8", errors="replace")[:2000])
    return proc, log


def kill_ours():
    ids = subprocess.run(
        ["powershell", "-NoProfile", "-Command",
         "(Get-CimInstance Win32_Process -Filter \"Name LIKE '%Godot%'\" | "
         "Where-Object { $_.CommandLine -like '*agentd_test*' }).ProcessId"],
        capture_output=True, text=True).stdout.split()
    for pid in ids:
        subprocess.run(["powershell", "-NoProfile", "-Command",
                        f"Stop-Process -Id {pid} -Force -ErrorAction SilentlyContinue"],
                       capture_output=True)


OPS = [
    {"op": "add_node", "parent": ".", "type": "StaticBody3D", "name": "Floor",
     "props": {"position": [0, -0.5, 0]}},
    {"op": "add_node", "parent": "Floor", "type": "CollisionShape3D", "name": "Shape"},
    {"op": "set_resource", "node": "Floor/Shape", "prop": "shape",
     "type": "BoxShape3D", "props": {"size": [20, 1, 20]}},
    {"op": "add_node", "parent": "Floor", "type": "MeshInstance3D", "name": "Mesh"},
    {"op": "set_resource", "node": "Floor/Mesh", "prop": "mesh",
     "type": "BoxMesh", "props": {"size": [20, 1, 20]}},
    # materials are Resources too - this asserts StandardMaterial3D works, not just shapes/meshes
    {"op": "set_resource", "node": "Floor/Mesh", "prop": "material_override",
     "type": "StandardMaterial3D", "props": {"albedo_color": [0.3, 0.35, 0.4, 1.0]}},
    {"op": "add_node", "parent": ".", "type": "CharacterBody3D", "name": "Player",
     "props": {"position": [0, 4, 0]}},
    {"op": "set_script", "node": "Player", "script": "res://scripts/player.gd"},
    {"op": "add_node", "parent": "Player", "type": "CollisionShape3D", "name": "Shape"},
    {"op": "set_resource", "node": "Player/Shape", "prop": "shape",
     "type": "CapsuleShape3D", "props": {"radius": 0.4, "height": 1.8}},
    {"op": "add_node", "parent": "Player", "type": "MeshInstance3D", "name": "Body"},
    {"op": "set_resource", "node": "Player/Body", "prop": "mesh",
     "type": "CapsuleMesh", "props": {"radius": 0.4, "height": 1.8}},
    {"op": "add_node", "parent": "Player", "type": "SpringArm3D", "name": "Arm",
     "props": {"spring_length": 4.0}},
    {"op": "add_node", "parent": "Player/Arm", "type": "Camera3D", "name": "Camera"},
    {"op": "add_node", "parent": ".", "type": "Area3D", "name": "Pickup",
     "props": {"position": [0, 1, 0]}},
    {"op": "add_node", "parent": "Pickup", "type": "CollisionShape3D", "name": "Shape"},
    {"op": "set_resource", "node": "Pickup/Shape", "prop": "shape",
     "type": "SphereShape3D", "props": {"radius": 0.5}},
    {"op": "add_node", "parent": ".", "type": "CanvasLayer", "name": "Hud"},
    {"op": "set_script", "node": "Hud", "script": "res://scripts/hud.gd"},
    {"op": "connect", "from": "Pickup", "signal": "body_entered",
     "to": "Hud", "method": "show_pickup"},
]


def main():
    build_project()
    proc, log = start()
    try:
        tok = token_from_log(LOG, timeout=30)
        c = Agentd(port=PORT, timeout=T, token=tok)

        # security: an unauthenticated request must be refused
        import socket, json as _json
        t = time.time()
        raw = socket.create_connection(("127.0.0.1", PORT), timeout=10)
        raw.sendall(_json.dumps({"jsonrpc": "2.0", "id": 999, "method": "ping",
                                 "params": {}}).encode() + b"\n")
        reply = raw.recv(4096).decode()
        raw.close()
        rec("rejects request without token", "unauthorized" in reply, reply[:120],
            int((time.time() - t) * 1000))

        t = time.time()
        p = c.call("ping")
        rec("ping", p.get("ok") is True, p, int((time.time() - t) * 1000))

        t = time.time()
        d = c.call("describe", {"scene": "res://scenes/main.tscn"})
        rec("describe empty scene", d.get("ok") is True and d.get("count") == 1,
            {"count": d.get("count")}, int((time.time() - t) * 1000))

        t = time.time()
        e = c.call("edit", {"scene": "res://scenes/main.tscn", "ops": OPS})
        rec(f"build playable scene ({len(OPS)} ops)", e.get("ok") is True,
            {"diff": len(e.get("diff", [])), "err": e.get("failed_at")},
            int((time.time() - t) * 1000))

        d2 = c.call("describe", {"scene": "res://scenes/main.tscn"})
        rec("describe sees 12 nodes", d2.get("count") == 12,
            {"count": d2.get("count"), "names": [n["n"] for n in d2.get("nodes", [])]})

        txt = (ROOT / "scenes" / "main.tscn").read_text(encoding="utf-8")
        rec("resources became sub_resources",
            all(k in txt for k in ("BoxShape3D", "CapsuleShape3D", "BoxMesh",
                                   "StandardMaterial3D")),
            f"{len(txt)} bytes")
        rec("signal connection persisted", "[connection" in txt and "body_entered" in txt, "")
        rec("script refs persisted", "player.gd" in txt and "hud.gd" in txt, "")

        t = time.time()
        badconn = c.call("edit", {"scene": "res://scenes/main.tscn", "dry_run": True, "ops": [
            {"op": "connect", "from": "Pickup", "signal": "body_entered",
             "to": "Hud", "method": "too_many"}]})
        rec("connect rejects arity mismatch",
            badconn.get("ok") is False and "arity" in str(badconn.get("failed_at", {})),
            badconn.get("failed_at"), int((time.time() - t) * 1000))

        t = time.time()
        r = c.call("run", {"frames": 240})
        landed = any("LANDED" in s for s in r.get("output", []))
        rec("run 240f, player lands on floor", r.get("ok") is True and landed,
            {"exit": r.get("exit_code"), "errors": r.get("errors", [])[:2],
             "out": r.get("output", [])[:4]},
            int((time.time() - t) * 1000))

        t = time.time()
        c.call("tx", {"action": "checkpoint", "tag": "playable"})
        c.call("edit", {"scene": "res://scenes/main.tscn",
                        "ops": [{"op": "remove_node", "node": "Player"}]})
        gone = c.call("describe", {"scene": "res://scenes/main.tscn"}).get("count")
        c.call("tx", {"action": "rollback"})
        back = c.call("describe", {"scene": "res://scenes/main.tscn"}).get("count")
        rec("tx rollback restores scene", gone == 7 and back == 12,
            {"after_remove": gone, "after_rollback": back},
            int((time.time() - t) * 1000))

        t = time.time()
        ck = c.call("check", {"files": ["res://scripts/player.gd", "res://scripts/hud.gd"]})
        rec("check clean scripts", ck.get("ok") is True, ck, int((time.time() - t) * 1000))

        (ROOT / "scripts" / "broken.gd").write_text(
            'extends Node\n\n\nfunc _ready() -> void:\n\tvar x: int = "nope"\n', encoding="utf-8")
        t = time.time()
        ck3 = c.call("check", {"files": ["res://scripts/broken.gd"]})
        hit = any("broken.gd" in str(f.get("file", "")) for f in ck3.get("failures", []))
        rec("check finds the error", ck3.get("ok") is False and hit,
            {"failed": ck3.get("failed"), "sample": ck3.get("failures", [])[:1]},
            int((time.time() - t) * 1000))

        t = time.time()
        for _ in range(20):
            c.call("ping")
        per = (time.time() - t) * 1000 / 20
        rec("20 warm calls", per < 50, f"{per:.1f} ms/call", int(per * 20))

        c.call("shutdown")
        c.close()
    finally:
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            kill_ours()
        try:
            log.close()
        except Exception:
            pass

    # human-usability invariant, using the OFFICIAL binary
    t = time.time()
    imp = subprocess.run([GODOT, "--headless", "--path", str(ROOT), "--import"],
                         capture_output=True, text=True, timeout=300)
    bad = [ln for ln in (imp.stdout + imp.stderr).splitlines()
           if "ERROR" in ln and "main.tscn" in ln]
    rec("official editor imports scene", not bad, bad[:2], int((time.time() - t) * 1000))

    t = time.time()
    vf = ROOT / "verify_load.gd"
    vf.write_text(
        'extends SceneTree\n\n'
        'func _initialize() -> void:\n'
        '\tvar ps := load("res://scenes/main.tscn") as PackedScene\n'
        '\tif ps == null:\n\t\tprint("LOAD_FAIL")\n\t\tquit(1)\n\t\treturn\n'
        '\tvar n := ps.instantiate()\n'
        '\tvar count := 0\n'
        '\tvar stack: Array = [n]\n'
        '\twhile stack.size() > 0:\n'
        '\t\tvar cur: Node = stack.pop_back()\n'
        '\t\tcount += 1\n'
        '\t\tfor ch in cur.get_children():\n\t\t\tstack.append(ch)\n'
        '\tprint("LOAD_OK nodes=", count, " player=", n.get_node_or_null("Player") != null)\n'
        '\tn.free()\n\tquit(0)\n', encoding="utf-8")
    run = subprocess.run([GODOT, "--headless", "--path", str(ROOT), "--script",
                          "res://verify_load.gd"], capture_output=True, text=True, timeout=180)
    ok = "LOAD_OK" in (run.stdout + run.stderr) and run.returncode == 0
    rec("official runtime loads scene", ok,
        (run.stdout + run.stderr).strip().splitlines()[-1:], int((time.time() - t) * 1000))

    print("\n=== SUMMARY ===")
    for name, status, ms, detail in rows:
        print(f"{status:4} {name:36} {ms:>6} ms  {'' if status == 'OK' else detail}")
    okn = [r for r in rows if r[1] == "OK"]
    print(f"\n{len(okn)}/{len(rows)} daemon checks passed")
    return 0 if len(okn) == len(rows) else 1


if __name__ == "__main__":
    sys.exit(main())
