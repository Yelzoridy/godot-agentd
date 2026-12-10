"""Before/after benchmark: spawn-per-call vs a warm agentd session.

Both sides do the same work on the same project. "Before" starts a fresh engine process for every
action, which is what a tool that shells out to Godot has to do. "After" talks to one long-lived
process.

    set GODOT_EXE=C:\\path\\to\\Godot_v4.7.2-stable_win64_console.exe
    python benchmarks/compare.py [--repeats 5]
"""
import argparse
import json
import os
import shutil
import socket
import statistics
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "daemon"))
from agentd_client import Agentd, token_from_log  # noqa: E402

GODOT = os.environ.get("GODOT_EXE", "godot")
WORK = Path(os.environ.get("TEMP", ".")) / "agentd_bench"
PROJECT = WORK / "project"
LOG = WORK / "daemon.log"
PORT = 9701

BASE_SCENE = '[gd_scene format=3]\n\n[node name="Main" type="Node3D"]\n'

_LEVEL = ['[gd_scene format=3]', '', '[node name="Main" type="Node3D"]', '']
for _i in range(6):
    _LEVEL += [
        f'[node name="Block{_i}" type="StaticBody3D" parent="."]',
        f'transform = Transform3D(1, 0, 0, 0, 1, 0, 0, 0, 1, {_i}, 0, 0)',
        '',
        f'[node name="Shape" type="CollisionShape3D" parent="Block{_i}"]',
        '',
        f'[node name="Mesh" type="MeshInstance3D" parent="Block{_i}"]',
        '',
    ]
LEVEL = "\n".join(_LEVEL)

SCRIPT = """extends Node

const SPEED := 10


func _ready() -> void:
\tpass
"""

DESCRIBE_PROBE = """extends SceneTree

func _initialize() -> void:
	var ps: PackedScene = load("res://scenes/main.tscn")
	var root: Node = ps.instantiate()
	var out: Array = []
	_walk(root, root, out)
	print("RESULT nodes=%d" % out.size())
	root.free()
	quit(0)


func _walk(n: Node, root: Node, out: Array) -> void:
	var p := "." if n == root else String(root.get_path_to(n))
	out.append(p + "|" + n.get_class())
	for c in n.get_children():
		_walk(c, root, out)
"""

EDIT_PROBE = """extends SceneTree

const COUNT := __COUNT__

func _initialize() -> void:
	var ps: PackedScene = load("res://scenes/main.tscn")
	var root: Node = ps.instantiate()
	for i in COUNT:
		var made := Node3D.new()
		made.name = "Marker%d" % i
		made.position = Vector3(i, 1, 0)
		root.add_child(made)
		made.owner = root
	var packed := PackedScene.new()
	packed.pack(root)
	ResourceSaver.save(packed, "res://scenes/main.tscn")
	root.free()
	quit(0)
"""

QUERY_PROBE = """extends SceneTree

func _initialize() -> void:
	var ps: PackedScene = load("res://scenes/main.tscn")
	var root: Node = ps.instantiate()
	var hits: Array = []
	_walk(root, root, hits)
	print("RESULT matched=%d" % hits.size())
	root.free()
	quit(0)


func _walk(n: Node, root: Node, hits: Array) -> void:
	if n.get_class().begins_with("Collision"):
		hits.append(n.name)
	for c in n.get_children():
		_walk(c, root, hits)
"""

rows = []


def record(name, before, after, note=""):
    speed = (before / after) if after else 0.0
    rows.append({"op": name, "before": before, "after": after, "speedup": speed, "note": note})
    print(f"  {name:34} before {before:9.1f} ms   after {after:7.1f} ms   {speed:6.1f}x",
          flush=True)


def setup():
    if WORK.exists():
        shutil.rmtree(WORK, ignore_errors=True)
    for d in ("agentd", "scenes", "scripts", "bench"):
        (PROJECT / d).mkdir(parents=True)
    shutil.copy(ROOT / "daemon" / "agentd.gd", PROJECT / "agentd" / "agentd.gd")
    (PROJECT / "project.godot").write_text(
        'config_version=5\n\n[application]\nconfig/name="Bench"\n'
        'run/main_scene="res://scenes/main.tscn"\n'
        'config/features=PackedStringArray("4.7", "Forward Plus")\n', encoding="utf-8")
    for i in range(3):
        (PROJECT / "scripts" / f"s{i}.gd").write_text(SCRIPT, encoding="utf-8")
    (PROJECT / "bench" / "describe.gd").write_text(DESCRIBE_PROBE, encoding="utf-8")
    (PROJECT / "bench" / "edit1.gd").write_text(EDIT_PROBE.replace("__COUNT__", "1"),
                                                   encoding="utf-8")
    (PROJECT / "bench" / "edit19.gd").write_text(EDIT_PROBE.replace("__COUNT__", "19"),
                                                    encoding="utf-8")
    (PROJECT / "bench" / "query.gd").write_text(QUERY_PROBE, encoding="utf-8")
    reset_scene()


def reset_scene(scene=LEVEL):
    (PROJECT / "scenes" / "main.tscn").write_text(scene, encoding="utf-8")


def godot(args, timeout=180):
    """One fresh engine process, exactly what a per-call tool has to do."""
    t = time.perf_counter()
    subprocess.run([GODOT, "--headless", "--path", str(PROJECT)] + args,
                   capture_output=True, text=True, timeout=timeout)
    return (time.perf_counter() - t) * 1000.0


def before_median(fn, repeats):
    return statistics.median([fn() for _ in range(repeats)])


def after_median(fn, repeats):
    samples = []
    for _ in range(repeats):
        t = time.perf_counter()
        out = fn()
        samples.append((time.perf_counter() - t) * 1000.0)
        if isinstance(out, dict) and out.get("ok") is False:
            raise RuntimeError(f"daemon call failed: {out}")
    return statistics.median(samples)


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
    ap = argparse.ArgumentParser()
    ap.add_argument("--repeats", type=int, default=5)
    args = ap.parse_args()
    n = args.repeats

    setup()

    print("measuring engine boot ...", flush=True)
    boot_ms = statistics.median([godot(["--quit-after", "2"]) for _ in range(n)])

    print("starting daemon ...", flush=True)
    log = LOG.open("w", encoding="utf-8")
    t0 = time.perf_counter()
    proc = subprocess.Popen(
        [GODOT, "--headless", "--path", str(PROJECT), "--script", "res://agentd/agentd.gd"],
        stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL)
    try:
        if not wait_ready():
            raise RuntimeError("daemon never opened the port\n"
                               + LOG.read_text("utf-8", "replace")[:1500])
        token = token_from_log(LOG, timeout=40)
        start_ms = (time.perf_counter() - t0) * 1000.0
        c = Agentd(port=PORT, token=token, timeout=300)

        t = time.perf_counter()
        c.call("ping")
        first_call_ms = (time.perf_counter() - t) * 1000.0

        print(f"\nengine boot {boot_ms:.0f} ms | daemon start {start_ms:.0f} ms | "
              f"first call {first_call_ms:.0f} ms\n")

        def b_describe():
            reset_scene()
            return godot(["--script", "res://bench/describe.gd"])

        def b_query():
            reset_scene()
            return godot(["--script", "res://bench/query.gd"])

        def b_edit(probe):
            reset_scene()
            return godot(["--script", f"res://bench/{probe}"])

        def b_check():
            total = 0.0
            for i in range(3):
                total += godot(["--check-only", "--script", f"res://scripts/s{i}.gd"])
            return total

        def b_run(frames=240):
            reset_scene()
            return godot(["--quit-after", str(frames), "--fixed-fps", "60"])

        record("describe a 19-node scene", before_median(b_describe, n),
               after_median(lambda: c.call("describe", {"scene": "res://scenes/main.tscn"}), n))

        record("query nodes by class prefix", before_median(b_query, n),
               after_median(lambda: c.call("query", {"scene": "res://scenes/main.tscn",
                                                    "type": "Collision"}), n))

        record("edit 1 node + save", before_median(lambda: b_edit("edit1.gd"), n),
               after_median(lambda: c.call("edit", {"scene": "res://scenes/main.tscn", "ops": [
                   {"op": "add_node", "parent": ".", "type": "Node3D", "name": "Marker0",
                    "props": {"position": [0, 1, 0]}}]}), n))

        record("edit 19 nodes in one batch", before_median(lambda: b_edit("edit19.gd"), n),
               after_median(lambda: c.call("edit", {"scene": "res://scenes/main.tscn", "ops": [
                   {"op": "add_node", "parent": ".", "type": "Node3D", "name": f"Marker{i}",
                    "props": {"position": [i, 1, 0]}} for i in range(19)]}), n))

        record("check 3 scripts", before_median(b_check, max(3, n // 2)),
               after_median(lambda: c.call("check", {}), n))

        record("run 240 frames", before_median(lambda: b_run(240), max(3, n // 2)),
               after_median(lambda: c.call("run", {"frames": 240}), n))

        # One process per node is what a naive per-call agent does. Measure 5 boots and
        # extrapolate to 19 instead of paying 19 boots per repeat.
        single = before_median(lambda: b_edit("edit1.gd"), 5)
        record("19 nodes, one process per node", single * 19,
               after_median(lambda: c.call("edit", {"scene": "res://scenes/main.tscn", "ops": [
                   {"op": "add_node", "parent": ".", "type": "Node3D", "name": f"Solo{i}"}
                   for i in range(19)]}), n),
               "extrapolated from 5 single-op boots")

        session = ["describe", "query", "edit", "describe", "edit", "check", "run", "describe"]

        def s_before():
            reset_scene()
            t = time.perf_counter()
            for kind in session:
                if kind == "describe":
                    godot(["--script", "res://bench/describe.gd"])
                elif kind == "query":
                    godot(["--script", "res://bench/query.gd"])
                elif kind == "edit":
                    godot(["--script", "res://bench/edit1.gd"])
                elif kind == "check":
                    for i in range(3):
                        godot(["--check-only", "--script", f"res://scripts/s{i}.gd"])
                else:
                    godot(["--quit-after", "60", "--fixed-fps", "60"])
            return (time.perf_counter() - t) * 1000.0

        def s_after():
            reset_scene()
            t = time.perf_counter()
            for kind in session:
                if kind == "describe":
                    c.call("describe", {"scene": "res://scenes/main.tscn"})
                elif kind == "query":
                    c.call("query", {"scene": "res://scenes/main.tscn", "type": "Collision"})
                elif kind == "edit":
                    c.call("edit", {"scene": "res://scenes/main.tscn", "ops": [
                        {"op": "add_node", "parent": ".", "type": "Node3D", "name": "Sess"}]})
                elif kind == "check":
                    c.call("check", {})
                else:
                    c.call("run", {"frames": 60})
            return (time.perf_counter() - t) * 1000.0

        record("8-step agent session", before_median(s_before, max(2, n // 2)),
               after_median(s_after, n))

        c.call("shutdown")
        c.close()
    finally:
        try:
            proc.wait(timeout=15)
        except subprocess.TimeoutExpired:
            proc.kill()
        log.close()

    print("\n=== markdown ===")
    print("| Operation | Per-call process | Warm agentd | Speed-up |")
    print("|---|---|---|---|")
    for r in rows:
        print(f"| {r['op']} | {r['before']:.0f} ms | {r['after']:.0f} ms | "
              f"{r['speedup']:.0f}x |")
    print(f"\nengine boot {boot_ms:.0f} ms, daemon start {start_ms:.0f} ms, "
          f"first call {first_call_ms:.0f} ms")

    cheapest = min(rows, key=lambda r: r["before"] - r["after"])
    delta = cheapest["before"] - cheapest["after"]
    if delta > 0:
        print(f"break-even on the cheapest op ({cheapest['op']}): "
              f"{start_ms / delta:.1f} calls to repay the {start_ms:.0f} ms start")

    (WORK / "results.json").write_text(json.dumps(
        {"rows": rows, "boot_ms": boot_ms, "start_ms": start_ms,
         "first_call_ms": first_call_ms}, indent=2), encoding="utf-8")
    print(f"wrote {WORK / 'results.json'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
