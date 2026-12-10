"""Runs the cookbook recipes against a scratch project and checks the results.

Documentation drifts. This script executes the recipes in docs/cookbook.md and asserts the
outcomes they promise: a player that lands, a coin that can be found, a HUD that connects,
a patch that applies, an experiment that rolls back.
"""
import json
import os
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "daemon"))
from agentd_client import Agentd, token_from_log  # noqa: E402

GODOT = os.environ.get("GODOT_EXE", "godot")
WORK = Path(os.environ.get("TEMP", ".")) / "agentd_cookbook"
PROJECT = WORK / "project"
LOG = WORK / "daemon.log"
PORT = 9701

PLAYER = """extends CharacterBody3D

const SPEED := 6.0
const JUMP := 4.5
const GRAVITY := 12.0


func _physics_process(delta: float) -> void:
\tvelocity.y -= GRAVITY * delta
\tvar input := Vector3(
\t\tInput.get_axis("ui_left", "ui_right"), 0.0,
\t\tInput.get_axis("ui_up", "ui_down"))
\tvelocity.x = input.x * SPEED
\tvelocity.z = input.z * SPEED
\tif is_on_floor() and Input.is_action_just_pressed("ui_accept"):
\t\tvelocity.y = JUMP
\tmove_and_slide()
"""

COIN = """extends Area3D

signal collected


func _ready() -> void:
\tbody_entered.connect(_on_body_entered)


func _on_body_entered(_body: Node3D) -> void:
\tcollected.emit()
\tqueue_free()
"""

HUD = """extends CanvasLayer

var score := 0

@onready var label: Label = $Score


func add_point() -> void:
\tscore += 1
\tlabel.text = str(score)
\tprint("SCORE ", score)
"""

rows = []


def rec(name, ok, detail="", ms=0):
    rows.append((name, "OK" if ok else "FAIL", ms, str(detail)[:150]))
    print(f"  {'OK  ' if ok else 'FAIL'} {name} ({ms} ms) {'' if ok else detail}", flush=True)


def setup():
    if WORK.exists():
        shutil.rmtree(WORK, ignore_errors=True)
    for d in ("agentd", "scenes", "scripts", "art"):
        (PROJECT / d).mkdir(parents=True)
    shutil.copy(ROOT / "daemon" / "agentd.gd", PROJECT / "agentd" / "agentd.gd")
    (PROJECT / "project.godot").write_text(
        'config_version=5\n\n[application]\nconfig/name="Cookbook"\n'
        'run/main_scene="res://scenes/main.tscn"\n'
        'config/features=PackedStringArray("4.7", "Forward Plus")\n', encoding="utf-8")
    (PROJECT / "scenes" / "main.tscn").write_text(
        '[gd_scene format=3]\n\n[node name="Main" type="Node3D"]\n', encoding="utf-8")


def wait_ready(timeout=90):
    end = time.time() + timeout
    while time.time() < end:
        try:
            socket.create_connection(("127.0.0.1", PORT), timeout=1).close()
            return True
        except OSError:
            time.sleep(0.2)
    return False


def main():
    setup()
    log = LOG.open("w", encoding="utf-8")
    proc = subprocess.Popen(
        [GODOT, "--headless", "--path", str(PROJECT), "--script", "res://agentd/agentd.gd"],
        stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL)
    try:
        if not wait_ready():
            raise RuntimeError("daemon never opened the port\n"
                               + LOG.read_text("utf-8", "replace")[:1500])
        c = Agentd(port=PORT, token=token_from_log(LOG, timeout=40), timeout=180)

        for name, body in (("player.gd", PLAYER), ("coin.gd", COIN), ("hud.gd", HUD)):
            r = c.call("write", {"path": "res://scripts/" + name, "text": body})
            if not r.get("ok"):
                raise RuntimeError(f"write {name} failed: {r}")

        floor = {"op": "add_node", "parent": ".", "type": "StaticBody3D", "name": "Floor",
                 "props": {"position": [0, -0.5, 0]}}
        t = time.time()
        r = c.call("edit", {"scene": "res://scenes/main.tscn", "ops": [
            floor,
            {"op": "add_node", "parent": "Floor", "type": "CollisionShape3D", "name": "Shape"},
            {"op": "set_resource", "node": "Floor/Shape", "prop": "shape",
             "preset": "box_shape", "size": [40, 1, 40]},
            {"op": "add_node", "parent": "Floor", "type": "MeshInstance3D", "name": "Body"},
            {"op": "set_resource", "node": "Floor/Body", "prop": "mesh",
             "preset": "box_mesh", "size": [40, 1, 40]},
        ]})
        rec("recipe: solid floor", r.get("ok") is True, r.get("failed_at"),
            int((time.time() - t) * 1000))

        t = time.time()
        r = c.call("edit", {"scene": "res://scenes/main.tscn", "ops": [
            {"op": "add_node", "parent": ".", "type": "CharacterBody3D", "name": "Player",
             "props": {"position": [0, 3, 0]}},
            {"op": "add_node", "parent": "Player", "type": "CollisionShape3D", "name": "Shape"},
            {"op": "set_resource", "node": "Player/Shape", "prop": "shape",
             "preset": "capsule_shape", "radius": 0.4, "height": 1.8},
            {"op": "add_node", "parent": "Player", "type": "MeshInstance3D", "name": "Body"},
            {"op": "set_resource", "node": "Player/Body", "prop": "mesh",
             "preset": "box_mesh", "size": [0.8, 1.8, 0.8]},
            {"op": "set_script", "node": "Player", "script": "res://scripts/player.gd"},
            {"op": "add_group", "node": "Player", "group": "player"},
        ]})
        rec("recipe: player", r.get("ok") is True, r.get("failed_at"),
            int((time.time() - t) * 1000))

        t = time.time()
        r = c.call("edit", {"scene": "res://scenes/main.tscn", "ops": [
            {"op": "add_node", "parent": ".", "type": "Area3D", "name": "Coin",
             "props": {"position": [2, 1, 0]}},
            {"op": "add_node", "parent": "Coin", "type": "CollisionShape3D", "name": "Shape"},
            {"op": "set_resource", "node": "Coin/Shape", "prop": "shape",
             "preset": "sphere_shape", "radius": 0.4},
            {"op": "add_node", "parent": "Coin", "type": "MeshInstance3D", "name": "Body"},
            {"op": "set_resource", "node": "Coin/Body", "prop": "mesh",
             "preset": "sphere_mesh", "radius": 0.4, "height": 0.8},
            {"op": "set_resource", "node": "Coin/Body", "prop": "material_override",
             "preset": "standard_material", "albedo": [1, 0.85, 0.2],
             "emission": [1, 0.7, 0], "emission_energy": 1.5},
            {"op": "add_group", "node": "Coin", "group": "pickups"},
            {"op": "set_script", "node": "Coin", "script": "res://scripts/coin.gd"},
        ]})
        rec("recipe: pickup", r.get("ok") is True, r.get("failed_at"),
            int((time.time() - t) * 1000))

        t = time.time()
        r = c.call("edit", {"scene": "res://scenes/main.tscn", "ops": [
            {"op": "add_node", "parent": ".", "type": "CanvasLayer", "name": "Hud"},
            {"op": "add_node", "parent": "Hud", "type": "Label", "name": "Score",
             "props": {"text": "0"}},
            {"op": "set_script", "node": "Hud", "script": "res://scripts/hud.gd"},
            {"op": "connect", "from": "Coin", "signal": "collected", "to": "Hud",
             "method": "add_point"},
        ]})
        rec("recipe: hud wired by signal", r.get("ok") is True, r.get("failed_at"),
            int((time.time() - t) * 1000))

        t = time.time()
        r = c.call("check", {})
        rec("cookbook scripts parse", r.get("ok") is True,
            {"failures": r.get("failures"), "checked": r.get("checked")},
            int((time.time() - t) * 1000))

        t = time.time()
        r = c.call("run", {"scene": "res://scenes/main.tscn", "frames": 150, "physics": True})
        bodies = {b["p"]: b for b in r.get("bodies", [])}
        player = bodies.get("Player", {})
        y = (player.get("pos") or [0, -99, 0])[1]
        rec("recipe: player lands on the floor",
            r.get("ok") is True and player.get("floor") is True and 0.5 <= y <= 1.4,
            {"y": y, "floor": player.get("floor"), "bodies": list(bodies)},
            int((time.time() - t) * 1000))

        r = c.call("query", {"scene": "res://scenes/main.tscn", "props": ["layers"],
                             "where": {"layers": ">=4"}})
        rec("cookbook query filters layers", r.get("ok") is True, r.get("matched"))

        r = c.call("query", {"scene": "res://scenes/main.tscn", "type": "CollisionShape3D"})
        rec("cookbook query finds shapes",
            r.get("ok") is True and r.get("matched") == 3, {"matched": r.get("matched")})

        t = time.time()
        r = c.call("write", {"path": "res://scripts/player.gd", "mode": "patch",
                             "old": "const SPEED := 6.0", "text": "const SPEED := 9.0"})
        rec("cookbook patch one line", r.get("ok") is True
            and "SPEED := 9.0" in (PROJECT / "scripts" / "player.gd").read_text(encoding="utf-8"),
            r.get("error"), int((time.time() - t) * 1000))

        r = c.call("edit", {"scene": "res://scenes/main.tscn", "dry_run": True, "ops": [
            {"op": "add_node", "parent": "Player", "type": "Camera3D", "name": "Cam"}]})
        after = c.call("describe", {"scene": "res://scenes/main.tscn"})
        cam = [n for n in after.get("nodes", []) if n.get("p") == "Player/Cam"]
        rec("cookbook dry_run does not save", r.get("ok") is True and not cam,
            {"diff": len(r.get("diff", [])), "camera": bool(cam)})

        t = time.time()
        c.call("tx", {"action": "checkpoint", "tag": "before-tuning"})
        c.call("edit", {"scene": "res://scenes/main.tscn", "ops": [
            {"op": "remove_node", "node": "Floor"}]})
        gone = c.call("describe", {"scene": "res://scenes/main.tscn"}).get("count")
        c.call("tx", {"action": "rollback"})
        back = c.call("describe", {"scene": "res://scenes/main.tscn"}).get("count")
        rec("cookbook checkpoint + rollback", gone < back,
            {"after_remove": gone, "after_rollback": back}, int((time.time() - t) * 1000))

        c.call("shutdown")
        c.close()
    finally:
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
        log.close()

    print("\n=== SUMMARY ===")
    for name, status, ms, detail in rows:
        print(f"{status:4} {name:40} {ms:>6} ms  {'' if status == 'OK' else detail}")
    ok = [r for r in rows if r[1] == "OK"]
    print(f"\n{len(ok)}/{len(rows)} cookbook checks passed")
    return 0 if len(ok) == len(rows) else 1


if __name__ == "__main__":
    sys.exit(main())
