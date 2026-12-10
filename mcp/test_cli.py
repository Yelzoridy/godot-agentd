"""Verify the zero-friction path: install.cmd writes a token, the bridge finds it, --check works.

No AGENTD_TOKEN anywhere. The only thing the caller supplies is AGENTD_PROJECT, which is what a
client config carries.
"""
import json
import os
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT / "daemon"))
from agentd_client import token_from_log  # noqa: E402

GODOT = os.environ.get("GODOT_EXE", "godot")
WORK = Path(os.environ.get("TEMP", ".")) / "agentd_cli_test"
PROJECT = WORK / "MyGame"
LOG = WORK / "daemon.log"
PORT = 9701

rows = []


def rec(name, ok, detail="", ms=0):
    rows.append((name, "OK" if ok else "FAIL", ms, str(detail)[:150]))
    print(f"  {'OK  ' if ok else 'FAIL'} {name} ({ms} ms) {'' if ok else detail}", flush=True)


def setup():
    if WORK.exists():
        shutil.rmtree(WORK, ignore_errors=True)
    PROJECT.mkdir(parents=True)
    (PROJECT / "scenes").mkdir()
    (PROJECT / "project.godot").write_text(
        'config_version=5\n\n[application]\nconfig/name="CliTest"\n'
        'run/main_scene="res://scenes/main.tscn"\n'
        'config/features=PackedStringArray("4.7", "Forward Plus")\n', encoding="utf-8")
    (PROJECT / "scenes" / "main.tscn").write_text(
        '[gd_scene format=3]\n\n[node name="Main" type="Node3D"]\n', encoding="utf-8")


def clean_env(**extra):
    env = dict(os.environ)
    for key in ("AGENTD_TOKEN", "AGENTD_TOKEN_FILE", "AGENTD_PROJECT", "AGENTD_ALLOW_NO_TOKEN"):
        env.pop(key, None)
    env.update(extra)
    return env


def run_bridge(args, env):
    return subprocess.run([sys.executable, str(HERE / "mcp_bridge.py")] + args,
                          capture_output=True, text=True, timeout=120, env=env)


def wait_ready(timeout=120):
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

    # ---- install.cmd writes the daemon and a token
    t = time.time()
    installer = subprocess.run(["cmd", "/c", str(ROOT / "install.cmd"), str(PROJECT)],
                               capture_output=True, text=True, timeout=180)
    token_file = PROJECT / "agentd" / "token"
    token = token_file.read_text(encoding="utf-8").strip() if token_file.is_file() else ""
    rec("install.cmd installs daemon + token",
        installer.returncode == 0 and (PROJECT / "agentd" / "agentd.gd").is_file() and bool(token),
        {"exit": installer.returncode, "token_len": len(token),
         "out": installer.stdout.strip().splitlines()[-1:]},
        int((time.time() - t) * 1000))

    # running it twice must not rotate the token a client already has
    subprocess.run(["cmd", "/c", str(ROOT / "install.cmd"), str(PROJECT)],
                   capture_output=True, text=True, timeout=180)
    again = token_file.read_text(encoding="utf-8").strip() if token_file.is_file() else ""
    rec("install.cmd is idempotent", again == token and bool(token), {"same": again == token})

    # ---- --check before the daemon is up must fail, not hang
    t = time.time()
    r = run_bridge(["--check", "--timeout", "3"], clean_env(AGENTD_PROJECT=str(PROJECT)))
    rec("--check fails cleanly with no daemon",
        r.returncode != 0 and "cannot reach" in (r.stdout + r.stderr),
        r.stdout.strip().splitlines()[:1], int((time.time() - t) * 1000))

    # ---- start the daemon and check again, with no token in the environment
    log = LOG.open("w", encoding="utf-8")
    proc = subprocess.Popen(
        [GODOT, "--headless", "--path", str(PROJECT), "--script", "res://agentd/agentd.gd"],
        stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, env=clean_env())
    try:
        if not wait_ready():
            raise RuntimeError("daemon never opened the port")
        real = token_from_log(LOG, timeout=60)
        rec("daemon used the installed token", real == token,
            {"daemon": real[:6], "file": token[:6]})

        t = time.time()
        r = run_bridge(["--check"], clean_env(AGENTD_PROJECT=str(PROJECT)))
        payload = {}
        try:
            payload = json.loads(r.stdout.split("\nOK")[0])
        except (ValueError, IndexError):
            pass
        rec("--check succeeds with AGENTD_PROJECT only",
            r.returncode == 0 and payload.get("ok") is True,
            {"exit": r.returncode, "out": r.stdout.strip().splitlines()[:1]},
            int((time.time() - t) * 1000))

        # ---- a wrong token must be refused, not silently accepted
        r = run_bridge(["--check", "--token", "wrong"], clean_env())
        rec("--check rejects a wrong token", r.returncode != 0,
            {"exit": r.returncode, "out": r.stdout.strip().splitlines()[:1]})

        # ---- --print-config must not leak a placeholder that silently fails
        r = run_bridge(["--print-config"], clean_env(AGENTD_PROJECT=str(PROJECT)))
        cfg = json.loads(r.stdout) if r.returncode == 0 else {}
        env = cfg.get("mcpServers", {}).get("godot", {}).get("env", {})
        rec("--print-config points at the project",
            env.get("AGENTD_PROJECT") == str(PROJECT) and env.get("AGENTD_PORT") == str(PORT),
            env)

        subprocess.run([sys.executable, "-c",
                        "import socket;s=socket.create_connection(('127.0.0.1',9701),timeout=5);"
                        "s.sendall(b'{\"jsonrpc\":\"2.0\",\"id\":1,\"method\":\"shutdown\","
                        "\"params\":{},\"token\":\"%s\"}\\n'%s);s.close()" % (token, b""[0:0])],
                       capture_output=True, timeout=60)
    finally:
        try:
            proc.wait(timeout=20)
        except subprocess.TimeoutExpired:
            proc.kill()
        log.close()

    print("\n=== SUMMARY ===")
    for name, status, ms, detail in rows:
        print(f"{status:4} {name:44} {ms:>6} ms  {'' if status == 'OK' else detail}")
    ok = [r for r in rows if r[1] == "OK"]
    print(f"\n{len(ok)}/{len(rows)} cli checks passed")
    return 0 if len(ok) == len(rows) else 1


if __name__ == "__main__":
    sys.exit(main())
