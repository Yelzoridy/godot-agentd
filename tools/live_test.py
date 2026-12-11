"""Drive a live agentd session against a real project and report what it actually does.

Not a pass/fail suite - a transcript with timings, error shapes and the awkward parts, so the
behaviour can be read rather than inferred.

    python tools/live_test.py --project A:\\project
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

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "daemon"))
from agentd_client import Agentd, token_from_log  # noqa: E402

GODOT = os.environ.get("GODOT_EXE", "godot")
PORT = 9701


def ps_rss_kb(_pid=None):
    """Largest RSS across Godot processes.

    The console build starts a second process, so the Popen handle is not the engine. Measuring
    the handle instead reported 7 MB for a 133 MB daemon.
    """
    out = subprocess.run(["powershell", "-NoProfile", "-Command",
                          "(Get-Process -Name 'Godot*' -ErrorAction SilentlyContinue | "
                          "Measure-Object WorkingSet64 -Maximum).Maximum"],
                         capture_output=True, text=True).stdout.strip()
    try:
        return int(out) // 1024
    except ValueError:
        return -1


def wait_ready(timeout=120):
    end = time.time() + timeout
    while time.time() < end:
        try:
            socket.create_connection(("127.0.0.1", PORT), timeout=1).close()
            return True
        except OSError:
            time.sleep(0.15)
    return False


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--project", default=r"A:\project")
    args = ap.parse_args()
    project = Path(args.project)

    # Always test the daemon in this repo, not whatever copy the project was installed with.
    installed = project / "agentd" / "agentd.gd"
    installed.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy(ROOT / "daemon" / "agentd.gd", installed)
    print(f"installed {installed} from the repo")

    scene = project / "scenes" / "main.tscn"
    backup = project / "scenes" / "main.tscn.bak"
    shutil.copy(scene, backup)
    print(f"backed up {scene.name} -> {backup.name}\n")

    log_path = project / "agentd" / "live.log"
    log = log_path.open("w", encoding="utf-8")
    started = time.perf_counter()
    proc = subprocess.Popen(
        [GODOT, "--headless", "--path", str(project), "--script", "res://agentd/agentd.gd"],
        stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL)
    try:
        if not wait_ready():
            raise SystemExit("daemon never opened the port")
        ready_ms = (time.perf_counter() - started) * 1000
        rss0 = ps_rss_kb(proc.pid)
        print(f"daemon ready in {ready_ms:.0f} ms, RSS {rss0} KB\n")

        c = Agentd(port=PORT, token=token_from_log(log_path, timeout=60), timeout=600)

        def call(label, method, params=None, show=None):
            t = time.perf_counter()
            try:
                r = c.call(method, params or {})
                ms = (time.perf_counter() - t) * 1000
                ok = r.get("ok")
                extra = ""
                if show:
                    try:
                        extra = show(r)
                    except Exception as exc:
                        extra = f"(show failed: {exc})"
                elif r.get("ok") is False:
                    extra = f"code={r.get('code')} error={str(r.get('error'))[:80]}"
                print(f"  {label:34} {ms:7.1f} ms  ok={ok}  {extra}")
                return r
            except Exception as exc:
                ms = (time.perf_counter() - t) * 1000
                print(f"  {label:34} {ms:7.1f} ms  RAISED {type(exc).__name__}: {exc}")
                return {}

        print("--- reading the scene ---")
        call("ping", "ping", show=lambda r: f"engine={r.get('engine')} scenes={r.get('scenes')}")
        d = call("describe (main scene)", "describe", {}, show=lambda r: f"{r.get('count')} nodes")
        call("query where layers >= 0", "query", {"props": ["layers"], "where": {"layers": ">=0"}},
             show=lambda r: f"matched={r.get('matched')}")
        call("read a script", "read", {"path": "res://scenes/main.tscn", "limit": 3},
             show=lambda r: f"{r.get('total_lines')} lines total")

        print("\n--- changing it ---")
        call("checkpoint", "tx", {"action": "checkpoint", "tag": "live"})
        e = call("edit: add a marker node", "edit", {"scene": "res://scenes/main.tscn", "ops": [
            {"op": "add_node", "parent": ".", "type": "Node3D", "name": "LiveMarker",
             "props": {"position": [1, 2, 3]}}]},
            show=lambda r: f"diff={len(r.get('diff', []))}")
        call("describe again", "describe", {}, show=lambda r: f"{r.get('count')} nodes")
        call("edit: remove it", "edit", {"scene": "res://scenes/main.tscn", "ops": [
            {"op": "remove_node", "node": "LiveMarker"}]},
            show=lambda r: f"diff={len(r.get('diff', []))}")
        call("rollback", "tx", {"action": "rollback"},
             show=lambda r: (f"restored {r.get('restored')}, unchanged {r.get('unchanged')}"
                             " (the add+remove left the file byte-identical)"))

        print("\n--- errors, deliberately ---")
        call("edit: node that isn't there", "edit", {"scene": "res://scenes/main.tscn", "ops": [
            {"op": "set_prop", "node": "Ghost", "props": {"x": 1}}]})
        call("edit: op name typo", "edit", {"scene": "res://scenes/main.tscn", "ops": [
            {"op": "add_nod", "parent": "."}]})
        call("edit: property that isn't there", "edit", {"scene": "res://scenes/main.tscn", "ops": [
            {"op": "set_prop", "node": ".", "props": {"nope": 1}}]})
        call("read outside the project", "read", {"path": "C:/Windows/win.ini"})
        call("write: wrong patch anchor", "write",
             {"path": "res://scenes/main.tscn", "mode": "patch", "old": "zzz-not-here", "text": "x"})
        call("instance_node: missing prefab", "edit", {"scene": "res://scenes/main.tscn", "ops": [
            {"op": "instance_node", "parent": ".", "scene": "res://nope.tscn"}]})
        call("unknown verb", "frobnicate", {})

        print("\n--- edit-time validation: does the edit survive the engine's own parser? ---")
        broken = ("extends CharacterBody3D\n\n\nfunc _physics_process(delta: float) -> void:\n"
                  "\tvelocity.y -= 9.8\n\tmove_and_slid()\n")
        call("write: script that won't parse", "write",
             {"path": "res://scenes/_live_bad.gd", "text": broken},
             show=lambda r: f"compiles={r.get('compiles')} code={r.get('code')}")
        call("write: same script, typo fixed", "write",
             {"path": "res://scenes/_live_bad.gd", "text": broken.replace("slid()", "slide()")},
             show=lambda r: f"compiles={r.get('compiles')}")

        body = "extends Node\n\n\n" + "".join(
            f"func f{i}(a: int) -> int:\n\treturn a + {i}\n\n\n" for i in range(40))
        gd_ms, txt_ms = [], []
        for _ in range(9):
            t = time.perf_counter()
            c.call("write", {"path": "res://scenes/_live_cost.gd", "text": body})
            gd_ms.append((time.perf_counter() - t) * 1000)
            t = time.perf_counter()
            c.call("write", {"path": "res://scenes/_live_cost.txt", "text": body})
            txt_ms.append((time.perf_counter() - t) * 1000)
        gd_med, txt_med = sorted(gd_ms[1:])[len(gd_ms[1:]) // 2], sorted(txt_ms[1:])[len(txt_ms[1:]) // 2]
        print(f"  {'160-line .gd, parse checked':34} {gd_med:7.1f} ms  median of {len(gd_ms) - 1}")
        print(f"  {'160-line .txt, not checked':34} {txt_med:7.1f} ms  median of {len(txt_ms) - 1}")
        print(f"  {'so the verdict itself costs':34} {gd_med - txt_med:7.1f} ms")

        print("\n--- running the game ---")
        r = call("check", "check", {}, show=lambda r: f"{r.get('checked')} scripts")
        run = call("run 90 frames + physics", "run", {"frames": 90, "physics": True},
                   show=lambda r: f"{len(r.get('bodies', []))} bodies, errors={r.get('errors')}")
        bodies = {b["p"]: b for b in run.get("bodies", [])}
        if "Ball" in bodies:
            print(f"      ball y={round(bodies['Ball']['pos'][1], 3)} on_floor={bodies['Ball'].get('floor')}")

        print("\n--- concurrency: second client during a run ---")
        slow = {"done": False}

        import threading

        def bg():
            c2 = Agentd(port=PORT, token=token_from_log(log_path, timeout=60), timeout=600)
            t = time.perf_counter()
            c2.call("run", {"frames": 300})
            slow["done_ms"] = (time.perf_counter() - t) * 1000
            c2.close()

        th = threading.Thread(target=bg)
        th.start()
        time.sleep(0.3)
        t = time.perf_counter()
        ping = c.call("ping")
        waited = (time.perf_counter() - t) * 1000
        th.join(timeout=120)
        print(f"  second client ping during run      {waited:7.1f} ms  ok={ping.get('ok')}")
        print(f"  the background run itself         {slow.get('done_ms', 0):7.1f} ms")

        rss1 = ps_rss_kb(proc.pid)
        print(f"\ndescribe count after everything: {c.call('describe', {}).get('count')} nodes")
        print(f"RSS: {rss0} KB at start -> {rss1} KB now")
        c.call("shutdown")
        c.close()
    finally:
        try:
            proc.wait(timeout=20)
        except subprocess.TimeoutExpired:
            proc.kill()
        log.close()
        for leftover in ("_live_bad.gd", "_live_cost.gd", "_live_cost.txt"):
            try:
                (project / "scenes" / leftover).unlink()
            except FileNotFoundError:
                pass
        shutil.move(str(backup), str(scene))
        print(f"\nscene restored from backup; daemon log at {log_path}")


if __name__ == "__main__":
    main()
