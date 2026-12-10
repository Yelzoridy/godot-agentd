# godot-agentd

**One long-lived Godot process your AI agent talks to.** Six verbs over JSON-RPC, so a tool call
costs milliseconds instead of an engine boot.

Unofficial. Not affiliated with the Godot Foundation.

## Status

Prototype. Verified on **Godot 4.7.2**, **Python 3.13**, **Windows 11** - nothing else.

Not verified: other Godot versions, Linux, macOS, named MCP applications, sessions longer than a
few minutes, or behaviour with a small local model. There is **no lock**, so a human editing the
same scene in the editor while the daemon writes is unsupported.

## Numbers

Measured in that configuration:

| Operation | agentd |
|---|---|
Tool call round-trip (20 calls) | 6.9 ms each |
Same through the MCP bridge (10 calls) | 6.4 ms each |
`describe`, 20-node scene | 0-6 ms |
`edit`, 19 ops + save | 12-14 ms |
`edit`, 38 ops + save | 21-24 ms |
`check`, 3 scripts in one process | 1.09 s |
`tx` checkpoint / rollback | 8-35 ms / 35 ms |
`run`, 240 frames | 1.09-1.19 s |

For reference, the same work by spawning the engine per call measured **1,418-1,488 ms** for a
`--check-only` run and **3,562 ms** for a full-run startup.

## Install

```bat
install.cmd C:\path\to\YourGame
run.cmd C:\path\to\YourGame C:\path\to\Godot_v4.7.2-stable_win64.exe
```

```
AGENTD_READY port=9701 token=6f2a... engine=4.7.2.stable project=C:/path/to/YourGame
```

## MCP client

`mcp/mcp_bridge.py` is stdlib only - nothing to install. It is verified against the reference
client in `mcp/test_mcp.py`:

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

Tools: `godot_ping` `godot_describe` `godot_query` `godot_edit` `godot_check` `godot_run`
`godot_tx`.

## The six verbs

| Verb | Does |
|---|---|
`describe` | scene tree with stable handles - path, class, position, layers, script, groups |
`query` | filter by type prefix, name substring, or field presence |
`edit` | batched ops, optional `dry_run`, returns a diff; nothing is saved if any op fails |
`check` | parse/type errors with `file:line`, every script in one process |
`run` | headless N frames at fixed 60 fps, classified output |
`tx` | `checkpoint` / `rollback` / `list` over `.tscn` and `.gd` |

### `edit` ops

`add_node` `set_prop` `remove_node` `rename` `set_resource` `set_script` `connect` `add_group`

- `set_resource` instantiates a `Resource` (`Shape3D`, `Mesh`, `Material`) and assigns it to a
  property. Plain JSON cannot carry a Resource, so this is how collision, meshes and materials
  exist at all.
- `connect` checks that the signal exists, the method exists and the arity is satisfiable before
  wiring, then connects with `CONNECT_PERSIST`.
- Scenes are written with `PackedScene.pack()` + `ResourceSaver.save()` rather than by generating
  `.tscn` text, so the file is produced by the engine's own serialiser.

Full spec: [`docs/protocol.md`](docs/protocol.md)

## Example

`examples/build_game.py` builds **Coin Rush** - floor, auto-running player, camera rig, HUD and
three coin pickups - from an empty `Node3D` in a **single `edit` call of 38 ops**, then checks the
scripts, plays 420 headless frames and asserts the score.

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

Only three ten-line scripts are written by hand, which is what an agent does with its own file
tools.

## Checks

53 assertions, all passing on the configuration above:

| Suite | Checks |
|---|---|
`daemon/test_agentd.py` | 16 |
`mcp/test_mcp.py` | 11 |
`daemon/test_robustness.py` | 19 |
`examples/build_game.py` | 7 |

```bat
set GODOT_EXE=C:\path\to\Godot_v4.7.2-stable_win64.exe
python daemon\test_agentd.py
python mcp\test_mcp.py
python daemon\test_robustness.py .
python examples\build_game.py
```

## Security

Runs your game and writes your project - remote code execution by design for whoever holds the
token.

- binds `127.0.0.1` only, hard-coded
- per-session token on every request
- `edit` refuses paths outside the project

Read [`SECURITY.md`](SECURITY.md).

## Not implemented

No scene instancing (`instance_node`), no file writing, no editor UI automation, one project per
daemon, `run` and `check` block the session, no lock for concurrent editors, no `--read-only`.
See [`ROADMAP.md`](ROADMAP.md).

MIT.
