#!/usr/bin/env python3
"""MCP stdio bridge for agentd.

Exposes the six agentd verbs as MCP tools so Claude, Copilot, Cline, Cursor or any other MCP
client can drive a live Godot session without writing a client.

Standard library only - no `pip install`.

    set AGENTD_TOKEN=<token from the AGENTD_READY line>
    python mcp_bridge.py

    # or wire it into a client:
    {"mcpServers": {"godot": {"command": "python",
                              "args": ["C:/path/to/mcp_bridge.py"],
                              "env": {"AGENTD_PORT": "9701", "AGENTD_TOKEN": "..."}}}}
"""
import json
import os
import socket
import sys

HOST = "127.0.0.1"
PORT = int(os.environ.get("AGENTD_PORT", "9701"))
TOKEN = os.environ.get("AGENTD_TOKEN", "")
TIMEOUT = int(os.environ.get("AGENTD_TIMEOUT", "180"))

VERSION = "0.2.0"


class Agentd:
    def __init__(self):
        self.sock = None
        self.buf = b""
        self._id = 0

    def _connect(self):
        if self.sock is not None:
            return
        self.sock = socket.create_connection((HOST, PORT), timeout=10)
        self.sock.settimeout(TIMEOUT)

    def call(self, method, params=None):
        self._connect()
        self._id += 1
        req = {"jsonrpc": "2.0", "id": self._id, "method": method, "params": params or {}}
        if TOKEN:
            req["token"] = TOKEN
        self.sock.sendall(json.dumps(req).encode() + b"\n")
        while b"\n" not in self.buf:
            chunk = self.sock.recv(1 << 16)
            if not chunk:
                self.sock = None
                raise ConnectionError("agentd closed the connection")
            self.buf += chunk
        line, self.buf = self.buf.split(b"\n", 1)
        msg = json.loads(line)
        if "error" in msg:
            raise RuntimeError(msg["error"].get("message", "agentd error"))
        return msg["result"]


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
            },
        },
    },
    {
        "name": "godot_query",
        "description": "Filtered scene tree - ask for what you need instead of receiving "
                       "everything.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "scene": {"type": "string"},
                "type": {"type": "string",
                         "description": "Class prefix, e.g. 'Collision' matches CollisionShape3D."},
                "name": {"type": "string", "description": "Case-insensitive substring."},
                "has": {"type": "string",
                        "description": "Entry field that must exist: layers, script, groups, pos."},
            },
        },
    },
    {
        "name": "godot_edit",
        "description": "Mutate a scene atomically. Ops: add_node, set_prop, remove_node, rename, "
                       "set_resource (creates Shape3D/Mesh/Material and assigns it), set_script, "
                       "connect (validates signal, method and arity), add_group. Returns a diff. "
                       "Nothing is saved if any op fails.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "scene": {"type": "string"},
                "dry_run": {"type": "boolean", "description": "Validate and diff without saving."},
                "ops": {"type": "array", "items": {"type": "object"},
                        "description": "Op objects, applied in order."},
            },
            "required": ["scene", "ops"],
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
                       "output: errors, warnings and up to 20 printed lines. Blocks while running.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "frames": {"type": "integer", "description": "Default 300."},
                "scene": {"type": "string", "description": "Optional res:// scene to run."},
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
]

VERB = {
    "godot_ping": "ping",
    "godot_describe": "describe",
    "godot_query": "query",
    "godot_edit": "edit",
    "godot_check": "check",
    "godot_run": "run",
    "godot_tx": "tx",
}


def text_result(payload):
    return {"content": [{"type": "text", "text": json.dumps(payload, separators=(",", ":"))}]}


def error_result(message):
    return {"content": [{"type": "text", "text": json.dumps({"ok": False, "error": message})}],
            "isError": True}


def handle(msg):
    method = msg.get("method")

    if method == "initialize":
        return {
            "protocolVersion": msg.get("params", {}).get("protocolVersion", "2024-11-05"),
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": {"name": "godot-agentd", "version": VERSION},
        }
    if method == "notifications/initialized":
        return None
    if method == "ping":
        return {}
    if method == "tools/list":
        return {"tools": TOOLS}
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


def main():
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


if __name__ == "__main__":
    if not TOKEN and os.environ.get("AGENTD_ALLOW_NO_TOKEN") != "1":
        print("warning: AGENTD_TOKEN is empty; agentd will refuse every request unless it was "
              "started with AGENTD_NO_TOKEN=1", file=sys.stderr)
    main()
