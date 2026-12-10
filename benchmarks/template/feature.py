"""Add the same small feature to an official demo three ways and measure it.

The feature: a HUD label that reports how many mobs are alive, driven by a script on a new Label
under a new CanvasLayer in the demo's main scene. It uses the demo's existing `mob` group, so the
only work is a script file plus two scene nodes.

Three ways:

  agentd      one warm daemon, one `write` and one `edit` call
  per-call    the same change applied by a separate engine process per operation
  text        the scene file edited as text, the way most agents do it today

Every way is then verified the same way: run the project headless and look for the feature's
output. A change that is not verified is not the same as a change that works.

    set GODOT_EXE=C:\\path\\to\\Godot_v4.7.2-stable_win64_console.exe
    python benchmarks/template/feature.py --frames 300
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
from agentd_client import Agentd, token_from_log  # noqa: E402
from bench import CACHE, DEMOS, SOURCE, TAG, LICENSE, fetch  # noqa: E402

GODOT = os.environ.get("GODOT_EXE", "godot")
WORK = Path(os.environ.get("TEMP", ".")) / "agentd_feature"
PORT = 9701
DEMO = "squash_the_creeps"

SCRIPT_NAME = "bench_mobcount.gd"
SCRIPT_BODY = """extends Label

## Counts the demo's `mob` group once every 30 physics frames.


func _ready() -> void:
\ttext = "MOBS 0"


func _process(_delta: float) -> void:
\tif Engine.get_physics_frames() % 30 != 0:
\t\treturn
\tvar n: int = get_tree().get_nodes_in_group("mob").size()
\ttext = "MOBS %d" % n
\tprint("MOBCOUNT %d" % n)
"""

# --- the change, expressed per tool ------------------------------------------------------------

AGENTD_OPS = [
    {"op": "add_node", "parent": ".", "type": "CanvasLayer", "name": "BenchHud"},
    {"op": "add_node", "parent": "BenchHud", "type": "Label", "name": "MobCount",
     "props": {"text": "MOBS 0"}},
    {"op": "set_script", "node": "BenchHud/MobCount", "script": "res://" + SCRIPT_NAME},
]

PER_CALL_PROBES = {
    "_percall_1.gd": """extends SceneTree

func _initialize() -> void:
\tvar ps: PackedScene = load("res://Main.tscn")
\tvar root: Node = ps.instantiate()
\tvar hud := CanvasLayer.new()
\thud.name = "BenchHud"
\troot.add_child(hud)
\thud.owner = root
\tvar packed := PackedScene.new()
\tpacked.pack(root)
\tResourceSaver.save(packed, "res://Main.tscn")
\troot.free()
\tquit(0)
""",
    "_percall_2.gd": """extends SceneTree

func _initialize() -> void:
\tvar ps: PackedScene = load("res://Main.tscn")
\tvar root: Node = ps.instantiate()
\tvar hud: Node = root.get_node("BenchHud")
\tvar label := Label.new()
\tlabel.name = "MobCount"
\tlabel.text = "MOBS 0"
\thud.add_child(label)
\tlabel.owner = root
\tvar packed := PackedScene.new()
\tpacked.pack(root)
\tResourceSaver.save(packed, "res://Main.tscn")
\troot.free()
\tquit(0)
""",
    "_percall_3.gd": """extends SceneTree

func _initialize() -> void:
\tvar ps: PackedScene = load("res://Main.tscn")
\tvar root: Node = ps.instantiate()
\tvar label: Node = root.get_node("BenchHud/MobCount")
\tlabel.set_script(load("res://%s"))
\tvar packed := PackedScene.new()
\tpacked.pack(root)
\tResourceSaver.save(packed, "res://Main.tscn")
\troot.free()
\tquit(0)
""" % SCRIPT_NAME,
}

TEXT_BLOCKS = """

[node name="BenchHud" type="CanvasLayer" parent="."]

[node name="MobCount" type="Label" parent="BenchHud"]
offset_right = 220.0
offset_bottom = 40.0
text = "MOBS 0"
script = ExtResource("bench_mobcount")
"""

rows = []


def rec(name, ok, detail="", ms=0):
    rows.append({"way": name, "ok": ok, "ms": ms, "detail": str(detail)[:160]})
    print(f"  {'OK  ' if ok else 'FAIL'} {name} ({ms} ms) {'' if ok else detail}", flush=True)


def wait_ready(timeout=120):
    end = time.time() + timeout
    while time.time() < end:
        try:
            socket.create_connection(("127.0.0.1", PORT), timeout=1).close()
            return True
        except OSError:
            time.sleep(0.2)
    return False


def copy_demo(tag):
    src = CACHE / DEMOS[DEMO]
    if not src.is_dir():
        raise SystemExit(f"missing {src}; run benchmarks/template/bench.py once first")
    dst = WORK / tag
    if dst.exists():
        shutil.rmtree(dst, ignore_errors=True)
    shutil.copytree(src, dst)
    (dst / "agentd").mkdir(exist_ok=True)
    shutil.copy(ROOT / "daemon" / "agentd.gd", dst / "agentd" / "agentd.gd")
    # One-time import, done before anything is measured. Otherwise every way pays it during the
    # verification run and a cold-cache race can look like a broken edit.
    subprocess.run([GODOT, "--headless", "--path", str(dst), "--import"],
                   capture_output=True, text=True, timeout=900)
    return dst


def verify(project, frames):
    """The only thing that proves the feature exists: run it and look at the output."""
    t = time.perf_counter()
    proc = subprocess.run(
        [GODOT, "--headless", "--path", str(project),
         "--quit-after", str(frames), "--fixed-fps", "60"],
        capture_output=True, text=True, timeout=900)
    ms = (time.perf_counter() - t) * 1000.0
    out = proc.stdout + proc.stderr
    counts = []
    for line in out.splitlines():
        line = line.strip()
        if line.startswith("MOBCOUNT "):
            try:
                counts.append(int(line.split()[1]))
            except (IndexError, ValueError):
                pass
    errors = [ln.strip() for ln in out.splitlines()
              if "SCRIPT ERROR" in ln or ln.strip().startswith("ERROR")]
    return {
        "ms": round(ms),
        "exit": proc.returncode,
        "seen": len(counts),
        "max_mobs": max(counts) if counts else 0,
        "errors": errors[:2],
    }


def refusal_check(project):
    """Show that a scene broken by a text edit is rejected when an edit is attempted, not later."""
    log = (WORK / "refusal.log").open("w", encoding="utf-8")
    proc = subprocess.Popen(
        [GODOT, "--headless", "--path", str(project), "--script", "res://agentd/agentd.gd"],
        stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL)
    try:
        if not wait_ready():
            return {"refused": False, "code": "no-daemon"}
        c = Agentd(port=PORT, token=token_from_log(WORK / "refusal.log", timeout=60), timeout=300)
        t = time.perf_counter()
        r = c.call("edit", {"scene": "res://Main.tscn", "ops": [
            {"op": "add_node", "parent": ".", "type": "Node3D", "name": "Marker"}]})
        ms = (time.perf_counter() - t) * 1000.0
        c.call("shutdown")
        c.close()
        return {"refused": r.get("ok") is False, "code": r.get("code"), "ms": round(ms)}
    finally:
        try:
            proc.wait(timeout=15)
        except subprocess.TimeoutExpired:
            proc.kill()
        log.close()


def way_agentd(project, frames):
    log = (WORK / "daemon.log").open("w", encoding="utf-8")
    proc = subprocess.Popen(
        [GODOT, "--headless", "--path", str(project), "--script", "res://agentd/agentd.gd"],
        stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL)
    try:
        if not wait_ready():
            raise RuntimeError("daemon never opened the port")
        c = Agentd(port=PORT, token=token_from_log(WORK / "daemon.log", timeout=60), timeout=900)
        t = time.perf_counter()
        w = c.call("write", {"path": "res://" + SCRIPT_NAME, "text": SCRIPT_BODY})
        e = c.call("edit", {"scene": "res://Main.tscn", "ops": AGENTD_OPS})
        apply_ms = (time.perf_counter() - t) * 1000.0
        c.call("shutdown")
        c.close()
        return apply_ms, {"write": w.get("ok"), "edit": e.get("ok"), "err": e.get("failed_at")}
    finally:
        try:
            proc.wait(timeout=15)
        except subprocess.TimeoutExpired:
            proc.kill()
        log.close()


def way_percall(project, frames):
    t = time.perf_counter()
    (project / SCRIPT_NAME).write_text(SCRIPT_BODY, encoding="utf-8")
    detail = {"probes": 0}
    for name, body in PER_CALL_PROBES.items():
        (project / name).write_text(body, encoding="utf-8")
        subprocess.run([GODOT, "--headless", "--path", str(project), "--script", "res://" + name],
                       capture_output=True, text=True, timeout=300)
        detail["probes"] += 1
        (project / name).unlink(missing_ok=True)
    return (time.perf_counter() - t) * 1000.0, detail


def way_text(project, frames):
    t = time.perf_counter()
    (project / SCRIPT_NAME).write_text(SCRIPT_BODY, encoding="utf-8")
    main = project / "Main.tscn"
    text = main.read_text(encoding="utf-8")
    lines = text.splitlines()

    ext_line = '[ext_resource type="Script" path="res://%s" id="bench_mobcount"]' % SCRIPT_NAME
    last_ext = max(i for i, ln in enumerate(lines) if ln.startswith("[ext_resource"))
    lines.insert(last_ext + 1, ext_line)

    first_conn = next((i for i, ln in enumerate(lines) if ln.startswith("[connection")), None)
    blocks = TEXT_BLOCKS.splitlines()
    if first_conn is None:
        lines.extend(blocks)
    else:
        for offset, block in enumerate(blocks):
            lines.insert(first_conn + offset, block)
    main.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return (time.perf_counter() - t) * 1000.0, {"ext": ext_line[:40]}


def way_text_naive(project, frames):
    """Deliberately missing the ext_resource: the kind of edit that looks fine and is not."""
    t = time.perf_counter()
    (project / SCRIPT_NAME).write_text(SCRIPT_BODY, encoding="utf-8")
    main = project / "Main.tscn"
    lines = main.read_text(encoding="utf-8").splitlines()
    first_conn = next((i for i, ln in enumerate(lines) if ln.startswith("[connection")), None)
    blocks = TEXT_BLOCKS.splitlines()
    if first_conn is None:
        lines.extend(blocks)
    else:
        for offset, block in enumerate(blocks):
            lines.insert(first_conn + offset, block)
    main.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return (time.perf_counter() - t) * 1000.0, {}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--frames", type=int, default=300)
    ap.add_argument("--skip-naive", action="store_true")
    ap.add_argument("--keep", action="store_true")
    args = ap.parse_args()

    WORK.mkdir(parents=True, exist_ok=True)
    fetch([DEMOS[DEMO]])

    results = []

    # Baseline: the untouched demo, so the feature's absence is a fact and not an assumption.
    base = copy_demo("baseline")
    before = verify(base, args.frames)
    rec("baseline (no feature)", before["seen"] == 0 and before["exit"] == 0,
        {"exit": before["exit"], "mobcount_lines": before["seen"]}, before["ms"])
    results.append({"way": "baseline", "apply": 0, "verify": before["ms"],
                    **{k: before[k] for k in ("exit", "seen", "max_mobs")}, "passed": before["seen"] == 0})

    plans = [("agentd", way_agentd), ("per-call process", way_percall), ("text edit", way_text)]
    if not args.skip_naive:
        plans.append(("text edit, naive", way_text_naive))

    for name, fn in plans:
        print(f"\n=== {name} ===", flush=True)
        project = copy_demo(name.replace(" ", "_").replace(",", ""))
        try:
            apply_ms, detail = fn(project, args.frames)
        except Exception as exc:
            rec(name, False, f"{type(exc).__name__}: {exc}")
            results.append({"way": name, "apply": 0, "verify": 0, "exit": -1, "seen": 0,
                            "max_mobs": 0, "passed": False})
            continue
        after = verify(project, args.frames)
        expects_feature = name != "baseline"
        passed = (after["seen"] > 0) if expects_feature else (after["seen"] == 0)
        rec(name, passed and after["exit"] == 0,
            {"apply": round(apply_ms), "seen": after["seen"], "max": after["max_mobs"],
             "exit": after["exit"], "errors": after["errors"], **detail},
            after["ms"])
        entry = {"way": name, "apply": round(apply_ms), "verify": after["ms"],
                 "exit": after["exit"], "seen": after["seen"],
                 "max_mobs": after["max_mobs"], "passed": passed}
        if name == "text edit, naive":
            entry["refusal"] = refusal_check(project)
            print(f"  agentd on that broken scene: {entry['refusal']}", flush=True)
        results.append(entry)
        if not args.keep:
            shutil.rmtree(project, ignore_errors=True)

    print("\n=== results ===")
    print("Mob counts vary between runs: the demo spawns on a timer with randf(), so only the "
          "presence of the feature is comparable, not the numbers in it.")
    print()
    print("| Way | Apply | Verify (headless run) | Total | Feature seen | Result |")
    print("|---|---|---|---|---|---|")
    for r in results:
        total = r["apply"] + r["verify"]
        seen = "absent (as expected)" if r["way"] == "baseline" else f"{r['seen']} MOBCOUNT lines"
        verdict = "pass" if r["passed"] else "**fail**"
        print(f"| {r['way']} | {r['apply']} ms | {r['verify']} ms | {total} ms | {seen} | {verdict} |")

    (WORK / "results.json").write_text(json.dumps(results, indent=2), encoding="utf-8")
    print(f"\nsource {SOURCE} @ {TAG} ({LICENSE})")
    print(f"wrote {WORK / 'results.json'}")

    refusal = next((r.get("refusal") for r in results if r.get("refusal")), None)
    if refusal:
        print(f"\nrefusal: agentd {'caught it at edit time' if refusal['refused'] else 'did NOT catch it'}"
              f" -> {refusal}")

    bad = [r for r in results if r["passed"] is not True and r["way"] != "text edit, naive"]
    if bad:
        print("\nexpected outcomes not met for: " + ", ".join(r["way"] for r in bad))
        return 1
    print("\nPASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
