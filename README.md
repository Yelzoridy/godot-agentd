# godot-agentd

**One long-lived Godot process your AI agent talks to.** Six verbs over JSON-RPC. No per-call
engine boot. Works on stock Godot - no fork, no editor plugin.

Unofficial. Not affiliated with the Godot Foundation.

## Numbers

Measured on Windows 11, Godot 4.7.2, 16-core:

| | Cold subprocess | agentd |
|---|---|---|
Tool call round-trip | 1,400-3,500 ms | **7 ms** |
Build a 19-op playable scene | 19 boots | **1 call, 12 ms** |
Read the scene tree | parse `.tscn` | **6 ms** |
Check every script | 1.4 s *per file* | **1.1 s total** |
Checkpoint + rollback | impossible | **35 ms** |

The 19-op scene has collision, a `CharacterBody3D` player, a camera rig, an `Area3D` pickup, a HUD,
three scripts and a persisted signal connection - built from an **empty** `Node3D`. The test then
runs 240 frames, asserts the player **falls and lands**, and asserts the **official Godot binary**
loads the result.

**53/53 checks pass**: `daemon/test_agentd.py` 16, `mcp/test_mcp.py` 11,
`daemon/test_robustness.py` 19, `examples/build_game.py` 7.

## Install

Tested on **Godot 4.7.2** and **Python 3.13** on Windows 11. Other Godot versions and
platforms are untested - see [Limits](#limits).

```bat
install.cmd C:\path\to\YourGame
run.cmd C:\path\to\YourGame C:\path\to\Godot_v4.7.2-stable_win64.exe
```

```
AGENTD_READY port=9701 token=6f2a... engine=4.7.2.stable project=C:/path/to/YourGame
```

## Use from any MCP client

The bridge is **stdlib only** - nothing to install.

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

Exposes `godot_ping`, `godot_describe`, `godot_query`, `godot_edit`, `godot_check`, `godot_run`,
`godot_tx`. Any client that speaks MCP over stdio should work. It is verified against a **reference client**
in `mcp/test_mcp.py`, not yet against Claude, Copilot, Cline or Cursor specifically - see
[Limits](#limits).

## The six verbs

| Verb | Does |
|---|---|
`describe` | scene tree with stable handles - path, class, position, layers, script, groups |
`query` | filter by type prefix, name substring, or field presence |
`edit` | atomic batched ops, optional `dry_run`, returns a diff |
`check` | parse/type errors with `file:line`, all files in one process |
`run` | headless N frames at fixed 60 fps, classified output |
`tx` | `checkpoint` / `rollback` / `list` over `.tscn` and `.gd` |

### `edit` ops

`add_node` `set_prop` `remove_node` `rename` `set_resource` `set_script` `connect` `add_group`

- `set_resource` creates a `Shape3D`/`Mesh`/`Material` and assigns it - plain JSON can't carry a
  Resource, so this is how collision and meshes exist at all.
- `connect` validates signal, method **and arity** before wiring, so a mismatch fails at edit time
  instead of at runtime.
- Nothing is saved if any op fails.

Scenes are written by `PackedScene.pack()` + `ResourceSaver.save()`, never by generating `.tscn`
text - which is why the output always opens in the editor.

Full spec: [`docs/protocol.md`](docs/protocol.md)

## Example: build a game in one call

`examples/build_game.py` builds **Coin Rush** - floor, auto-running player, camera rig, HUD and
three coin pickups with signal wiring - from an empty `Node3D`, using **38 ops in a single `edit`
call (24 ms)**. Then it checks, plays 420 headless frames and asserts the score:

```bat
set GODOT_EXE=C:\path\to\Godot_v4.7.2-stable_win64.exe
python examples\build_game.py
```

```
OK   build 38 ops in one call (24 ms)
OK   scene has 20 nodes (expected 20); player groups=[['player']]
OK   3 connections + 3 scripts persisted (3662 bytes)
OK   check clean (3 scripts, mode=scan)
OK   played 420 frames (1183 ms): ['SCORE 1', 'SCORE 2', 'SCORE 3']
OK   official editor imports the scene
OK   official runtime loads it: LOAD_OK nodes=20
PASS
```

The only files written by hand are three ten-line scripts - which is what a real agent does with
its own file tools. Every node, shape, mesh, group, script attachment and signal connection comes
from the daemon.

## Limits

What has *not* been proven, so you can calibrate the claims above:

| Claim you might assume | Reality |
|---|---|
| Works with a small local model | **Untested.** No measurement of 4B/7B tool-selection against these verbs. |
| Token savings | **Estimated** from character counts, not measured with a tokenizer. |
| Cross-platform | **Windows only.** The daemon is GDScript and should be portable; unproven. |
| Long-running stability | **Untested** beyond a few minutes per session. |
| Works in named MCP apps | Tested against a reference client only. |
| Godot 4.2-4.6 | **Untested.** Only 4.7.2 has been run. |
| Concurrent edits with a human in the editor | **Unsupported.** One writer at a time; there is no lock. |
| Deep hierarchies | `check`/scan stop at depth 8. |

## Security

Runs your game and writes your project - **remote code execution by design**.

- binds `127.0.0.1` only, hard-coded
- per-session token on every request
- `edit` refuses paths outside the project

Read [`SECURITY.md`](SECURITY.md).

## Not in scope

Editor UI automation (use [godot-ai](https://github.com/hi-godot/godot-ai)), one daemon per
project, single-threaded `run`/`check`.

## Roadmap

See [`ROADMAP.md`](ROADMAP.md).

MIT.
