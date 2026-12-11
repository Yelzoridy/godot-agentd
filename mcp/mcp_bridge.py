#!/usr/bin/env python3
"""MCP stdio bridge for agentd.

Exposes the agentd verbs as MCP tools, plus read-only scene resources and task prompts, so any
MCP client can drive a live Godot session without writing a client.

Standard library only - no `pip install`.

Finding the token, cheapest first:

    AGENTD_TOKEN=<token>              explicit
    AGENTD_TOKEN_FILE=<path>          a file holding it
    AGENTD_PROJECT=<project dir>      reads <project>/agentd/token, which install.cmd writes
    (running from inside the project)  same thing, discovered by walking up

Self-test and config, so a client can be wired without guessing:

    python mcp_bridge.py --check
    python mcp_bridge.py --print-config
"""
import argparse
import json
import os
import shutil
import socket
import subprocess
import sys
import time

HOST = "127.0.0.1"
PORT = int(os.environ.get("AGENTD_PORT", "9701"))
TOKEN = os.environ.get("AGENTD_TOKEN", "")
TIMEOUT = int(os.environ.get("AGENTD_TIMEOUT", "180"))
AUTOSTART = os.environ.get("AGENTD_AUTOSTART", "") == "1"
GODOT_EXE = os.environ.get("AGENTD_GODOT_EXE", "")

VERSION = "0.4.3"


class Agentd:
    def __init__(self):
        self.sock = None
        self.buf = b""
        self._id = 0

    def _close(self):
        if self.sock is not None:
            try:
                self.sock.close()
            except OSError:
                pass
            self.sock = None
            self.buf = b""

    def _autostart(self):
        global TOKEN
        proj = os.environ.get("AGENTD_PROJECT", "").strip()
        if not proj:
            cur = os.path.abspath(os.getcwd())
            for _ in range(10):
                if os.path.isfile(os.path.join(cur, "project.godot")):
                    proj = cur
                    break
                parent = os.path.dirname(cur)
                if parent == cur:
                    break
                cur = parent
        if not proj or not os.path.isfile(os.path.join(proj, "project.godot")):
            raise RuntimeError("AGENTD_AUTOSTART=1 requires AGENTD_PROJECT pointing to a Godot project")
        if not GODOT_EXE or not os.path.isfile(GODOT_EXE):
            raise RuntimeError("AGENTD_AUTOSTART=1 requires AGENTD_GODOT_EXE pointing to Godot")
        agentd_dir = os.path.join(proj, "agentd")
        os.makedirs(agentd_dir, exist_ok=True)
        daemon_dst = os.path.join(agentd_dir, "agentd.gd")
        if not os.path.isfile(daemon_dst):
            daemon_src = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "daemon", "agentd.gd"))
            if os.path.isfile(daemon_src):
                shutil.copyfile(daemon_src, daemon_dst)
        env = os.environ.copy()
        env["AGENTD_PORT"] = str(PORT)
        log_path = os.path.join(agentd_dir, "autostart.log")
        log_f = open(log_path, "wb")
        kwargs = {"stdout": log_f, "stderr": subprocess.STDOUT, "env": env}
        if os.name == "nt":
            kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.DETACHED_PROCESS
        else:
            kwargs["start_new_session"] = True
        subprocess.Popen([GODOT_EXE, "--headless", "--path", proj, "--script", "res://agentd/agentd.gd"], **kwargs)
        log_f.close()
        deadline = time.time() + 25.0
        while time.time() < deadline:
            try:
                s = socket.create_connection((HOST, PORT), timeout=1.0)
                s.close()
                if not TOKEN:
                    TOKEN = resolve_token()
                return
            except OSError:
                time.sleep(0.15)
        raise TimeoutError(f"autostarted agentd did not listen on {HOST}:{PORT} within 25s")

    def _connect(self):
        if self.sock is not None:
            return
        try:
            self.sock = socket.create_connection((HOST, PORT), timeout=10)
        except OSError:
            if not AUTOSTART:
                raise
            self._autostart()
            self.sock = socket.create_connection((HOST, PORT), timeout=10)
        self.sock.settimeout(TIMEOUT)

    def _call_once(self, method, params):
        self._connect()
        self._id += 1
        req = {"jsonrpc": "2.0", "id": self._id, "method": method, "params": params or {}}
        if TOKEN:
            req["token"] = TOKEN
        self.sock.sendall(json.dumps(req).encode() + b"\n")
        while b"\n" not in self.buf:
            chunk = self.sock.recv(1 << 16)
            if not chunk:
                self._close()
                raise ConnectionError("agentd closed the connection")
            self.buf += chunk
        line, self.buf = self.buf.split(b"\n", 1)
        msg = json.loads(line)
        if "error" in msg:
            raise RuntimeError(msg["error"].get("message", "agentd error"))
        return msg["result"]

    def call(self, method, params=None):
        try:
            return self._call_once(method, params)
        except (OSError, ConnectionError):
            self._close()
            if not AUTOSTART:
                raise
            self._autostart()
            return self._call_once(method, params)


DAEMON = Agentd()

TOOLS = [
    {
        "name": "godot_ping",
        "description": "Check the Godot session is alive. Returns engine version, project path, "
                       "scene and script counts.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "godot_describe",
        "description": "Read a scene as a compact node tree with stable handles. Returns each "
                       "node's path, class, name, position, collision layers, script and groups. "
                       "Prefer this over reading .tscn text.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "scene": {"type": "string",
                          "description": "res:// path. Defaults to the project's main scene."},
                "offset": {"type": "integer",
                           "description": "First node index to return, 0-based."},
                "limit": {"type": "integer",
                          "description": "Maximum nodes to return (0 = all)."},
                "props": {"type": "array", "items": {"type": "string"},
                          "description": "Extra node properties to include."},
            },
        },
    },
    {
        "name": "godot_query",
        "description": "Filtered scene tree - ask for what you need instead of receiving "
                       "everything. where compares properties: {'layers': '>0'}, {'visible': "
                       "'==true'}. List extra properties in props to compare against them.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "scene": {"type": "string"},
                "type": {"type": "string",
                         "description": "Class prefix, e.g. 'Collision' matches CollisionShape3D."},
                "name": {"type": "string", "description": "Case-insensitive substring."},
                "has": {"type": "string",
                        "description": "Entry field that must exist: layers, script, groups, pos."},
                "props": {"type": "array", "items": {"type": "string"},
                          "description": "Extra node properties to include and compare."},
                "where": {"type": "object",
                          "description": "field -> expression, e.g. {\"layers\": \">=4\"}."},
            },
        },
    },
    {
        "name": "godot_edit",
        "description": "Mutate a scene atomically and save it. Ops: add_node, set_prop, "
                       "remove_node, rename, set_script, connect, disconnect, add_group, "
                       "reparent, duplicate_node, instance_node, set_cell, set_texture, and "
                       "set_resource (creates Shape3D/Mesh/Material/Texture and assigns it; "
                       "preset=standard_material|unshaded_material|box_shape|sphere_shape|"
                       "capsule_shape|cylinder_shape|box_mesh|sphere_mesh). save_as writes a "
                       "variant to a new path. Returns a diff. Nothing is saved if any op fails.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "scene": {"type": "string"},
                "dry_run": {"type": "boolean", "description": "Validate and diff without saving."},
                "save_as": {"type": "string", "description": "res:// path to save the result to."},
                "ops": {"type": "array", "items": {"type": "object"},
                        "description": "Op objects, applied in order."},
            },
            "required": ["scene", "ops"],
        },
    },
    {
        "name": "godot_read",
        "description": "Read a text file inside the project, as numbered lines. Offset and "
                       "limit page through long scripts so replies stay small.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "res:// path."},
                "offset": {"type": "integer", "description": "First line, 0-based."},
                "limit": {"type": "integer", "description": "Line count, default 400."},
            },
            "required": ["path"],
        },
    },
    {
        "name": "godot_write",
        "description": "Write a text file inside the project. mode=overwrite|append|patch; "
                       "patch replaces old with text and refuses unless it matches expect times, "
                       "so a blind replace cannot hit the wrong place. When the path ends in .gd the "
                       "result reports compiles=false if the script will not parse - the write still "
                       "happens, so fix it before running the game.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "res:// path."},
                "text": {"type": "string"},
                "mode": {"type": "string", "enum": ["overwrite", "append", "patch"]},
                "old": {"type": "string", "description": "Required for mode=patch."},
                "expect": {"type": "integer", "description": "Required match count, default 1."},
            },
            "required": ["path", "text"],
        },
    },
    {
        "name": "godot_check",
        "description": "Parse/type-check GDScript. Default mode runs every file in one engine "
                       "process (~1.1 s total). Use mode=exact for per-file exit codes.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "files": {"type": "array", "items": {"type": "string"},
                          "description": "res:// paths. Omit to check every script."},
                "mode": {"type": "string", "enum": ["scan", "exact"],
                         "description": "scan (fast, default) or exact (slow, per file)."},
            },
        },
    },
    {
        "name": "godot_run",
        "description": "Run the game headless for N frames at fixed 60 fps and return classified "
                       "output: errors, warnings and up to 20 printed lines. physics=true steps "
                       "the scene in a probe and returns body positions, velocities, contacts and "
                       "is_on_floor, so you can prove a player actually landed. Blocks while "
                       "running.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "frames": {"type": "integer", "description": "Default 300."},
                "scene": {"type": "string", "description": "Optional res:// scene to run."},
                "physics": {"type": "boolean",
                            "description": "Return body state instead of console output."},
                "inputs": {
                    "type": "array",
                    "description": "Optional scripted input events: [{frame, action|key, pressed?, strength?}].",
                    "items": {"type": "object"},
                },
            },
        },
    },
    {
        "name": "godot_tx",
        "description": "Transaction control over .tscn and .gd files. checkpoint snapshots them "
                       "in memory; rollback restores the last checkpoint.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["checkpoint", "rollback", "list"]},
                "tag": {"type": "string"},
            },
            "required": ["action"],
        },
    },
    {
        "name": "godot_capture",
        "description": "Render N frames of a scene in a real renderer process and save a PNG "
                       "screenshot. Returns path, dimensions, byte size, and non_black_ratio.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "scene": {"type": "string", "description": "Optional res:// scene path."},
                "out": {"type": "string", "description": "Output res:// PNG path (default res://agentd/capture.png)."},
                "frames": {"type": "integer", "description": "Render frames before capture (default 15)."},
                "width": {"type": "integer", "description": "Image width (default 640)."},
                "height": {"type": "integer", "description": "Image height (default 360)."},
                "driver": {"type": "string", "description": "Optional rendering driver override (e.g. opengl3)."},
                "camera": {
                    "type": "object",
                    "description": "Optional temporary Camera3D: {pos:[x,y,z], look_at:[x,y,z], fov?:70}.",
                },
            },
        },
    },
    {
        "name": "godot_project",
        "description": "Typed project.godot operations via ProjectSettings.save(). Ops: "
                       "get_setting, set_setting, add_autoload, remove_autoload, "
                       "add_input_action, remove_input_action.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "ops": {"type": "array", "items": {"type": "object"},
                        "description": "Project settings ops applied in order."},
            },
            "required": ["ops"],
        },
    },
]

VERB = {
    "godot_ping": "ping",
    "godot_describe": "describe",
    "godot_query": "query",
    "godot_edit": "edit",
    "godot_read": "read",
    "godot_write": "write",
    "godot_check": "check",
    "godot_run": "run",
    "godot_tx": "tx",
    "godot_capture": "capture",
    "godot_project": "project",
}

SCENE_PREFIX = "godot://scene/"

PROMPTS = [
    {
        "name": "build_player",
        "description": "Add a controllable player (body, collision, mesh, movement script) and "
                       "prove it falls and lands.",
        "arguments": [{"name": "scene", "description": "res:// scene to edit", "required": True}],
    },
    {
        "name": "add_collision",
        "description": "Give existing meshes matching collision shapes without duplicating nodes.",
        "arguments": [{"name": "scene", "description": "res:// scene to inspect", "required": True}],
    },
    {
        "name": "fix_errors",
        "description": "Run the project, read the errors, fix the scripts, re-run until clean.",
        "arguments": [],
    },
]


def prompt_text(name, args):
    scene = args.get("scene") or "<the project's main scene>"
    if name == "build_player":
        return (
            f"Work on {scene} through the godot_* tools only.\n"
            "1. godot_describe to see what already exists.\n"
            "2. godot_edit with add_node to create a CharacterBody3D named Player, a "
            "CollisionShape3D child with set_resource preset=capsule_shape, and a MeshInstance3D "
            "child with set_resource preset=box_mesh.\n"
            "3. godot_write a player.gd extending CharacterBody3D that reads input and calls "
            "move_and_slide(). The write answers compiles=true or false by itself - if it is false, "
            "godot_check for the reason and patch the script until the write says true.\n"
            "4. Only then godot_edit set_script on Player.\n"
            "5. godot_run with physics=true and frames=120 and report the player's position and "
            "whether it is on the floor. Do not claim it works without that call.")
    if name == "add_collision":
        return (
            f"Inspect {scene} with godot_query type=MeshInstance3D. For each mesh that should be "
            "solid, add a CollisionShape3D child plus a StaticBody3D (or reuse an existing body) "
            "with set_resource preset=box_shape sized from the mesh, and put it on the intended "
            "collision layer. Then godot_run physics=true to confirm bodies rest on it instead of "
            "falling through.")
    return (
        "1. godot_check to list parse errors.\n"
        "2. godot_read each failing script, godot_write mode=patch to fix only the reported "
        "lines.\n"
        "3. Repeat until godot_check reports none.\n"
        "4. godot_run frames=180 and fix any runtime errors the same way. Report the final "
        "error count, not an opinion.")


def text_result(payload):
    return {"content": [{"type": "text", "text": json.dumps(payload, separators=(",", ":"))}]}


def error_result(message):
    return {"content": [{"type": "text", "text": json.dumps({"ok": False, "error": message})}],
            "isError": True}


def project_root():
    """Ask the daemon for the project path so resources can never point outside it."""
    root = DAEMON.call("ping").get("project", "")
    return os.path.realpath(root) if root else ""


def scene_resources(limit=300):
    root = project_root()
    if not root:
        return []
    out = []
    for base, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if not d.startswith(".") and d not in ("addons", "agentd")]
        for fn in files:
            if not fn.endswith(".tscn"):
                continue
            full = os.path.join(base, fn)
            rel = os.path.relpath(full, root).replace("\\", "/")
            out.append({
                "uri": SCENE_PREFIX + rel,
                "name": rel,
                "mimeType": "text/plain",
                "description": "scene",
            })
            if len(out) >= limit:
                return out
    out.sort(key=lambda r: r["name"])
    return out


def read_resource(uri):
    if not uri.startswith(SCENE_PREFIX):
        raise ValueError(f"unsupported uri: {uri}")
    rel = uri[len(SCENE_PREFIX):]
    root = project_root()
    full = os.path.realpath(os.path.join(root, rel))
    if not full.startswith(root + os.sep) and full != root:
        raise ValueError(f"uri escapes the project: {uri}")
    if not os.path.isfile(full):
        raise ValueError(f"no such resource: {uri}")
    res = DAEMON.call("read", {"path": "res://" + rel, "limit": 20000})
    return {
        "contents": [{
            "uri": uri,
            "mimeType": "text/plain",
            "text": "\n".join(res.get("lines", [])),
        }]
    }


def handle(msg):
    method = msg.get("method")

    if method == "initialize":
        return {
            "protocolVersion": msg.get("params", {}).get("protocolVersion", "2024-11-05"),
            "capabilities": {"tools": {"listChanged": False}, "resources": {}, "prompts": {}},
            "serverInfo": {"name": "godot-agentd", "version": VERSION},
        }
    if method == "notifications/initialized":
        return None
    if method == "ping":
        return {}
    if method == "tools/list":
        return {"tools": TOOLS}
    if method == "resources/list":
        return {"resources": scene_resources()}
    if method == "resources/read":
        try:
            return read_resource((msg.get("params") or {}).get("uri", ""))
        except Exception as exc:
            return {"error": {"code": -32602, "message": f"{type(exc).__name__}: {exc}"}}
    if method == "prompts/list":
        return {"prompts": PROMPTS}
    if method == "prompts/get":
        params = msg.get("params") or {}
        name = params.get("name")
        if name not in {p["name"] for p in PROMPTS}:
            return {"error": {"code": -32602, "message": f"unknown prompt: {name}"}}
        return {
            "description": next(p["description"] for p in PROMPTS if p["name"] == name),
            "messages": [{"role": "user",
                          "content": {"type": "text",
                                      "text": prompt_text(name, params.get("arguments") or {})}}],
        }
    if method == "tools/call":
        params = msg.get("params", {}) or {}
        name = params.get("name")
        args = params.get("arguments", {}) or {}
        verb = VERB.get(name)
        if verb is None:
            return error_result(f"unknown tool: {name}")
        try:
            return text_result(DAEMON.call(verb, args))
        except Exception as exc:
            return error_result(f"{type(exc).__name__}: {exc}")
    if method is None:
        return None
    return {"error": {"code": -32601, "message": f"unknown method: {method}"}}


def serve():
    for raw in sys.stdin:
        line = raw.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            continue
        result = handle(msg)
        if result is None:
            continue
        reply = {"jsonrpc": "2.0", "id": msg.get("id")}
        if isinstance(result, dict) and "error" in result and "content" not in result:
            reply["error"] = result["error"]
        else:
            reply["result"] = result
        sys.stdout.write(json.dumps(reply) + "\n")
        sys.stdout.flush()
    return 0


def _read_token_file(path):
    try:
        with open(path, encoding="utf-8") as fh:
            return fh.read().strip()
    except OSError:
        return ""


def resolve_token():
    """Find the session token with as little ceremony as possible.

    Order: AGENTD_TOKEN, AGENTD_TOKEN_FILE, then <project>/agentd/token - where the project comes
    from AGENTD_PROJECT, or is found by walking up from the working directory.
    """
    tok = os.environ.get("AGENTD_TOKEN", "").strip()
    if tok:
        return tok
    path = os.environ.get("AGENTD_TOKEN_FILE", "")
    if path:
        tok = _read_token_file(path)
        if tok:
            return tok
    project = os.environ.get("AGENTD_PROJECT", "")
    if project:
        candidates = [os.path.join(project, "agentd", "token")]
    else:
        candidates = []
        cur = os.getcwd()
        for _ in range(5):
            candidates.append(os.path.join(cur, "agentd", "token"))
            parent = os.path.dirname(cur)
            if parent == cur:
                break
            cur = parent
    for cand in candidates:
        tok = _read_token_file(cand)
        if tok:
            return tok
    return ""


def cmd_check():
    """One command a user can run to prove their setup works."""
    try:
        info = DAEMON.call("ping")
    except Exception as exc:
        print(f"FAIL cannot reach agentd on {HOST}:{PORT} - {type(exc).__name__}: {exc}")
        if not TOKEN:
            print("no token found: set AGENTD_TOKEN, AGENTD_PROJECT=<project>, or run install.cmd")
        return 1
    print(json.dumps(info, indent=2))
    print("OK" if info.get("ok") else "FAIL")
    return 0 if info.get("ok") else 1


def cmd_print_config():
    """Print an MCP entry that matches how this process found its token."""
    env = {"AGENTD_PORT": str(PORT)}
    project = os.environ.get("AGENTD_PROJECT", "")
    if os.environ.get("AGENTD_TOKEN", "").strip():
        env["AGENTD_TOKEN"] = os.environ["AGENTD_TOKEN"].strip()
    elif project:
        env["AGENTD_PROJECT"] = project
    elif TOKEN:
        env["AGENTD_TOKEN"] = TOKEN
    else:
        env["AGENTD_TOKEN"] = "<token from AGENTD_READY, or run install.cmd>"
    print(json.dumps({"mcpServers": {"godot": {
        "command": sys.executable,
        "args": [str(os.path.abspath(__file__))],
        "env": env,
    }}}, indent=2))
    return 0


def main(argv=None):
    global TOKEN, PORT, HOST, TIMEOUT

    ap = argparse.ArgumentParser(description="MCP stdio bridge for a running agentd")
    ap.add_argument("--check", action="store_true",
                    help="connect to agentd, print what it is, exit 0 on success")
    ap.add_argument("--print-config", action="store_true",
                    help="print an MCP server entry for this setup and exit")
    ap.add_argument("--host", default=HOST)
    ap.add_argument("--port", type=int, default=PORT)
    ap.add_argument("--timeout", type=int, default=TIMEOUT)
    ap.add_argument("--token", default="", help="overrides the env and file lookup")
    args = ap.parse_args(argv)

    HOST, PORT, TIMEOUT = args.host, args.port, args.timeout
    TOKEN = args.token or resolve_token()

    if args.print_config:
        return cmd_print_config()
    if args.check:
        return cmd_check()

    if not TOKEN and os.environ.get("AGENTD_ALLOW_NO_TOKEN") != "1":
        print("warning: no token found. Set AGENTD_TOKEN, or run install.cmd so that "
              "<project>/agentd/token exists, or pass AGENTD_PROJECT=<project>.",
              file=sys.stderr)
    return serve()


if __name__ == "__main__":
    sys.exit(main())
