# godot-agentd

**One long-lived Godot process your AI agent talks to.** JSON-RPC over a local socket, so a tool
call costs milliseconds instead of an engine boot.

Unofficial. Not affiliated with the Godot Foundation.

## Status

Prototype. Verified only on **Godot 4.7.2**, **Python 3.13**, **Windows 11**.

Not verified: other Godot versions, Linux, macOS, or any specific MCP client (only the reference
client in `mcp/test_mcp.py` is exercised). There is **no lock**, so a human editing the same scene
in the editor while the daemon writes is unsupported. `check` and `run` block the session while
they work.

## Benchmarks

Median of 3-5 repeats, Windows 11, Godot 4.7.2, headless. Method, caveats and reproduction:
[`docs/benchmarks.md`](docs/benchmarks.md).

### How efficient is it

One startup, then **6–100 ms per call**. The thing it replaces costs **165 ms on a toy project**,
**~1,150 ms on a real game**, and **~1,260 ms once 3D extensions are loaded** - because that cost is
mostly the project booting.

| | Toy project | Real demo | Heavy project* |
|---|---|---|---|
Cost per call, spawning a process | 165 ms | ~1,150 ms | ~1,260 ms |
Cost per call, warm agentd | 7 ms | 18–97 ms | 6–7 ms |
Pays for its startup after | ~3 calls | ~1 call | ~1 call |

\* 12 nodes with Terrain3D + Voxel Tools + Effekseer loaded (340 MB of GDExtensions).

It is *not* efficient everywhere:

- `run` is **1.0x** - it launches the game either way.
- `check` costs ~1.1–1.2 s in absolute terms (one process for the whole project). It beats per-file
  `--check-only` by 4x on a 4-script demo and ~10x on a 10-script one, but it is not instant.
- For one or two calls, the command line is faster than starting a daemon.

What it costs to be that fast: one Godot process stays open holding your project (~**133 MB**
resident, measured), **one project at a time**, and `run` freezes the session while the game plays -
a second client's `ping` waited **0.9 s** during a 300-frame run. Time is the only thing measured here;
memory and idle CPU are not.

### Per call, on a small synthetic project

19-node scene, 3 one-line scripts. Useful for isolating overhead, **not** representative of a real
game - see the demo table below for that.

| Operation | Process per call | Warm agentd | Speed-up |
|---|---|---|---|
`describe` a 19-node scene | 165 ms | 7 ms | **24x** |
`query` nodes by class prefix | 166 ms | 7 ms | **24x** |
`edit` 1 node + save | 168 ms | 7 ms | **25x** |
`edit` 19 nodes in one batch | 169 ms | 16 ms | **10x** |
`check` 3 scripts | 509 ms | 170 ms | **3x** |
`run` 240 frames | 168 ms | 170 ms | **1.0x** |
19 nodes, one process each | 3,190 ms | 21 ms | **155x** |
8-step mixed session | 1,655 ms | 415 ms | **4x** |

Warm engine boot here is 170 ms, so 165 ms per call is almost entirely startup - that is the cost
the daemon removes.

### Real projects: official Godot demos

MIT, pinned to tag `4.7-6ad6167`, downloaded at benchmark time. 300 frames each, after a one-time
import. Notice the boot cost: these projects take **~1,130 ms** just to start, which is why the
per-call process column is what it is.

| Demo | Nodes | Scripts | describe | check (all scripts) | run via agentd | one-shot process | edit + `save_as` |
|---|---|---|---|---|---|---|---|
`3d/squash_the_creeps` | 37 | 4 | 21 ms | 1,092 ms | 1,276 ms | 1,347 ms | 18 ms |
`3d/platformer` | 626 | 8 | 77 ms | 1,083 ms | 1,461 ms | 1,537 ms | 163 ms |
`3d/truck_town` | 25 | 5 | 97 ms | 1,189 ms | 1,197 ms | 1,268 ms | 25 ms |
`2d/platformer` | 489 | 10 | 59 ms | 1,091 ms | 1,385 ms | 1,369 ms | 119 ms |

Caveat on `check`: per-file `--check-only` on these demos costs **~1,134 ms each**, so checking one
file is the same price as checking all of them through the daemon. The daemon wins 4x on the 4-script
demo and ~10x on the 10-script one - not because it is fast in absolute terms, but because the
alternative pays the boot once per file.

Every demo opens, queries, parses and re-saves; `save_as` adds exactly one node each time.

### Adding a feature to a real project, three ways

Same feature added to `3d/squash_the_creeps`: a HUD label counting mobs, driven by a script on two
new nodes. Then the project is run headless and the feature's output is checked - a change nobody
verified is not a change that works.

| Way | Apply | Verify | Total | Feature seen |
|---|---|---|---|---|
untouched baseline | - | 1,349 ms | 1,349 ms | absent (as expected) |
**agentd** | **37 ms** | 1,313 ms | 1,350 ms | 20 `MOBCOUNT` lines |
engine process per operation | 3,354 ms | 1,306 ms | 4,660 ms | 20 `MOBCOUNT` lines |
scene edited as text | **1 ms** | 1,325 ms | 1,326 ms | 20 `MOBCOUNT` lines |
text edit missing `ext_resource` | 1 ms | 1,122 ms | 1,123 ms | **fails to load** |

Read it honestly:

- **Text editing is fastest** - 1 ms against agentd's 37 ms. If all you want is speed to apply the
  change, write the file.
- **Verification costs ~1.3 s either way**, so total time is a wash. That is the real floor.
- **The difference is what happens when the edit is wrong.** The last row is the same text edit with
  the `ext_resource` line omitted: it looks fine, and the project stops loading (`Parse error,
  Main.tscn:192`). agentd never produces that because the engine serialises the scene - and on that
  broken project it refuses the next edit in **23 ms with `E_LOAD`**, instead of letting you find
  out at runtime.
- A tool that spawns a process per operation costs **90x** more than agentd for the same change.

### Building a game through the ops pipeline

"Bench Arena" - floor, auto-walking player, 12 pickups wired to a HUD, 4 chasers, a crate pile -
built from ops alone, then played headless and asserted.

| Crates | Nodes | Ops | Build | Scene | run via agentd | Score |
|---|---|---|---|---|---|---|
27 | 141 | 108 | 107 ms | 24 KB | 256 ms | 12/12 |
125 | 435 | 206 | 204 ms | 68 KB | 449 ms | 12/12 |
343 | 1,089 | 424 | 350 ms | 165 KB | 1,558 ms | 12/12 |

**1,089 nodes from 424 ops in 350 ms**, and the game plays itself to a full score with the player on
the floor and every crate resting at a sane height.

### Your own project

Measured on a 12-node project with Terrain3D, Voxel Tools and Effekseer loaded (340 MB of
GDExtensions), Jolt and navmesh enabled:

| Measurement | Value |
|---|---|
Engine boot, this project | 1,260 ms |
Daemon start | 1,250 ms |
`describe` (12 nodes) | **6 ms** |
`query` | **7 ms** |
`check` all scripts | 1,188 ms |
`run` 120 frames + physics | 1,188 ms |

Per-call process costs ~1,260 ms; warm `describe` is 6 ms, so **210x**, and the startup is repaid
after **one call**. `check` and `run` stay at about one boot - that is the floor for anything that
has to start the engine.

```bat
set GODOT_EXE=C:\path\to\Godot_v4.7.2-stable_win64_console.exe
python benchmarks\compare.py --repeats 5              :: per-call table
python benchmarks\template\bench.py --frames 600      :: official demos
python benchmarks\template\feature.py                 :: feature, three ways
python benchmarks\template\task.py                    :: one task through the MCP bridge
python benchmarks\game\bench.py --tiers 27,125,343    :: arena, all tiers
python benchmarks\project.py --project A:\project     :: your own project
```

## Install

**One command, nothing else:**

```bat
try.cmd C:\path\to\Godot_v4.7.2-stable_win64_console.exe
```

Clones the official *Squash the Creeps* demo, installs the daemon, imports it once, starts it, checks
the wiring and prints your MCP entry. Then open that folder in your editor.

**Into your own project:**

```bat
install.cmd C:\path\to\YourGame
run.cmd C:\path\to\YourGame C:\path\to\Godot_v4.7.2-stable_win64.exe
```

```
AGENTD_READY port=9701 token=6f2a... read_only=false engine=4.7.2.stable project=C:/Games/Demo
```

## MCP client

`mcp/mcp_bridge.py` is stdlib only - nothing to install. Any client that speaks stdio MCP can use
it.

**No token to copy.** `install.cmd` writes a stable one to `<project>\agentd\token`; the bridge
finds it from `AGENTD_PROJECT`.

```bat
install.cmd C:\path\to\YourGame
run.cmd C:\path\to\YourGame C:\path\to\Godot_v4.7.2-stable_win64.exe

python mcp\mcp_bridge.py --check            :: is my setup working?
set AGENTD_PROJECT=C:\path\to\YourGame
python mcp\mcp_bridge.py --print-config     :: exact entry for this machine
```

Paste the printed block in. `mcpServers` is the key for Claude Desktop, Claude Code, Cline and
Cursor; VS Code uses `servers` with `"type": "stdio"`; Zed uses `context_servers`. The command and
args are identical in all of them.

```json
{
  "mcpServers": {
    "godot": {
      "command": "python",
      "args": ["C:/path/to/godot-agentd/mcp/mcp_bridge.py"],
      "env": { "AGENTD_PORT": "9701", "AGENTD_PROJECT": "C:/path/to/YourGame" }
    }
  }
}
```

Those shapes are the documented stdio format for each client. Only the reference client in
`mcp/test_mcp.py` is actually exercised here - there is no per-client test matrix yet.

Tools: `godot_ping` `godot_describe` `godot_query` `godot_edit` `godot_read` `godot_write`
`godot_check` `godot_run` `godot_tx` `godot_capture` `godot_project`.
Plus read-only `.tscn` scene resources (`godot://scene/<path>`) and three prompts: `build_player`,
`add_collision`, `fix_errors`. Set `AGENTD_AUTOSTART=1` and `AGENTD_GODOT_EXE` to lazily launch or
restart the daemon automatically.

## Verbs

| Verb | Does |
|---|---|
`ping` | liveness, engine version, project path, counts |
`describe` | scene tree with stable handles; `offset`/`limit` paging |
`query` | filter by type prefix, name substring, field presence, or `where: {"layers": ">=4"}` |
`edit` | batched ops, optional `dry_run`, `save_as`, returns a diff; nothing is saved if any op fails |
`read` | text file as paged lines |
`write` | `overwrite` / `append` / `patch`, where patch refuses unless the anchor matches `expect` times; a written `.gd` comes back with `compiles: false` if it will not parse |
`check` | parse/type errors with `file:line`; whole project in one process |
`run` | headless N frames, classified output; `physics: true` returns body positions and velocities; optional `inputs` injects scripted action/key events per frame |
`tx` | `checkpoint` / `rollback` / `list` over `.tscn` and `.gd` |
`capture` | render N frames in a real renderer process to a `res://` PNG with optional temporary `Camera3D` and `non_black_ratio` |
`project` | typed `project.godot` ops (`get_setting`, `set_setting`, `add_autoload`, `remove_autoload`, `add_input_action`, `remove_input_action`) via `ProjectSettings.save()` |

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

`benchmarks/` holds the three harnesses behind the tables above.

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

123 assertions, all passing on the configuration above:

| Suite | Checks |
|---|---|
`daemon/test_agentd.py` | 16 |
`daemon/test_ops.py` | 20 |
`daemon/test_features.py` | 27 |
`daemon/test_robustness.py` | 19 |
`mcp/test_mcp.py` | 16 |
`mcp/test_cli.py` | 7 |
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
