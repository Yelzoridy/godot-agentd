"""Tests for the file verbs, resource presets, texture/cell ops and property filtering."""
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).parent
sys.path.insert(0, str(HERE))
from agentd_client import Agentd, token_from_log  # noqa: E402

GODOT = os.environ.get("GODOT_EXE", "godot")
WORK = Path(os.environ.get("TEMP", ".")) / "agentd_features"
PROJECT = WORK / "project"
LOG = WORK / "daemon.log"
AUDIT = WORK / "audit.jsonl"
PORT = 9701

rows = []


def rec(name, ok, detail="", ms=0):
    rows.append((name, "OK" if ok else "FAIL", ms, str(detail)[:150]))
    print(f"  {'OK  ' if ok else 'FAIL'} {name} ({ms} ms) {'' if ok else detail}", flush=True)


def setup():
    if WORK.exists():
        shutil.rmtree(WORK, ignore_errors=True)
    (PROJECT / "agentd").mkdir(parents=True)
    (PROJECT / "scenes").mkdir()
    (PROJECT / "scripts").mkdir()
    shutil.copy(HERE / "agentd.gd", PROJECT / "agentd" / "agentd.gd")
    (PROJECT / "project.godot").write_text(
        'config_version=5\n\n[application]\nconfig/name="FeatureTest"\n'
        'run/main_scene="res://scenes/main.tscn"\n'
        'config/features=PackedStringArray("4.7", "Forward Plus")\n', encoding="utf-8")
    (PROJECT / "scenes" / "main.tscn").write_text(
        '[gd_scene format=3]\n\n[node name="Main" type="Node3D"]\n', encoding="utf-8")
    (PROJECT / "scenes" / "phys.tscn").write_text(
        '[gd_scene load_steps=3 format=3]\n\n'
        '[sub_resource type="BoxShape3D" id="BoxShape3D_1"]\nsize = Vector3(1, 1, 1)\n\n'
        '[node name="Main" type="Node3D"]\n\n'
        '[node name="Floor" type="StaticBody3D" parent="."]\n'
        'transform = Transform3D(1, 0, 0, 0, 1, 0, 0, 0, 1, 0, -0.5, 0)\n\n'
        '[node name="Col" type="CollisionShape3D" parent="Floor"]\n'
        'shape = SubResource("BoxShape3D_1")\n\n'
        '[node name="Ball" type="RigidBody3D" parent="."]\n'
        'transform = Transform3D(1, 0, 0, 0, 1, 0, 0, 0, 1, 0, 4, 0)\n'
        'contact_monitor = true\nmax_contacts_reported = 4\n\n'
        '[node name="Col" type="CollisionShape3D" parent="Ball"]\n'
        'shape = SubResource("BoxShape3D_1")\n', encoding="utf-8")
    (PROJECT / "scripts" / "hello.gd").write_text(
        "extends Node\n\nconst SPEED := 10\n\n\nfunc _ready() -> void:\n\tpass\n", encoding="utf-8")
    # a tiny PNG-free texture stand-in: Godot imports SVG natively
    (PROJECT / "icon.svg").write_text(
        '<svg xmlns="http://www.w3.org/2000/svg" width="8" height="8">'
        '<rect width="8" height="8" fill="#ff0"/></svg>', encoding="utf-8")


def start(extra_env=None):
    env = dict(os.environ)
    env["AGENTD_AUDIT"] = str(AUDIT)
    if extra_env:
        env.update(extra_env)
    log = LOG.open("w", encoding="utf-8")
    proc = subprocess.Popen(
        [GODOT, "--headless", "--path", str(PROJECT), "--script", "res://agentd/agentd.gd"],
        stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, env=env)
    return proc, log


def wait_ready(timeout=90):
    import socket
    end = time.time() + timeout
    while time.time() < end:
        try:
            socket.create_connection(("127.0.0.1", PORT), timeout=1).close()
            return True
        except OSError:
            time.sleep(0.2)
    return False


def stop(proc, log):
    try:
        proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        proc.kill()
    try:
        log.close()
    except Exception:
        pass


def main():
    setup()
    proc, log = start()
    try:
        if not wait_ready():
            raise RuntimeError("daemon never opened the port\n"
                               + LOG.read_text("utf-8", "replace")[:1500])
        c = Agentd(port=PORT, token=token_from_log(LOG, timeout=40), timeout=60)

        # ---- read
        t = time.time()
        r = c.call("read", {"path": "res://scripts/hello.gd", "limit": 2})
        rec("read returns paged lines", r.get("ok") is True and r.get("returned") == 2
            and r.get("truncated") is True and r.get("total_lines", 0) > 2,
            {"total_lines": r.get("total_lines"), "returned": r.get("returned")},
            int((time.time() - t) * 1000))

        r = c.call("read", {"path": "res://nope.gd"})
        rec("read missing file refused", r.get("ok") is False and r.get("code") == "E_NO_FILE",
            r.get("code"))

        r = c.call("read", {"path": "C:/Windows/win.ini"})
        rec("read outside project refused", r.get("ok") is False and r.get("code") == "E_PATH",
            r.get("code"))

        # ---- write overwrite / append
        t = time.time()
        r = c.call("write", {"path": "res://scripts/new.gd", "text": "extends Node\n"})
        r2 = c.call("write", {"path": "res://scripts/new.gd", "mode": "append",
                              "text": "const A := 1\n"})
        body = (PROJECT / "scripts" / "new.gd").read_text(encoding="utf-8")
        rec("write creates then appends", r.get("ok") is True and r2.get("ok") is True
            and body == "extends Node\nconst A := 1\n",
            {"body": body}, int((time.time() - t) * 1000))

        r = c.call("write", {"path": "res://scripts/sub/dir/deep.gd", "text": "extends Node\n"})
        rec("write creates missing directories",
            r.get("ok") is True and (PROJECT / "scripts" / "sub" / "dir" / "deep.gd").is_file(),
            r.get("error"))

        # ---- write patch
        t = time.time()
        r = c.call("write", {"path": "res://scripts/hello.gd", "mode": "patch",
                             "old": "SPEED := 10", "text": "SPEED := 25"})
        body = (PROJECT / "scripts" / "hello.gd").read_text(encoding="utf-8")
        rec("write patch replaces one match", r.get("ok") is True and r.get("replaced") == 1
            and "SPEED := 25" in body, {"replaced": r.get("replaced")},
            int((time.time() - t) * 1000))

        r = c.call("write", {"path": "res://scripts/hello.gd", "mode": "patch",
                             "old": "nope-not-here", "text": "x"})
        rec("write patch refuses a lost anchor",
            r.get("ok") is False and r.get("code") == "E_PATCH", r.get("code"))

        r = c.call("write", {"path": "res://scripts/hello.gd", "mode": "patch",
                             "old": "extends Node", "text": "extends Node3D", "expect": 5})
        rec("write patch honours expect", r.get("ok") is False and r.get("code") == "E_PATCH",
            r.get("code"))

        # ---- write reports a script that does not compile, without blocking the write
        t = time.time()
        r = c.call("write", {"path": "res://scripts/broken.gd",
                             "text": "extends Node\n\nfunc broken( -> void:\n"})
        landed = (PROJECT / "scripts" / "broken.gd").is_file()
        rec("write flags a script that does not compile",
            r.get("ok") is True and r.get("compiles") is False and r.get("code") == "E_PARSE"
            and landed, {"compiles": r.get("compiles"), "code": r.get("code")},
            int((time.time() - t) * 1000))

        r = c.call("write", {"path": "res://scripts/broken.gd", "mode": "overwrite",
                             "text": "extends Node\n\nfunc fine() -> void:\n\tpass\n"})
        rec("write clears the flag once the script compiles",
            r.get("ok") is True and r.get("compiles") is True and "code" not in r,
            {"compiles": r.get("compiles"), "code": r.get("code")})

        r = c.call("write", {"path": "res://notes.txt", "text": "hello\n"})
        rec("write leaves non-scripts unflagged",
            r.get("ok") is True and "compiles" not in r, r.get("compiles"))

        # ---- presets + texture + set_cell
        t = time.time()
        r = c.call("edit", {"scene": "res://scenes/main.tscn", "ops": [
            {"op": "add_node", "parent": ".", "type": "MeshInstance3D", "name": "Ball"},
            {"op": "set_resource", "node": "Ball", "prop": "mesh",
             "preset": "sphere_mesh", "radius": 0.75},
            {"op": "set_resource", "node": "Ball", "prop": "material_override",
             "preset": "standard_material",
             "albedo": [0.2, 0.8, 1.0], "roughness": 0.25, "metallic": 0.6},
            {"op": "set_resource", "node": "Ball", "prop": "material_override",
             "preset": "standard_material", "albedo": [1, 0, 0],
             "emission": [1, 0.4, 0], "emission_energy": 2.5},
        ]})
        txt = (PROJECT / "scenes" / "main.tscn").read_text(encoding="utf-8")
        rec("resource presets build a mesh + material", r.get("ok") is True
            and "SphereMesh" in txt and "StandardMaterial3D" in txt,
            {"err": r.get("failed_at")}, int((time.time() - t) * 1000))

        r = c.call("edit", {"scene": "res://scenes/main.tscn", "ops": [
            {"op": "set_resource", "node": "Ball", "prop": "material_override",
             "preset": "no_such_preset"}]})
        rec("unknown preset refused", r.get("ok") is False,
            {"failed_at": r.get("failed_at")})

        t = time.time()
        c.call("edit", {"scene": "res://scenes/main.tscn", "ops": [
            {"op": "add_node", "parent": ".", "type": "Sprite2D", "name": "Icon"}]})
        r = c.call("edit", {"scene": "res://scenes/main.tscn", "ops": [
            {"op": "set_texture", "node": "Icon", "prop": "texture",
             "image": "res://icon.svg"}]})
        txt = (PROJECT / "scenes" / "main.tscn").read_text(encoding="utf-8")
        rec("set_texture assigns an imported image",
            r.get("ok") is True and "icon.svg" in txt,
            {"err": r.get("failed_at")}, int((time.time() - t) * 1000))

        r = c.call("edit", {"scene": "res://scenes/main.tscn", "ops": [
            {"op": "set_texture", "node": "Icon", "prop": "texture",
             "image": "res://missing.png"}]})
        rec("set_texture refuses a missing image", r.get("ok") is False,
            {"failed_at": r.get("failed_at")})

        # GridMap without a mesh library is a real branch: report it, do not crash.
        c.call("edit", {"scene": "res://scenes/main.tscn", "ops": [
            {"op": "add_node", "parent": ".", "type": "GridMap", "name": "Tiles"}]})
        r = c.call("edit", {"scene": "res://scenes/main.tscn", "ops": [
            {"op": "set_cell", "node": "Tiles", "x": 0, "y": 0, "z": 0, "item": 2}]})
        rec("set_cell reports a missing mesh library", r.get("ok") is False,
            {"failed_at": r.get("failed_at")})

        r = c.call("edit", {"scene": "res://scenes/main.tscn", "ops": [
            {"op": "set_cell", "node": "Icon", "item": 0}]})
        rec("set_cell refuses a non-GridMap", r.get("ok") is False,
            {"failed_at": r.get("failed_at")})

        # ---- query with property filters
        t = time.time()
        r = c.call("query", {"scene": "res://scenes/main.tscn", "where": {"t": "==Node3D"}})
        rec("query where matches a type",
            r.get("ok") is True and r.get("matched", 0) >= 1,
            {"matched": r.get("matched")}, int((time.time() - t) * 1000))

        r = c.call("query", {"scene": "res://scenes/main.tscn",
                             "where": {"layers": ">0"}})
        rec("query where on a numeric prop",
            r.get("ok") is True and isinstance(r.get("matched"), int), r.get("matched"))

        r = c.call("query", {"scene": "res://scenes/main.tscn", "props": ["visible"],
                             "where": {"visible": "==true"}})
        rec("query props pulls a property in",
            r.get("ok") is True and r.get("matched", 0) >= 1
            and all("visible" in n for n in r.get("nodes", [])),
            {"matched": r.get("matched"), "sample": (r.get("nodes") or [{}])[0]})

        c.call("edit", {"scene": "res://scenes/main.tscn", "ops": [
            {"op": "add_node", "parent": ".", "type": "StaticBody3D", "name": "Crate",
             "props": {"collision_layer": 4}}]})
        r = c.call("query", {"scene": "res://scenes/main.tscn",
                             "props": ["layers"], "where": {"layers": ">=4"}})
        hits = [n["p"] for n in r.get("nodes", [])]
        rec("query where finds exactly the matching node",
            r.get("ok") is True and hits == ["Crate"], {"hits": hits})

        r = c.call("query", {"scene": "res://scenes/main.tscn", "where": "nope"})
        rec("query rejects a non-object where",
            r.get("ok") is False and r.get("code") == "E_ARG", r.get("code"))

        # ---- physics run: frames must actually advance and lift must stop at the floor
        t = time.time()
        r1 = c.call("run", {"scene": "res://scenes/phys.tscn", "frames": 1, "physics": True})
        r2 = c.call("run", {"scene": "res://scenes/phys.tscn", "frames": 120, "physics": True})
        early = {b["p"]: b for b in r1.get("bodies", [])}.get("Ball", {})
        late = {b["p"]: b for b in r2.get("bodies", [])}.get("Ball", {})
        y1 = (early.get("pos") or [0, 0, 0])[1]
        y2 = (late.get("pos") or [0, 0, 0])[1]
        vy = (late.get("vel") or [0, 0, 0])[1]
        rec("run physics steps frames", r1.get("ok") is True and r2.get("ok") is True
            and y1 > 3.0 and 0.3 < y2 < 0.7 and abs(vy) < 0.2
            and late.get("monitor") is True and late.get("contacts", 0) > 0,
            {"y_after_1": y1, "y_after_120": y2, "vy": vy,
             "contacts": late.get("contacts"), "monitor": late.get("monitor")},
            int((time.time() - t) * 1000))

        rec("physics probe is cleaned up",
            not (PROJECT / "agentd" / "_probe.gd").exists(), "probe left behind")

        c.call("shutdown")
        c.close()
    finally:
        stop(proc, log)

    # ---- write is refused in read-only mode
    proc2, log2 = start({"AGENTD_READ_ONLY": "1"})
    try:
        if not wait_ready():
            raise RuntimeError("read-only daemon never opened the port")
        c2 = Agentd(port=PORT, token=token_from_log(LOG, timeout=40), timeout=60)
        r = c2.call("write", {"path": "res://scripts/nope.gd", "text": "x"})
        rec("read-only refuses write",
            r.get("ok") is False and r.get("code") == "E_READ_ONLY", r.get("code"))
        r = c2.call("run", {"frames": 2})
        rec("read-only refuses run",
            r.get("ok") is False and r.get("code") == "E_READ_ONLY", r.get("code"))
        r = c2.call("read", {"path": "res://scripts/hello.gd", "limit": 1})
        rec("read-only still reads files", r.get("ok") is True, r.get("error"))
        c2.call("shutdown")
        c2.close()
    finally:
        stop(proc2, log2)

    print("\n=== SUMMARY ===")
    for name, status, ms, detail in rows:
        print(f"{status:4} {name:40} {ms:>6} ms  {'' if status == 'OK' else detail}")
    ok = [r for r in rows if r[1] == "OK"]
    print(f"\n{len(ok)}/{len(rows)} feature checks passed")
    return 0 if len(ok) == len(rows) else 1


if __name__ == "__main__":
    sys.exit(main())
