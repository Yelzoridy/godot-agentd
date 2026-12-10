"""Measure agentd against one of your own projects.

Point it at a project that already has the daemon installed (`install.cmd <project>` writes
`agentd/agentd.gd` and `agentd/token`). It reports what the project costs to boot, what the daemon
costs per call, and what each verb costs once it is warm.

    set GODOT_EXE=C:\\path\\to\\Godot_v4.7.2-stable_win64_console.exe
    python benchmarks/project.py --project A:\\project
    python benchmarks/project.py --project A:\\project --frames 240 --runs 5
"""
import argparse
import json
import os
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
PORT = 9701


def port_in_use():
    try:
        socket.create_connection(("127.0.0.1", PORT), timeout=1).close()
        return True
    except OSError:
        return False


def wait_ready(timeout=180):
    end = time.time() + timeout
    while time.time() < end:
        try:
            socket.create_connection(("127.0.0.1", PORT), timeout=1).close()
            return True
        except OSError:
            time.sleep(0.2)
    return False


def boot_ms(project, runs):
    samples = []
    for _ in range(runs):
        t = time.perf_counter()
        subprocess.run([GODOT, "--headless", "--path", str(project), "--quit-after", "2"],
                       capture_output=True, text=True, timeout=900)
        samples.append((time.perf_counter() - t) * 1000.0)
    return statistics.median(samples)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--project", required=True, help="path to a Godot project with agentd installed")
    ap.add_argument("--frames", type=int, default=120)
    ap.add_argument("--runs", type=int, default=3)
    args = ap.parse_args()

    project = Path(args.project).resolve()
    if not (project / "project.godot").is_file():
        raise SystemExit(f"{project} has no project.godot")
    token_file = project / "agentd" / "token"
    if not (project / "agentd" / "agentd.gd").is_file() or not token_file.is_file():
        raise SystemExit(f"agentd is not installed in {project} - run install.cmd \"{project}\" first")
    if port_in_use():
        raise SystemExit(f"port {PORT} is already in use - stop the other daemon first")

    token = token_file.read_text(encoding="utf-8").strip()
    print(f"project: {project}")
    boot = boot_ms(project, args.runs)
    print(f"bare boot: {boot:.0f} ms")

    log_path = project / "agentd" / "bench.log"
    log = log_path.open("w", encoding="utf-8")
    started = time.perf_counter()
    proc = subprocess.Popen(
        [GODOT, "--headless", "--path", str(project), "--script", "res://agentd/agentd.gd"],
        stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL)
    rows = []
    try:
        if not wait_ready():
            raise SystemExit("daemon never opened the port\n"
                             + log_path.read_text("utf-8", "replace")[:1200])
        start_ms = (time.perf_counter() - started) * 1000.0
        served = token_from_log(log_path, timeout=60)
        if served != token:
            raise SystemExit("connected daemon token does not match this project")

        c = Agentd(port=PORT, token=token, timeout=1800)

        def timed(label, fn, runs):
            samples, result = [], {}
            for _ in range(runs):
                t = time.perf_counter()
                result = fn()
                samples.append((time.perf_counter() - t) * 1000.0)
            ms = statistics.median(samples)
            rows.append({"op": label, "ms": round(ms), "ok": bool(result.get("ok"))})
            print(f"  {label:24} {ms:8.0f} ms  ok={result.get('ok')}")
            return result

        desc = timed("describe", lambda: c.call("describe", {}), args.runs)
        timed("query Node3D", lambda: c.call("query", {"type": "Node3D"}), args.runs)
        timed("check all scripts", lambda: c.call("check", {}), max(2, args.runs - 1))
        phys = timed(f"run {args.frames} frames + physics",
                     lambda: c.call("run", {"frames": args.frames, "physics": True}), 2)
        bodies = phys.get("bodies", [])

        c.call("shutdown")
        c.close()
    finally:
        try:
            proc.wait(timeout=20)
        except subprocess.TimeoutExpired:
            proc.kill()
        log.close()

    path = project / "agentd" / "bench.log"
    errors = 0
    if path.is_file():
        errors = len([ln for ln in path.read_text("utf-8", "replace").splitlines()
                      if "SCRIPT ERROR" in ln])

    print("\n| Measurement | Value |")
    print("|---|---|")
    print(f"| Engine boot (this project) | {boot:.0f} ms |")
    print(f"| Daemon start | {start_ms:.0f} ms |")
    for r in rows:
        per_call = f" | = {r['ms'] / boot:.2f} boot" if r["op"] != "describe" else ""
        print(f"| {r['op']} | {r['ms']} ms{per_call} |")
    print(f"| Scene | {desc.get('count')} nodes, {desc.get('scene')} |")

    print(f"\nper-call process costs about {boot:.0f} ms (one boot); "
          f"warm describe costs {next(r['ms'] for r in rows if r['op'] == 'describe')} ms "
          f"= {boot / next(r['ms'] for r in rows if r['op'] == 'describe'):.0f}x")
    print(f"daemon start is repaid after "
          f"{start_ms / max(boot - next(r['ms'] for r in rows if r['op'] == 'describe'), 1):.1f} calls")
    if errors:
        print(f"\n{errors} script error line(s) in the daemon log")

    (project / "agentd" / "bench.json").write_text(json.dumps(
        {"project": str(project), "boot_ms": round(boot), "start_ms": round(start_ms),
         "rows": rows, "nodes": desc.get("count")}, indent=2), encoding="utf-8")
    print(f"wrote {project / 'agentd' / 'bench.json'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
