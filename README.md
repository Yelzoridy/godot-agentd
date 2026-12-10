# godot-agentd

**One long-lived Godot process your AI agent talks to.** JSON-RPC over a local socket, so a tool
call costs milliseconds instead of an engine boot.

Unofficial. Not affiliated with the Godot Foundation.

## Status

Prototype. Verified only on **Godot 4.7.2**, **Python 3.13**, **Windows 11**.

Not verified: other Godot versions, Linux, macOS, named MCP applications, or a small local model
driving it. There is **no lock**, so a human editing the same scene in the editor while the daemon
writes is unsupported. `check` and `run` block the session while they work.

## Numbers

Median of 3-5 repeats on Windows 11, Godot 4.7.2, headless. Full method and reproduction steps:
[`docs/benchmarks.md`](docs/benchmarks.md).

| Same work, both ways | Spawning a process per call | Warm agentd | Speed-up |
|---|---|---|---|
`describe` a 19-node scene | 165 ms | 7 ms | 24x |
`edit` 1 node + save | 168 ms | 7 ms | 25x |
`check` 3 scripts | 509 ms | 170 ms | 3x |
`run` 240 frames | 168 ms | 170 ms | **1.0x** |
8-step mixed session | 1,655 ms | 415 ms | 4x |

That game you just built: **1,089 nodes from 424 ops in 350 ms**. Real projects work too - the
official demo `3d/platformer` (626 nodes) opens, queries and re-saves cleanly through the daemon.

Warm engine boot 170 ms, daemon start 524 ms, so it repays its start in about three calls.

`run` gets **no** speed-up: it launches a child engine either way.

## Install

```bat
install.cmd C:\path\to\YourGame
run.cmd C:\path\to\YourGame C:\path\to\Godot_v4.7.2-stable_win64.exe
```

```
AGENTD_READY port=9701 token=6f2a... read_only=false engine=4.7.2.stable project=C:/Games/Demo
```

## MCP client

`mcp/mcp_bridge.py` is stdlib only - nothing to install. Verified against the reference client in
`mcp/test_mcp.py`.

```json
{
  "mcpServers": {
    "godot": {
      "command": "python",
      "args": ["C:/path/to/godot-agentd/mcp/mcp_bridge.py"],
      "env": { "AGENTD_PORT": "9701", "AGENTD_TOKEN": "<token from AGENTD_READY>" }
    }
  }
}
```

Tools: `godot_ping` `godot_describe` `godot_query` `godot_edit` `godot_read` `godot_write`
`godot_check` `godot_run` `godot_tx`.
Plus read-only scene resources (`godot://scene/<path>`) and three prompts: `build_player`,
`add_collision`, `fix_errors`.

## Verbs

| Verb | Does |
|---|---|
`ping` | liveness, engine version, project path, counts |
`describe` | scene tree with stable handles; `offset`/`limit` paging |
`query` | filter by type prefix, name substring, field presence, or `where: {"layers": ">=4"}` |
`edit` | batched ops, optional `dry_run`, `save_as`, returns a diff; nothing is saved if any op fails |
`read` | text file as paged lines |
`write` | `overwrite` / `append` / `patch`, where patch refuses unless the anchor matches `expect` times |
`check` | parse/type errors with `file:line`; whole project in one process |
`run` | headless N frames, classified output; `physics: true` returns body positions and velocities |
`tx` | `checkpoint` / `rollback` / `list` over `.tscn` and `.gd` |

### `edit` ops

`add_node` `set_prop` `remove_node` `rename` `reparent` `duplicate_node` `instance_node`
`set_resource` `set_texture` `set_cell` `set_script` `connect` `disconnect` `add_group`

- `set_resource` instantiates a `Resource` (`Shape3D`, `Mesh`, `Material`) and assigns it. Plain JSON
  cannot carry a Resource, so this is how collision, meshes and materials exist at all. Presets:
  `standard_material` `unshaded_material` `box_shape` `sphere_shape` `capsule_shape`
  `cylinder_shape` `box_mesh` `sphere_mesh`.
- `connect` checks the signal, the method and the arity before wiring, then connects with
  `CONNECT_PERSIST`.
- `instance_node` materialises the subtree by default so child edits persist; `link: true` keeps
  the reference instead.
- Scenes are written with `PackedScene.pack()` + `ResourceSaver.save()`, never by generating
  `.tscn` text.

Full spec: [`docs/protocol.md`](docs/protocol.md) - design: [`docs/architecture.md`](docs/architecture.md) -
recipes: [`docs/cookbook.md`](docs/cookbook.md)

## Examples

`examples/build_game.py` builds **Coin Rush** - floor, auto-running player, camera rig, HUD and
three coins - from an empty `Node3D` in a **single `edit` call of 38 ops**, then checks the
scripts, plays 420 headless frames and asserts the score.

`examples/verify_cookbook.py` executes the recipes in `docs/cookbook.md` and asserts what they
promise, including *the player lands on the floor*.

`benchmarks/game/bench.py` builds **Bench Arena** through the ops pipeline alone - floor, 12 pickups
wired to a HUD, four chasers and up to 343 stacked crates - then plays it headless and asserts the
score. `benchmarks/template/bench.py` does the same against the official Godot demo projects.

```bat
set GODOT_EXE=C:\path\to\Godot_v4.7.2-stable_win64.exe
python examples\build_game.py
```

```
OK   build 38 ops in one call (21 ms)
OK   scene has 20 nodes (expected 20); player groups=[['player']]
OK   3 connections + 3 scripts persisted (3666 bytes)
OK   check clean (3 scripts, mode=scan)
OK   played 420 frames (1183 ms): ['SCORE 1', 'SCORE 2', 'SCORE 3']
OK   official editor imports the scene
OK   official runtime loads it: LOAD_OK nodes=20
PASS
```

## Checks

111 assertions, all passing on the configuration above:

| Suite | Checks |
|---|---|
`daemon/test_agentd.py` | 16 |
`daemon/test_ops.py` | 18 |
`daemon/test_features.py` | 24 |
`daemon/test_robustness.py` | 19 |
`mcp/test_mcp.py` | 16 |
`examples/build_game.py` | 7 |
`examples/verify_cookbook.py` | 11 |

```bat
set GODOT_EXE=C:\path\to\Godot_v4.7.2-stable_win64.exe
python .github\run_suites.py
```

## Security

Runs your game and writes your project - remote code execution by design for whoever holds the
token.

- binds `127.0.0.1` only, hard-coded
- per-session token on every request
- every file verb is confined to `res://`
- `AGENTD_READ_ONLY=1` refuses `edit`, `write` and `run`
- JSONL audit log of every mutating call

Read [`SECURITY.md`](SECURITY.md).

## Not implemented

No editor UI automation, one project per daemon, no lock for concurrent editors, no LSP client, no
C++ engine patch. See [`ROADMAP.md`](ROADMAP.md) for what is blocked and why.

Benchmarks use the official Godot demos, MIT, (c) Godot Engine contributors.

MIT.
