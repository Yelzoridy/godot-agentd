# agentd

**A long-lived Godot process your agent talks to. Six verbs, no per-call boot, works on stock Godot.**

Unofficial. Not affiliated with the Godot Foundation.

`agentd` is a persistent, agent-addressable session for [Godot 4](https://godotengine.org). Instead
of spawning the engine for every tool call and scraping its log, your agent opens one socket and
asks questions in JSON.

```
agent  <-- newline-delimited JSON-RPC over TCP -->  godot --headless --script res://agentd/agentd.gd
                                                    one process, alive for hours
```

## Measured, not claimed

Measured on Windows 11, Godot 4.7.2 stable, 16-core / 32 GB:

| Operation | Cold subprocess | agentd (warm) |
|---|---|---|
Round-trip call | 1,400 - 3,500 ms | **7 ms** |
Build a 19-op playable scene | 19 tool calls + 19 boots | **1 call, 13 ms** |
Read the scene tree | parse `.tscn` text | **6 ms** |
Checkpoint / rollback | not possible | **35 ms** |

The 19-op scene includes a floor with collision, a `CharacterBody3D` player with a capsule, a
camera rig, an `Area3D` pickup, a `CanvasLayer` HUD, a script on three nodes and a persisted signal
connection - built from an **empty** `Node3D`. The test then runs 240 frames and asserts the player
*actually falls and lands*, and that the **official Godot binary** loads the scene afterwards.

`15/15` daemon checks pass. See `daemon/test_agentd.py`.

## Quickstart

Requires Godot 4.2+ (any official build, editor or runtime), Python 3.9+ for the client.
Set `GODOT_EXE` to run the test suite.

```bat
git clone <this repo>
cd agentd

:: copy the daemon into your project
install.cmd C:\path\to\MyGame

:: start it (leave running)
run.cmd C:\path\to\MyGame "C:\path\to\Godot_v4.7.2-stable_win64.exe"
```

It prints one line:

```
AGENTD_READY port=9701 token=6f2a... engine=4.7.2.stable project=C:/path/to/MyGame
```

Then:

```python
from agentd_client import Agentd
c = Agentd(port=9701, token="6f2a...")

c.call("ping")
c.call("describe", {"scene": "res://scenes/main.tscn"})
c.call("edit", {"scene": "res://scenes/main.tscn", "ops": [
    {"op": "add_node", "parent": ".", "type": "CharacterBody3D", "name": "Player"},
    {"op": "set_script", "node": "Player", "script": "res://scripts/player.gd"},
    {"op": "add_node", "parent": "Player", "type": "CollisionShape3D", "name": "Shape"},
    {"op": "set_resource", "node": "Player/Shape", "prop": "shape",
     "type": "CapsuleShape3D", "props": {"radius": 0.4, "height": 1.8}},
]})
c.call("run", {"frames": 120})
```

## Running the tests

```bat
set GODOT_EXE=C:\path\to\Godot_v4.7.2-stable_win64.exe
python daemon\test_agentd.py
```

16 checks: auth refusal, describe, a 19-op playable-scene build, resource + script + signal
persistence, arity rejection, physics landing, rollback, both check paths, warm-call latency, and
that the **official Godot binary** imports and loads the agent-built scene.

## The six verbs

| Verb | Does |
|---|---|
`describe` | scene tree as compact JSON with stable integer handles |
`query` | filtered subtree - ask instead of receive |
`edit` | batched ops (`add_node`, `set_prop`, `remove_node`, `rename`, `set_resource`, `set_script`, `connect`), optional `dry_run`, returns a diff |
`check` | parse diagnostics per script |
`run` | headless N frames at fixed 60 fps, classified output |
`tx` | `checkpoint` / `rollback` / `list` |

Full request/response shapes: [`docs/protocol.md`](docs/protocol.md).

## Why not just spawn the engine?

| Problem | What it costs an agent |
|---|---|
Process-per-call | 1.4-3.5 s and a fresh context every time |
Errors are English text | the model must parse `SCRIPT ERROR: Parse Error: ...` |
No transactions | a failed 5-step edit leaves a half-written scene |
`.tscn` is text | hand-editing breaks on `parent="."`, uid churn, resource ids |

`agentd` edits scenes by **instantiating, mutating and re-packing** (`PackedScene.pack()` +
`ResourceSaver.save()`), so it cannot produce an invalid scene file. That is why the "official
editor loads it" test is part of the suite.

## What it deliberately does not do

- One project per daemon. `res://` is fixed at launch.
- Single-threaded: `run` and `check` block. Fine at these latencies; documented.
- `.tscn` snapshots only in `tx` - not `.gd` and not imported assets.
- No editor UI automation. Use [godot-ai](https://github.com/hi-godot/godot-ai) if you want that.

## Security

`agentd` **executes your game and writes your project files**. It is remote code execution by
design, for the local process that holds the token.

- Binds `127.0.0.1` only - hard-coded, not configurable.
- Every request must carry the session token printed on the `AGENTD_READY` line.
- `edit` refuses any path outside the project.

Read [`SECURITY.md`](SECURITY.md) before running it on a shared machine.

## Optional: a 65 MB runtime (v0.2)

Godot's editor binary is 172 MB and boots in ~1,010 ms. A `template_release` build of 4.7.2 with
`accesskit=no d3d12=no` is **65 MB** and boots in **356 ms** - 4.2x faster for headless work. The
build command and the patches that would make it more useful (`--check-only --json`, ungate
LSP/DAP) are in [`patches/`](patches/). None of it is required for `agentd` to work.

## Status

Prototype. The protocol is stable enough to build on, the verb set is deliberately small, and the
next work is resource-level ops coverage, an MCP bridge, and cross-platform testing.

MIT licensed.
