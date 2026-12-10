"""Bench Arena: a small game built through agentd, used as the benchmark workload.

The arena has a floor, an auto-walking player, 12 pickups wired to a HUD, four chasers and a
configurable pile of stacked crates. Nothing is random and the clock is fixed, so a run is
reproducible: the player clears every pickup by frame ~700 whatever the crate count.

    set GODOT_EXE=C:\\path\\to\\Godot_v4.7.2-stable_win64_console.exe
    python benchmarks/game/bench.py                      # tiers 27 / 125 / 343
    python benchmarks/game/bench.py --tiers 27 --frames 800

Each tier reports build cost through the op pipeline, and run cost through agentd against the same
game started as a one-shot process.
"""
import argparse
import json
import math
import os
import shutil
import socket
import statistics
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
sys.path.insert(0, str(ROOT / "daemon"))
from agentd_client import Agentd, token_from_log  # noqa: E402

GODOT = os.environ.get("GODOT_EXE", "godot")
WORK = Path(os.environ.get("TEMP", ".")) / "agentd_arena"
PORT = 9701

ROUTE = [(6, 6), (6, -6), (-6, -6), (-6, 6)]
COIN_AT = [3, 6, 9]  # metres along each leg

CRATE_STUB = '[gd_scene format=3]\n\n[node name="Crate" type="RigidBody3D"]\n'
COIN_STUB = '[gd_scene format=3]\n\n[node name="Coin" type="Area3D"]\n'
MAIN_STUB = '[gd_scene format=3]\n\n[node name="Arena" type="Node3D"]\n'


def coin_positions():
    out = []
    for i, (ax, az) in enumerate(ROUTE):
        bx, bz = ROUTE[(i + 1) % len(ROUTE)]
        dx, dz = bx - ax, bz - az
        length = math.hypot(dx, dz)
        for d in COIN_AT:
            t = d / length
            out.append((round(ax + dx * t, 3), 1.0, round(az + dz * t, 3)))
    return out


class Project:
    def __init__(self, name):
        self.dir = WORK / name
        self.project = self.dir / "project"

    def make(self):
        if self.dir.exists():
            shutil.rmtree(self.dir, ignore_errors=True)
        for d in ("agentd", "scenes", "scripts", "prefabs"):
            (self.project / d).mkdir(parents=True)
        shutil.copy(ROOT / "daemon" / "agentd.gd", self.project / "agentd" / "agentd.gd")
        (self.project / "project.godot").write_text(
            'config_version=5\n\n[application]\nconfig/name="BenchArena"\n'
            'run/main_scene="res://scenes/arena.tscn"\n'
            'config/features=PackedStringArray("4.7", "Forward Plus")\n', encoding="utf-8")
        (self.project / "scenes" / "arena.tscn").write_text(MAIN_STUB, encoding="utf-8")
        (self.project / "prefabs" / "crate.tscn").write_text(CRATE_STUB, encoding="utf-8")
        (self.project / "prefabs" / "coin.tscn").write_text(COIN_STUB, encoding="utf-8")

    def start(self):
        log = (self.dir / "daemon.log").open("w", encoding="utf-8")
        proc = subprocess.Popen(
            [GODOT, "--headless", "--path", str(self.project),
             "--script", "res://agentd/agentd.gd"],
            stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL)
        if not wait_ready():
            raise RuntimeError("daemon never opened the port\n"
                               + (self.dir / "daemon.log").read_text("utf-8", "replace")[:1500])
        return proc, log

    def oneshot(self, frames):
        t = time.perf_counter()
        proc = subprocess.run(
            [GODOT, "--headless", "--path", str(self.project),
             "--quit-after", str(frames), "--fixed-fps", "60"],
            capture_output=True, text=True, timeout=600)
        return (time.perf_counter() - t) * 1000.0, proc.stdout + proc.stderr


def wait_ready(timeout=90):
    end = time.time() + timeout
    while time.time() < end:
        try:
            socket.create_connection(("127.0.0.1", PORT), timeout=1).close()
            return True
        except OSError:
            time.sleep(0.2)
    return False


def build(c, crates):
    """Build the whole arena through daemon verbs. Returns (ops applied, build ms, stats)."""
    t0 = time.perf_counter()
    ops = 0
    for name in ("player", "coin", "hud", "enemy", "arena"):
        r = c.call("write", {"path": f"res://scripts/{name}.gd",
                             "text": (HERE / "scripts" / f"{name}.gd").read_text(encoding="utf-8")})
        if not r.get("ok"):
            raise RuntimeError(f"write {name}.gd failed: {r}")

    r = c.call("edit", {"scene": "res://prefabs/crate.tscn", "ops": [
        {"op": "set_prop", "node": ".", "props": {"collision_layer": 4, "collision_mask": 5}},
        {"op": "add_node", "parent": ".", "type": "CollisionShape3D", "name": "Shape"},
        {"op": "set_resource", "node": "Shape", "prop": "shape",
         "preset": "box_shape", "size": [1, 1, 1]},
        {"op": "add_node", "parent": ".", "type": "MeshInstance3D", "name": "Mesh"},
        {"op": "set_resource", "node": "Mesh", "prop": "mesh",
         "preset": "box_mesh", "size": [1, 1, 1]},
        {"op": "add_group", "node": ".", "group": "crates"},
    ]})
    if not r.get("ok"):
        raise RuntimeError(f"crate prefab failed: {r.get('failed_at')}")
    ops += 6

    r = c.call("edit", {"scene": "res://prefabs/coin.tscn", "ops": [
        {"op": "set_prop", "node": ".", "props": {"collision_layer": 2, "collision_mask": 1}},
        {"op": "add_node", "parent": ".", "type": "CollisionShape3D", "name": "Shape"},
        {"op": "set_resource", "node": "Shape", "prop": "shape",
         "preset": "sphere_shape", "radius": 0.5},
        {"op": "add_node", "parent": ".", "type": "MeshInstance3D", "name": "Body"},
        {"op": "set_resource", "node": "Body", "prop": "mesh",
         "preset": "sphere_mesh", "radius": 0.5, "height": 1.0},
        {"op": "set_resource", "node": "Body", "prop": "material_override",
         "preset": "standard_material", "albedo": [1, 0.85, 0.2],
         "emission": [1, 0.7, 0], "emission_energy": 1.5},
        {"op": "set_script", "node": ".", "script": "res://scripts/coin.gd"},
        {"op": "add_group", "node": ".", "group": "pickups"},
    ]})
    if not r.get("ok"):
        raise RuntimeError(f"coin prefab failed: {r.get('failed_at')}")
    ops += 8

    arena_ops = [
        {"op": "add_node", "parent": ".", "type": "StaticBody3D", "name": "Floor",
         "props": {"position": [0, -0.5, 0]}},
        {"op": "add_node", "parent": "Floor", "type": "CollisionShape3D", "name": "Shape"},
        {"op": "set_resource", "node": "Floor/Shape", "prop": "shape",
         "preset": "box_shape", "size": [60, 1, 60]},
        {"op": "add_node", "parent": "Floor", "type": "MeshInstance3D", "name": "Body"},
        {"op": "set_resource", "node": "Floor/Body", "prop": "mesh",
         "preset": "box_mesh", "size": [60, 1, 60]},

        {"op": "add_node", "parent": ".", "type": "CharacterBody3D", "name": "Player",
         "props": {"position": [ROUTE[0][0], 0.2, ROUTE[0][1]],
                   "collision_layer": 1, "collision_mask": 1}},
        {"op": "add_node", "parent": "Player", "type": "CollisionShape3D", "name": "Shape"},
        {"op": "set_resource", "node": "Player/Shape", "prop": "shape",
         "preset": "capsule_shape", "radius": 0.4, "height": 1.8},
        {"op": "add_node", "parent": "Player", "type": "MeshInstance3D", "name": "Body"},
        {"op": "set_resource", "node": "Player/Body", "prop": "mesh",
         "preset": "box_mesh", "size": [0.8, 1.8, 0.8]},
        {"op": "set_script", "node": "Player", "script": "res://scripts/player.gd"},
        {"op": "add_group", "node": "Player", "group": "player"},

        {"op": "add_node", "parent": ".", "type": "CanvasLayer", "name": "Hud"},
        {"op": "add_node", "parent": "Hud", "type": "Label", "name": "Score",
         "props": {"text": "SCORE 0"}},
        {"op": "set_script", "node": "Hud", "script": "res://scripts/hud.gd"},

        {"op": "add_node", "parent": ".", "type": "Node3D", "name": "Coins"},
        {"op": "add_node", "parent": ".", "type": "Node3D", "name": "Crates"},
        {"op": "add_node", "parent": ".", "type": "Node3D", "name": "Enemies"},
    ]
    coin_paths = []
    for i, (x, y, z) in enumerate(coin_positions()):
        arena_ops.append({"op": "instance_node", "parent": "Coins",
                          "scene": "res://prefabs/coin.tscn", "name": f"Coin{i}",
                          "props": {"position": [x, y, z]}})
        coin_paths.append(f"Coins/Coin{i}")

    side = max(1, round(crates ** (1.0 / 3.0)))
    made = 0
    for ix in range(side):
        for iy in range(side):
            for iz in range(side):
                if made >= crates:
                    break
                arena_ops.append({"op": "instance_node", "parent": "Crates",
                                  "scene": "res://prefabs/crate.tscn", "name": f"Crate{made}",
                                  "props": {"position": [-18 + ix * 1.05,
                                                         0.55 + iy * 1.05,
                                                         -1 + iz * 1.05]}})
                made += 1

    for i, (x, z) in enumerate([(10, 10), (10, -10), (-10, -10), (-10, 10)]):
        arena_ops += [
            {"op": "add_node", "parent": "Enemies", "type": "CharacterBody3D",
             "name": f"Enemy{i}",
             "props": {"position": [x, 0.2, z], "collision_layer": 8, "collision_mask": 0}},
            {"op": "add_node", "parent": f"Enemies/Enemy{i}", "type": "CollisionShape3D",
             "name": "Shape"},
            {"op": "set_resource", "node": f"Enemies/Enemy{i}/Shape", "prop": "shape",
             "preset": "capsule_shape", "radius": 0.4, "height": 1.8},
            {"op": "add_node", "parent": f"Enemies/Enemy{i}", "type": "MeshInstance3D",
             "name": "Body"},
            {"op": "set_resource", "node": f"Enemies/Enemy{i}/Body", "prop": "mesh",
             "preset": "box_mesh", "size": [0.8, 1.8, 0.8]},
            {"op": "set_script", "node": f"Enemies/Enemy{i}", "script": "res://scripts/enemy.gd"},
        ]

    for path in coin_paths:
        arena_ops.append({"op": "connect", "from": path, "signal": "collected",
                          "to": "Hud", "method": "add_point"})

    arena_ops.append({"op": "set_script", "node": ".", "script": "res://scripts/arena.gd"})

    r = c.call("edit", {"scene": "res://scenes/arena.tscn", "ops": arena_ops})
    if not r.get("ok"):
        raise RuntimeError(f"arena build failed at op: {r.get('failed_at')}")
    ops += len(arena_ops)

    return (time.perf_counter() - t0) * 1000.0, ops


def parse(out):
    scores = [ln for ln in out if ln.strip().startswith("SCORE ")]
    cleared = [ln for ln in out if "ARENA cleared" in ln]
    arena = [ln for ln in out if ln.startswith("ARENA coins")]
    return {"score": len(scores), "cleared": bool(cleared), "arena": arena[:1]}


def run_tier(crates, frames, seed_dir=None):
    print(f"\n=== tier: {crates} crates ===", flush=True)
    proj = Project(f"tier{crates}")
    proj.make()
    proc, log = proj.start()
    try:
        c = Agentd(port=PORT, token=token_from_log(proj.dir / "daemon.log", timeout=40),
                   timeout=600)
        build_ms, ops = build(c, crates)

        desc = c.call("describe", {"scene": "res://scenes/arena.tscn"})
        if not desc.get("ok"):
            raise RuntimeError(f"describe failed: {desc}")
        nodes = desc["count"]

        t = time.perf_counter()
        chk = c.call("check", {})
        check_ms = (time.perf_counter() - t) * 1000.0
        if not chk.get("ok"):
            raise RuntimeError(f"check failed: {chk.get('failures')}")

        t = time.perf_counter()
        r = c.call("run", {"frames": frames})
        run_ms = (time.perf_counter() - t) * 1000.0
        got = parse(r.get("output", []))

        t = time.perf_counter()
        phys = c.call("run", {"frames": frames, "physics": True})
        phys_ms = (time.perf_counter() - t) * 1000.0
        bodies = {b["p"]: b for b in phys.get("bodies", [])}
        player = bodies.get("Player", {})
        crate_bodies = [b for p, b in bodies.items() if p.startswith("Crates/")]

        c.call("shutdown")
        c.close()
    finally:
        try:
            proc.wait(timeout=15)
        except subprocess.TimeoutExpired:
            proc.kill()
        log.close()

    oneshot_ms, out_text = proj.oneshot(frames)
    base = parse(out_text.splitlines())

    size_kb = (proj.project / "scenes" / "arena.tscn").stat().st_size / 1024.0
    row = {
        "crates": crates, "nodes": nodes, "ops": ops, "scene_kb": round(size_kb, 1),
        "build_ms": round(build_ms), "check_ms": round(check_ms),
        "run_ms": round(run_ms), "phys_ms": round(phys_ms), "oneshot_ms": round(oneshot_ms),
        "score": got["score"], "cleared": got["cleared"],
        "bodies": len(bodies), "crate_bodies": len(crate_bodies),
        "on_floor": bool(player.get("floor")),
        "crate_y_min": round(min((b["pos"][1] for b in crate_bodies), default=0), 2),
        "crate_y_max": round(max((b["pos"][1] for b in crate_bodies), default=0), 2),
        "baseline_score": base["score"], "baseline_cleared": base["cleared"],
    }
    print(f"  built {row['nodes']} nodes from {ops} ops in {build_ms:.0f} ms "
          f"({size_kb:.0f} KB scene)", flush=True)
    print(f"  check {check_ms:.0f} ms | run {run_ms:.0f} ms | physics {phys_ms:.0f} ms | "
          f"one-shot process {oneshot_ms:.0f} ms", flush=True)
    print(f"  score {row['score']}/12 cleared={row['cleared']} on_floor={row['on_floor']} "
          f"crate_y {row['crate_y_min']}..{row['crate_y_max']}", flush=True)
    return row


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--tiers", default="27,125,343")
    ap.add_argument("--frames", type=int, default=800)
    args = ap.parse_args()
    tiers = [int(x) for x in args.tiers.split(",") if x.strip()]

    WORK.mkdir(parents=True, exist_ok=True)
    rows = []
    failures = []
    for crates in tiers:
        row = run_tier(crates, args.frames)
        rows.append(row)
        if row["score"] != 12:
            failures.append(f"{crates}: score {row['score']}/12")
        if not row["cleared"]:
            failures.append(f"{crates}: arena never cleared")
        if row["baseline_score"] != row["score"]:
            failures.append(f"{crates}: one-shot score {row['baseline_score']} != {row['score']}")
        if not row["on_floor"]:
            failures.append(f"{crates}: player not on floor")
        if row["crate_bodies"] != crates:
            failures.append(f"{crates}: {row['crate_bodies']} crate bodies")
        if not (0.0 <= row["crate_y_min"] and row["crate_y_max"] < crates + 2):
            failures.append(f"{crates}: crate heights {row['crate_y_min']}..{row['crate_y_max']}")

    print("\n=== results ===")
    print("| Crates | Nodes | Scene | Ops | Build | Check | run via agentd | one-shot process "
          "| Speed-up | Score |")
    print("|---|---|---|---|---|---|---|---|---|---|")
    for r in rows:
        print(f"| {r['crates']} | {r['nodes']} | {r['scene_kb']:.0f} KB | {r['ops']} | "
              f"{r['build_ms']} ms | {r['check_ms']} ms | {r['run_ms']} ms | "
              f"{r['oneshot_ms']} ms | {r['oneshot_ms'] / r['run_ms']:.1f}x | "
              f"{r['score']}/12 |")

    (WORK / "results.json").write_text(json.dumps(rows, indent=2), encoding="utf-8")
    print(f"\nwrote {WORK / 'results.json'}")

    if failures:
        print("\nFAIL")
        for f in failures:
            print(f"  {f}")
        return 1
    print("\nPASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
