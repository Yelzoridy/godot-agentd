"""Build a complete, playable 3D game entirely through agentd.

Coin Rush: the player auto-runs down a corridor and picks up three coins. Every node, shape,
script attachment, group and signal connection is created by agentd - the only thing written by
hand are the three tiny scripts, which is what a real agent would do with its own file tools.

Ends by asserting the run output contains SCORE 1, 2 and 3, and that the official Godot binary
loads the result.

    set GODOT_EXE=C:\\path\\to\\Godot_v4.7.2-stable_win64.exe
    python examples/build_game.py
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "daemon"))
from agentd_client import Agentd, token_from_log  # noqa: E402

GODOT = os.environ.get("GODOT_EXE", "godot")
WORK = Path(tempfile.gettempdir()) / "agentd_coinrush"
PROJECT = WORK / "CoinRush"
LOG = WORK / "daemon.log"
PORT = 9701

PLAYER = '''extends CharacterBody3D

@export var speed: float = 3.0
@export var gravity: float = 20.0


func _physics_process(delta: float) -> void:
\tif not is_on_floor():
\t\tvelocity.y -= gravity * delta
\tvelocity.z = speed
\tmove_and_slide()
'''

COIN = '''extends Area3D

signal picked(value: int)

var taken: bool = false


func _ready() -> void:
\tbody_entered.connect(_on_body_entered)


func _on_body_entered(body: Node3D) -> void:
\tif taken or not body.is_in_group("player"):
\t\treturn
\ttaken = true
\tpicked.emit(1)
\tqueue_free()
'''

HUD = '''extends CanvasLayer

var score: int = 0


func add_score(value: int) -> void:
\tscore += value
\tprint("SCORE ", score)
\tvar lbl := get_node_or_null("ScoreLabel") as Label
\tif lbl != null:
\t\tlbl.text = "Score: %d" % score
'''


def write(text, rel):
    p = PROJECT / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
    return p


def setup():
    if WORK.exists():
        shutil.rmtree(WORK, ignore_errors=True)
    (PROJECT / "agentd").mkdir(parents=True)
    (PROJECT / "scenes").mkdir()
    shutil.copy(ROOT / "daemon" / "agentd.gd", PROJECT / "agentd" / "agentd.gd")

    (PROJECT / "project.godot").write_text(
        'config_version=5\n\n'
        '[application]\nconfig/name="CoinRush"\nrun/main_scene="res://scenes/main.tscn"\n'
        'config/features=PackedStringArray("4.7", "Forward Plus")\n\n'
        '[physics]\n3d/physics_engine="Jolt Physics"\n', encoding="utf-8")

    (PROJECT / "scenes" / "main.tscn").write_text(
        '[gd_scene format=3]\n\n[node name="Main" type="Node3D"]\n', encoding="utf-8")

    # the only hand-written files: three small scripts
    write(PLAYER, "scripts/player.gd")
    write(COIN, "scripts/coin.gd")
    write(HUD, "scripts/hud.gd")


def build_ops():
    ops = [
        # floor
        {"op": "add_node", "parent": ".", "type": "StaticBody3D", "name": "Floor",
         "props": {"position": [0, -0.5, 8]}},
        {"op": "add_node", "parent": "Floor", "type": "CollisionShape3D", "name": "Shape"},
        {"op": "set_resource", "node": "Floor/Shape", "prop": "shape",
         "type": "BoxShape3D", "props": {"size": [40, 1, 40]}},
        {"op": "add_node", "parent": "Floor", "type": "MeshInstance3D", "name": "Mesh"},
        {"op": "set_resource", "node": "Floor/Mesh", "prop": "mesh",
         "type": "BoxMesh", "props": {"size": [40, 1, 40]}},

        # player
        {"op": "add_node", "parent": ".", "type": "CharacterBody3D", "name": "Player",
         "props": {"position": [0, 1, 0]}},
        {"op": "set_script", "node": "Player", "script": "res://scripts/player.gd"},
        {"op": "add_group", "node": "Player", "group": "player"},
        {"op": "add_node", "parent": "Player", "type": "CollisionShape3D", "name": "Shape"},
        {"op": "set_resource", "node": "Player/Shape", "prop": "shape",
         "type": "CapsuleShape3D", "props": {"radius": 0.4, "height": 1.8}},
        {"op": "add_node", "parent": "Player", "type": "MeshInstance3D", "name": "Body"},
        {"op": "set_resource", "node": "Player/Body", "prop": "mesh",
         "type": "CapsuleMesh", "props": {"radius": 0.4, "height": 1.8}},
        {"op": "add_node", "parent": "Player", "type": "SpringArm3D", "name": "Arm",
         "props": {"spring_length": 5.0}},
        {"op": "add_node", "parent": "Player/Arm", "type": "Camera3D", "name": "Camera"},

        # hud
        {"op": "add_node", "parent": ".", "type": "CanvasLayer", "name": "Hud"},
        {"op": "set_script", "node": "Hud", "script": "res://scripts/hud.gd"},
        {"op": "add_node", "parent": "Hud", "type": "Label", "name": "ScoreLabel",
         "props": {"text": "Score: 0", "position": [24, 24]}},
    ]
    for i in range(3):
        coin = f"Coin{i + 1}"
        ops += [
            {"op": "add_node", "parent": ".", "type": "Area3D", "name": coin,
             "props": {"position": [0, 1, 3 * (i + 1)]}},
            {"op": "set_script", "node": coin, "script": "res://scripts/coin.gd"},
            {"op": "add_node", "parent": coin, "type": "CollisionShape3D", "name": "Shape"},
            {"op": "set_resource", "node": f"{coin}/Shape", "prop": "shape",
             "type": "SphereShape3D", "props": {"radius": 0.5}},
            {"op": "add_node", "parent": coin, "type": "MeshInstance3D", "name": "Mesh"},
            {"op": "set_resource", "node": f"{coin}/Mesh", "prop": "mesh",
             "type": "SphereMesh", "props": {"radius": 0.4}},
            {"op": "connect", "from": coin, "signal": "picked",
             "to": "Hud", "method": "add_score"},
        ]
    return ops


def main():
    setup()
    log = LOG.open("w", encoding="utf-8")
    daemon = subprocess.Popen(
        [GODOT, "--headless", "--path", str(PROJECT), "--script", "res://agentd/agentd.gd"],
        stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL)

    failures = 0
    try:
        token = token_from_log(LOG, timeout=60)
        c = Agentd(port=PORT, token=token, timeout=120)

        ops = build_ops()
        t = time.time()
        r = c.call("edit", {"scene": "res://scenes/main.tscn", "ops": ops})
        ms = int((time.time() - t) * 1000)
        ok = r.get("ok") is True
        failures += 0 if ok else 1
        print(f"{'OK  ' if ok else 'FAIL'} build {len(ops)} ops in one call ({ms} ms)"
              f"{'' if ok else ' -> ' + str(r.get('failed_at'))}")

        d = c.call("describe", {"scene": "res://scenes/main.tscn"})
        # root(1) + floor(3) + player(5) + hud(2) + 3 coins x 3 = 20
        want = 1 + 3 + 5 + 2 + 3 * 3
        ok = d.get("count") == want
        failures += 0 if ok else 1
        groups = [n.get("groups") for n in d.get("nodes", []) if n.get("n") == "Player"]
        print(f"{'OK  ' if ok else 'FAIL'} scene has {d.get('count')} nodes (expected {want}); "
              f"player groups={groups}")

        txt = (PROJECT / "scenes" / "main.tscn").read_text(encoding="utf-8")
        ok = txt.count("[connection") == 3 and "player.gd" in txt and "hud.gd" in txt
        failures += 0 if ok else 1
        print(f"{'OK  ' if ok else 'FAIL'} 3 connections + 3 scripts persisted "
              f"({len(txt)} bytes)")

        ck = c.call("check", {})
        ok = ck.get("ok") is True
        failures += 0 if ok else 1
        print(f"{'OK  ' if ok else 'FAIL'} check clean ({ck.get('checked')} scripts, "
              f"mode={ck.get('mode')}){'' if ok else ' -> ' + str(ck.get('failures'))}")

        t = time.time()
        run = c.call("run", {"frames": 420})
        ms = int((time.time() - t) * 1000)
        out = " ".join(run.get("output", []))
        scores = [s for s in run.get("output", []) if s.startswith("SCORE")]
        ok = scores == ["SCORE 1", "SCORE 2", "SCORE 3"] and run.get("ok") is True
        failures += 0 if ok else 1
        print(f"{'OK  ' if ok else 'FAIL'} played 420 frames ({ms} ms): {scores}"
              f"{'' if ok else ' | errors=' + str(run.get('errors')) + ' out=' + out[:200]}")

        c.call("shutdown")
        c.close()
    finally:
        ids = subprocess.run(
            ["powershell", "-NoProfile", "-Command",
             "(Get-CimInstance Win32_Process -Filter \"Name LIKE '%Godot%'\" | "
             "Where-Object { $_.CommandLine -like '*agentd_coinrush*' }).ProcessId"],
            capture_output=True, text=True).stdout.split()
        for pid in ids:
            subprocess.run(["powershell", "-NoProfile", "-Command",
                            f"Stop-Process -Id {pid} -Force -ErrorAction SilentlyContinue"],
                           capture_output=True)
        try:
            log.close()
        except Exception:
            pass

    # official binary must open what the agent built
    imp = subprocess.run([GODOT, "--headless", "--path", str(PROJECT), "--import"],
                         capture_output=True, text=True, timeout=300)
    bad = [ln for ln in (imp.stdout + imp.stderr).splitlines()
           if "ERROR" in ln and "main.tscn" in ln]
    ok = not bad
    failures += 0 if ok else 1
    print(f"{'OK  ' if ok else 'FAIL'} official editor imports the scene{'' if ok else ' -> ' + str(bad[:2])}")

    vf = PROJECT / "verify.gd"
    vf.write_text(
        'extends SceneTree\n\n'
        'func _initialize() -> void:\n'
        '\tvar ps := load("res://scenes/main.tscn") as PackedScene\n'
        '\tif ps == null:\n\t\tprint("LOAD_FAIL")\n\t\tquit(1)\n\t\treturn\n'
        '\tvar n := ps.instantiate()\n'
        '\tvar count := 0\n\tvar stack: Array = [n]\n'
        '\twhile stack.size() > 0:\n'
        '\t\tvar cur: Node = stack.pop_back()\n\t\tcount += 1\n'
        '\t\tfor ch in cur.get_children():\n\t\t\tstack.append(ch)\n'
        '\tprint("LOAD_OK nodes=", count)\n\tn.free()\n\tquit(0)\n', encoding="utf-8")
    vrun = subprocess.run([GODOT, "--headless", "--path", str(PROJECT), "--script",
                           "res://verify.gd"], capture_output=True, text=True, timeout=180)
    ok = "LOAD_OK" in (vrun.stdout + vrun.stderr)
    failures += 0 if ok else 1
    line = (vrun.stdout + vrun.stderr).strip().splitlines()[-1:] or ["no output"]
    print(f"{'OK  ' if ok else 'FAIL'} official runtime loads it: {line[0]}")

    print(f"\n{'PASS' if failures == 0 else 'FAIL'} - CoinRush project at {PROJECT}")
    return 0 if failures == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
