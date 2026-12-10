"""Benchmark against official Godot demo projects.

The projects come from https://github.com/godotengine/godot-demo-projects (MIT), pinned to the
tag that matches the engine, and are downloaded at run time rather than vendored here.

    set GODOT_EXE=C:\\path\\to\\Godot_v4.7.2-stable_win64_console.exe
    python benchmarks/template/bench.py                       # every demo
    python benchmarks/template/bench.py --demos platformer3d  # one
    python benchmarks/template/bench.py --frames 600 --keep

What it measures on each real project: read cost through `describe`/`query`, whole-project parse
cost through `check`, run cost through `run`, a non-destructive edit through `save_as`, and the
same run started as a one-shot process for comparison.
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
from agentd_client import Agentd, token_from_log  # noqa: E402

GODOT = os.environ.get("GODOT_EXE", "godot")
CACHE = Path(os.environ.get("TEMP", ".")) / "godot-demos"
WORK = Path(os.environ.get("TEMP", ".")) / "agentd_template"
PORT = 9701

SOURCE = "https://github.com/godotengine/godot-demo-projects.git"
TAG = "4.7-6ad6167"
LICENSE = "MIT, (c) Godot Engine contributors"

DEMOS = {
    "squash_the_creeps": "3d/squash_the_creeps",
    "platformer3d": "3d/platformer",
    "truck_town": "3d/truck_town",
    "platformer2d": "2d/platformer",
}


def fetch(subsets):
    if not (CACHE / ".git").is_dir():
        print(f"cloning {SOURCE} at {TAG} ...", flush=True)
        CACHE.parent.mkdir(parents=True, exist_ok=True)
        subprocess.check_call(
            ["git", "clone", "--quiet", "--depth", "1", "--branch", TAG,
             "--filter=blob:none", "--sparse", SOURCE, str(CACHE)])
    subprocess.check_call(["git", "-C", str(CACHE), "sparse-checkout", "set"] + list(subsets))
    return CACHE


def wait_ready(timeout=120):
    end = time.time() + timeout
    while time.time() < end:
        try:
            socket.create_connection(("127.0.0.1", PORT), timeout=1).close()
            return True
        except OSError:
            time.sleep(0.2)
    return False


def oneshot(project, frames):
    t = time.perf_counter()
    proc = subprocess.run(
        [GODOT, "--headless", "--path", str(project),
         "--quit-after", str(frames), "--fixed-fps", "60"],
        capture_output=True, text=True, timeout=900)
    return (time.perf_counter() - t) * 1000.0, proc.returncode, proc.stdout + proc.stderr


def bench_demo(name, rel, frames, keep):
    src = CACHE / rel
    if not src.is_dir():
        return {"demo": name, "error": f"missing {src}"}
    dst = WORK / name
    if dst.exists():
        shutil.rmtree(dst, ignore_errors=True)
    shutil.copytree(src, dst)
    (dst / "agentd").mkdir(exist_ok=True)
    shutil.copy(ROOT / "daemon" / "agentd.gd", dst / "agentd" / "agentd.gd")

    print(f"\n=== {name} ({rel}) ===", flush=True)
    t = time.perf_counter()
    subprocess.run([GODOT, "--headless", "--path", str(dst), "--import"],
                   capture_output=True, text=True, timeout=900)
    import_ms = (time.perf_counter() - t) * 1000.0

    log_path = WORK / f"{name}.log"
    log = log_path.open("w", encoding="utf-8")
    started = time.perf_counter()
    proc = subprocess.Popen(
        [GODOT, "--headless", "--path", str(dst), "--script", "res://agentd/agentd.gd"],
        stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL)
    row = {"demo": name, "path": rel, "import_ms": round(import_ms)}
    try:
        if not wait_ready():
            row["error"] = "daemon never opened the port"
            return row
        row["start_ms"] = round((time.perf_counter() - started) * 1000.0)
        c = Agentd(port=PORT, token=token_from_log(log_path, timeout=60), timeout=900)

        t = time.perf_counter()
        desc = c.call("describe", {})  # no scene: the project's run/main_scene
        row["describe_ms"] = round((time.perf_counter() - t) * 1000.0)
        row["nodes"] = desc.get("count", 0)
        row["main_scene"] = desc.get("scene", "")
        row["describe_ok"] = bool(desc.get("ok"))

        t = time.perf_counter()
        q = c.call("query", {"type": "Node3D"})
        row["query_ms"] = round((time.perf_counter() - t) * 1000.0)
        row["node3d"] = q.get("matched", 0)

        t = time.perf_counter()
        chk = c.call("check", {})
        row["check_ms"] = round((time.perf_counter() - t) * 1000.0)
        row["scripts"] = chk.get("checked", 0)
        row["check_ok"] = bool(chk.get("ok"))
        row["check_failures"] = [f.get("file") for f in chk.get("failures", [])][:4]

        t = time.perf_counter()
        run = c.call("run", {"frames": frames})
        row["run_ms"] = round((time.perf_counter() - t) * 1000.0)
        row["run_ok"] = bool(run.get("ok"))
        row["run_exit"] = run.get("exit_code")
        row["run_errors"] = len(run.get("errors", []))
        row["teardown"] = len(run.get("teardown", []))
        row["first_error"] = (run.get("errors") or [""])[0][:110]

        t = time.perf_counter()
        phys = c.call("run", {"frames": frames, "physics": True})
        row["phys_ms"] = round((time.perf_counter() - t) * 1000.0)
        row["bodies"] = len(phys.get("bodies", []))

        # A real edit on a real scene, written to a sibling file so the project stays pristine.
        variant = "res://_bench_variant.tscn"
        t = time.perf_counter()
        ed = c.call("edit", {"scene": desc.get("scene", ""), "save_as": variant, "ops": [
            {"op": "add_node", "parent": ".", "type": "Node3D", "name": "BenchMarker"}]})
        row["edit_ms"] = round((time.perf_counter() - t) * 1000.0)
        row["edit_ok"] = bool(ed.get("ok"))
        after = c.call("describe", {"scene": variant})
        row["variant_ok"] = bool(after.get("ok"))
        row["variant_delta"] = after.get("count", 0) - row["nodes"]

        c.call("shutdown")
        c.close()
    finally:
        try:
            proc.wait(timeout=20)
        except subprocess.TimeoutExpired:
            proc.kill()
        log.close()

    base_ms, base_code, base_out = oneshot(dst, frames)
    row["oneshot_ms"] = round(base_ms)
    row["oneshot_exit"] = base_code
    row["oneshot_errors"] = len([ln for ln in base_out.splitlines() if "ERROR" in ln])

    if not keep:
        shutil.rmtree(dst, ignore_errors=True)

    speed = row["oneshot_ms"] / row["run_ms"] if row.get("run_ms") else 0
    print(f"  {row['nodes']} nodes, {row['scripts']} scripts, scene {row['main_scene']}", flush=True)
    print(f"  daemon start {row.get('start_ms')} ms | import {row['import_ms']} ms", flush=True)
    print(f"  describe {row['describe_ms']} ms | check {row['check_ms']} ms | "
          f"run {row['run_ms']} ms | physics {row['phys_ms']} ms | "
          f"one-shot {row['oneshot_ms']} ms ({speed:.1f}x)", flush=True)
    print(f"  edit via save_as {row['edit_ms']} ms delta={row['variant_delta']} "
          f"run_ok={row['run_ok']} errors={row['run_errors']} teardown={row['teardown']}",
          flush=True)
    return row


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--demos", default=",".join(DEMOS))
    ap.add_argument("--frames", type=int, default=600)
    ap.add_argument("--keep", action="store_true", help="keep the copied projects")
    args = ap.parse_args()
    names = [d.strip() for d in args.demos.split(",") if d.strip()]
    unknown = [n for n in names if n not in DEMOS]
    if unknown:
        raise SystemExit(f"unknown demo(s): {unknown}. known: {list(DEMOS)}")

    WORK.mkdir(parents=True, exist_ok=True)
    fetch([DEMOS[n] for n in names])

    rows = []
    for name in names:
        rows.append(bench_demo(name, DEMOS[name], args.frames, args.keep))

    failures = []
    for r in rows:
        if "error" in r:
            failures.append(f"{r['demo']}: {r['error']}")
            continue
        if not r.get("describe_ok") or not r.get("nodes"):
            failures.append(f"{r['demo']}: describe failed")
        if not r.get("check_ok"):
            failures.append(f"{r['demo']}: check failed {r.get('check_failures')}")
        if not r.get("run_ok"):
            failures.append(f"{r['demo']}: run reported errors: {r.get('first_error')}")
        if r.get("variant_delta") != 1:
            failures.append(f"{r['demo']}: save_as delta {r.get('variant_delta')} != 1")
        if r.get("oneshot_exit") != 0:
            failures.append(f"{r['demo']}: one-shot exit {r.get('oneshot_exit')}")

    print("\n=== results ===")
    print("| Demo | Nodes | Scripts | describe | query | check | run via agentd | one-shot "
          "process | Speed-up | edit+save_as |")
    print("|---|---|---|---|---|---|---|---|---|---|")
    for r in rows:
        if "error" in r:
            print(f"| {r['demo']} | - | - | - | - | - | - | - | - | {r['error']} |")
            continue
        speed = r["oneshot_ms"] / r["run_ms"] if r.get("run_ms") else 0
        print(f"| {r['demo']} | {r['nodes']} | {r['scripts']} | {r['describe_ms']} ms | "
              f"{r['query_ms']} ms | {r['check_ms']} ms | {r['run_ms']} ms | "
              f"{r['oneshot_ms']} ms | {speed:.1f}x | {r['edit_ms']} ms |")

    (WORK / "results.json").write_text(json.dumps(rows, indent=2), encoding="utf-8")
    print(f"\nsource {SOURCE} @ {TAG} ({LICENSE})")
    print(f"wrote {WORK / 'results.json'}")

    if failures:
        print("\nFAIL")
        for f in failures:
            print(f"  {f}")
        return 1
    print("\nPASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
