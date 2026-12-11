"""Tests for the scene-composition ops, error codes, read-only mode, audit log and pagination."""
import json
import os
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).parent
sys.path.insert(0, str(HERE))
from agentd_client import Agentd, token_from_log  # noqa: E402

GODOT = os.environ.get("GODOT_EXE", "godot")
WORK = Path(os.environ.get("TEMP", ".")) / "agentd_ops"
PROJECT = WORK / "project"
LOG = WORK / "daemon.log"
AUDIT = WORK / "audit.jsonl"
RL_MAX = 50
PORT = 9701

rows = []


def rec(name, ok, detail="", ms=0):
    rows.append((name, "OK" if ok else "FAIL", ms, str(detail)[:150]))
    print(f"  {'OK  ' if ok else 'FAIL'} {name} ({ms} ms) {'' if ok else detail}", flush=True)


PREFAB = '''[gd_scene load_steps=3 format=3]

[sub_resource type="BoxShape3D" id="BoxShape3D_1"]
size = Vector3(1, 1, 1)

[node name="Crate" type="StaticBody3D"]

[node name="Shape" type="CollisionShape3D" parent="."]
shape = SubResource("BoxShape3D_1")

[node name="Mesh" type="MeshInstance3D" parent="."]
'''

LEVEL = '''[gd_scene format=3]

[node name="Main" type="Node3D"]
'''


def setup():
    if WORK.exists():
        shutil.rmtree(WORK, ignore_errors=True)
    (PROJECT / "agentd").mkdir(parents=True)
    (PROJECT / "scenes").mkdir()
    (PROJECT / "prefabs").mkdir()
    shutil.copy(HERE / "agentd.gd", PROJECT / "agentd" / "agentd.gd")
    (PROJECT / "project.godot").write_text(
        'config_version=5\n\n[application]\nconfig/name="OpsTest"\n'
        'run/main_scene="res://scenes/main.tscn"\n'
        'config/features=PackedStringArray("4.7", "Forward Plus")\n', encoding="utf-8")
    (PROJECT / "scenes" / "main.tscn").write_text(LEVEL, encoding="utf-8")
    (PROJECT / "prefabs" / "crate.tscn").write_text(PREFAB, encoding="utf-8")


def start(extra_env=None):
    env = dict(os.environ)
    env["AGENTD_AUDIT"] = str(AUDIT)
    env["AGENTD_RL_MAX"] = str(RL_MAX)
    if extra_env:
        env.update(extra_env)
    log = LOG.open("w", encoding="utf-8")
    proc = subprocess.Popen(
        [GODOT, "--headless", "--path", str(PROJECT), "--script", "res://agentd/agentd.gd"],
        stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, env=env)
    if not wait_ready(60):
        raise RuntimeError("daemon did not open port\n" + LOG.read_text("utf-8", "replace")[:1500])
    return proc, log


def wait_ready(timeout):
    import socket
    end = time.time() + timeout
    while time.time() < end:
        try:
            socket.create_connection(("127.0.0.1", PORT), timeout=1).close()
            return True
        except OSError:
            time.sleep(0.2)
    return False


def kill():
    ids = subprocess.run(
        ["powershell", "-NoProfile", "-Command",
         "(Get-CimInstance Win32_Process -Filter \"Name LIKE '%Godot%'\" | "
         "Where-Object { $_.CommandLine -like '*agentd_ops*' }).ProcessId"],
        capture_output=True, text=True).stdout.split()
    for pid in ids:
        subprocess.run(["powershell", "-NoProfile", "-Command",
                        f"Stop-Process -Id {pid} -Force -ErrorAction SilentlyContinue"],
                       capture_output=True)


def main():
    setup()
    proc, log = start()
    try:
        tok = token_from_log(LOG, timeout=40)
        c = Agentd(port=PORT, token=tok, timeout=60)

        # ---- instance_node
        t = time.time()
        r = c.call("edit", {"scene": "res://scenes/main.tscn", "ops": [
            {"op": "instance_node", "parent": ".", "scene": "res://prefabs/crate.tscn",
             "name": "CrateA", "props": {"position": [2, 0, 0]}}]})
        d = c.call("describe", {"scene": "res://scenes/main.tscn"})
        paths = [n["p"] for n in d.get("nodes", [])]
        crate = next((n for n in d.get("nodes", []) if n["p"] == "CrateA"), {})
        pos = crate.get("pos", [0, 0, 0])
        rec("instance_node", r.get("ok") is True and "CrateA/Shape" in paths
            and "CrateA/Mesh" in paths and abs(pos[0] - 2) < 0.01,
            {"paths": paths, "pos": pos, "err": r.get("failed_at")},
            int((time.time() - t) * 1000))

        # An instanced subtree packed once must not be serialised twice, or every reload
        # doubles its children. Paths must stay unique and stable across reads.
        d2 = c.call("describe", {"scene": "res://scenes/main.tscn"})
        paths2 = [n["p"] for n in d2.get("nodes", [])]
        rec("instance_node does not double children",
            len(paths2) == len(set(paths2)) and paths2 == paths,
            {"paths": paths2}, int((time.time() - t) * 1000))

        # ---- duplicate_node
        t = time.time()
        r = c.call("edit", {"scene": "res://scenes/main.tscn", "ops": [
            {"op": "duplicate_node", "node": "CrateA", "name": "CrateB"}]})
        d = c.call("describe", {"scene": "res://scenes/main.tscn"})
        paths = [n["p"] for n in d.get("nodes", [])]
        rec("duplicate_node", r.get("ok") is True and "CrateB" in paths
            and "CrateB/Shape" in paths,
            {"paths": paths, "err": r.get("failed_at")}, int((time.time() - t) * 1000))

        # ---- reparent
        t = time.time()
        r = c.call("edit", {"scene": "res://scenes/main.tscn", "ops": [
            {"op": "reparent", "node": "CrateB", "parent": "CrateA"}]})
        d = c.call("describe", {"scene": "res://scenes/main.tscn"})
        paths = [n["p"] for n in d.get("nodes", [])]
        rec("reparent", r.get("ok") is True and "CrateA/CrateB" in paths,
            {"paths": paths}, int((time.time() - t) * 1000))

        # reparent into own descendant must fail
        r = c.call("edit", {"scene": "res://scenes/main.tscn", "ops": [
            {"op": "reparent", "node": "CrateA", "parent": "CrateA/CrateB"}]})
        rec("reparent into descendant refused",
            r.get("ok") is False and r.get("code") == "E_ARG", r.get("code"))

        # ---- connect + disconnect
        c.call("edit", {"scene": "res://scenes/main.tscn", "ops": [
            {"op": "add_node", "parent": ".", "type": "Node", "name": "Relay"}]})
        r = c.call("edit", {"scene": "res://scenes/main.tscn", "ops": [
            {"op": "connect", "from": "CrateA", "signal": "tree_entered", "to": "Relay",
             "method": "queue_free"}]})
        txt = (PROJECT / "scenes" / "main.tscn").read_text(encoding="utf-8")
        had = "[connection" in txt and "tree_entered" in txt
        t = time.time()
        d2 = c.call("edit", {"scene": "res://scenes/main.tscn", "ops": [
            {"op": "disconnect", "from": "CrateA", "signal": "tree_entered",
             "to": "Relay", "method": "queue_free"}]})
        txt2 = (PROJECT / "scenes" / "main.tscn").read_text(encoding="utf-8")
        rec("disconnect removes it", had and d2.get("ok") is True
            and "tree_entered" not in txt2, {"had": had, "err": d2.get("failed_at")},
            int((time.time() - t) * 1000))

        # ---- save_as
        t = time.time()
        r = c.call("edit", {"scene": "res://scenes/main.tscn",
                            "save_as": "res://scenes/variant.tscn",
                            "ops": [{"op": "rename", "node": "Relay", "name": "Relay2"}]})
        variant = PROJECT / "scenes" / "variant.tscn"
        original = (PROJECT / "scenes" / "main.tscn").read_text(encoding="utf-8")
        rec("save_as writes a variant", r.get("ok") is True and variant.is_file()
            and "Relay2" in variant.read_text(encoding="utf-8") and "Relay2" not in original,
            {"saved_to": r.get("saved_to")}, int((time.time() - t) * 1000))

        r = c.call("edit", {"scene": "res://scenes/main.tscn",
                            "save_as": "C:/outside.tscn", "ops": []})
        rec("save_as outside project refused",
            r.get("ok") is False and r.get("code") in ("E_ARG", "E_PATH"), r.get("code"))

        # ---- pagination
        full = c.call("describe", {"scene": "res://scenes/main.tscn"})
        page = c.call("describe", {"scene": "res://scenes/main.tscn", "offset": 1, "limit": 2})
        rec("describe pagination", page.get("count") == full.get("count")
            and page.get("returned") == 2 and len(page.get("nodes", [])) == 2,
            {"total": full.get("count"), "returned": page.get("returned")})

        # ---- error codes
        r = c.call("edit", {"scene": "res://scenes/main.tscn", "ops": [
            {"op": "set_prop", "node": "Nope", "props": {"x": 1}}]})
        rec("error carries E_NO_NODE", r.get("code") == "E_NO_NODE", r.get("code"))
        # A client reading result["error"] should get the reason, not None.
        rec("edit failure explains itself", "Nope" in str(r.get("error", "")),
            {"error": r.get("error")})
        r = c.call("edit", {"scene": "res://scenes/main.tscn", "ops": [
            {"op": "set_prop", "node": ".", "props": {"not_a_prop": 1}}]})
        rec("error carries E_PROP", r.get("code") == "E_PROP", r.get("code"))
        r = c.call("edit", {"scene": "res://scenes/main.tscn", "ops": [
            {"op": "instance_node", "parent": ".", "scene": "res://nope.tscn"}]})
        rec("error carries E_LOAD", r.get("code") == "E_LOAD", r.get("code"))

        # ---- rollback reports what it actually touched
        t = time.time()
        c.call("tx", {"action": "checkpoint", "tag": "compare"})
        c.call("edit", {"scene": "res://scenes/main.tscn", "ops": [
            {"op": "add_node", "parent": ".", "type": "Node3D", "name": "Touched"}]})
        rb = c.call("tx", {"action": "rollback"})
        rec("rollback restores only changed files",
            rb.get("ok") is True and rb.get("restored") == 1 and rb.get("unchanged", 0) >= 1
            and any("main.tscn" in str(f) for f in rb.get("files", [])),
            {"restored": rb.get("restored"), "unchanged": rb.get("unchanged"),
             "files": rb.get("files")}, int((time.time() - t) * 1000))

        # ---- audit log: real file, real entries
        audit_file = AUDIT
        lines = [json.loads(x) for x in audit_file.read_text(encoding="utf-8").splitlines()
                 if x.strip()] if audit_file.is_file() else []
        edits = [x for x in lines if x.get("verb") == "edit"]
        rec("audit log records mutations", len(edits) > 0
            and all("result" in x and "request" in x for x in edits),
            {"lines": len(lines), "edits": len(edits), "path": str(audit_file)})

        # ---- auth: a request without the token is refused
        t = time.time()
        s = socket.create_connection(("127.0.0.1", PORT), timeout=20)
        s.sendall(b'{"jsonrpc":"2.0","id":1,"method":"ping","params":{}}\n')
        reply = json.loads(s.makefile("rb").readline())
        s.close()
        rec("missing token refused", reply.get("error", {}).get("code") == -32001,
            reply.get("error"), int((time.time() - t) * 1000))

        # ---- rate limiting: pipelined burst must be throttled, daemon must survive
        t = time.time()
        burst = 200  # 4x the configured limit, one window at any throughput
        raw = b"".join(json.dumps({"jsonrpc": "2.0", "id": i, "method": "ping",
                                   "params": {}, "token": tok}).encode() + b"\n"
                       for i in range(burst))
        s = socket.create_connection(("127.0.0.1", PORT), timeout=30)
        s.sendall(raw)
        s.settimeout(20)
        got = b""
        try:
            while got.count(b"\n") < burst:
                chunk = s.recv(65536)
                if not chunk:
                    break
                got += chunk
        except socket.timeout:
            pass
        s.close()
        replies = []
        for ln in got.splitlines():
            try:
                replies.append(json.loads(ln))
            except ValueError:
                pass
        throttled = [x for x in replies if x.get("error", {}).get("code") == -32002]
        time.sleep(1.2)  # let the fixed window roll over before checking the daemon still serves
        alive = c.call("ping").get("ok") is True
        rec("rate limit throttles a burst",
            len(throttled) > 0 and len(replies) >= burst * 0.9 and alive,
            {"replies": len(replies), "throttled": len(throttled), "alive": alive},
            int((time.time() - t) * 1000))

        c.call("shutdown")
        c.close()
    finally:
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            kill()
        try:
            log.close()
        except Exception:
            pass

    # ---- read-only mode
    proc2, log2 = start({"AGENTD_READ_ONLY": "1"})
    try:
        tok2 = token_from_log(LOG, timeout=40)
        c2 = Agentd(port=PORT, token=tok2, timeout=60)
        r = c2.call("edit", {"scene": "res://scenes/main.tscn",
                             "ops": [{"op": "add_node", "type": "Node", "name": "X"}]})
        rec("read-only refuses edit", r.get("ok") is False and r.get("code") == "E_READ_ONLY",
            r.get("code"))
        p = c2.call("ping")
        rec("read-only still reads", p.get("ok") is True)
        d = c2.call("describe", {"scene": "res://scenes/main.tscn"})
        rec("read-only describe works", d.get("ok") is True)
        c2.call("shutdown")
        c2.close()
    finally:
        try:
            proc2.wait(timeout=10)
        except subprocess.TimeoutExpired:
            kill()
        try:
            log2.close()
        except Exception:
            pass

    print("\n=== SUMMARY ===")
    for name, status, ms, detail in rows:
        print(f"{status:4} {name:38} {ms:>6} ms  {'' if status == 'OK' else detail}")
    ok = [r for r in rows if r[1] == "OK"]
    print(f"\n{len(ok)}/{len(rows)} ops checks passed")
    return 0 if len(ok) == len(rows) else 1


if __name__ == "__main__":
    sys.exit(main())
