# Roadmap

Everything below is marked with what actually happened, not what was planned. Blocked items say
what they need.

## Shipped

### Core
- [x] one long-lived process, JSON-RPC over loopback TCP
- [x] per-session token + hard-coded `127.0.0.1` bind
- [x] 12 verbs: `ping` `describe` `query` `edit` `read` `write` `check` `run` `tx` `capture` `project` `shutdown`
- [x] `AGENTD_PORT` honored by both daemon and bridge for multi-project setups
- [x] scenes written with `PackedScene.pack()` + `ResourceSaver.save()`, never hand-built `.tscn`
- [x] recursive `owner` assignment so added subtrees survive the save
- [x] verified the saved scene loads in the editor binary (invariant, in `test_agentd.py`)

### Ops
- [x] `instance_node` and `duplicate_node` accept `props`, so a prefab can be positioned as it is
      placed. Without it every instance landed at the origin - the arena benchmark caught it.
- [x] `add_node` `set_prop` `remove_node` `rename` `set_script` `add_group`
- [x] `set_resource` - instantiate any `Resource` and assign it; plain JSON cannot carry one
- [x] `set_resource` presets: `standard_material` `unshaded_material` `box_shape` `sphere_shape`
      `capsule_shape` `cylinder_shape` `box_mesh` `sphere_mesh`
- [x] `connect` with signal/method/arity validation, `CONNECT_PERSIST`
- [x] `disconnect`
- [x] `reparent`, refuses the root and refuses a move into a descendant
- [x] `duplicate_node`
- [x] `instance_node`, `link: true` to keep the reference
- [x] `set_texture`, with a one-shot `--import` retry for a freshly dropped asset
- [x] `set_cell` for `GridMap`, validated against the mesh library
- [x] `save_as` writes a variant without touching the original

### Files
- [x] `read` with paged lines
- [x] `write` with `overwrite` / `append` / `patch`; patch refuses unless the anchor matched
      exactly `expect` times

### Diagnostics
- [x] `check` in one engine process - 1.1 s for a whole project instead of 1.4 s per file
- [x] `check` `mode: exact` for per-file exit codes
- [x] `run` classifies console output (errors, warnings, prints)
- [x] `run` `physics: true` returns body positions, velocities, contacts and `is_on_floor`
- [x] `run` `inputs` injects scripted action/key events on specific physics frames
- [x] `capture` renders a real-renderer PNG screenshot with optional `Camera3D` and `non_black_ratio`
- [x] `project` typed `project.godot` ops (settings, autoloads, input actions) via `ProjectSettings.save()`
- [x] shutdown leaks (`ObjectDB instances were leaked`, `resources still in use at exit`) are
      reported as `teardown`, not as gameplay errors - real demos leak on exit
- [x] unattributed parse errors are reported, not silently dropped

### Query
- [x] `type` prefix, `name` substring, `has` field
- [x] `where` comparisons: `>0`, `>=4`, `<1.5`, `==true`, `!=idle`, bare literal
- [x] `props` pulls extra node properties in so `where` can compare them
- [x] `describe` pagination via `offset` / `limit`

### Performance
- [x] parsed-scene cache, invalidated by **content hash** (mtime has 1 s resolution and served a
      stale scene after `tx rollback` - caught by `test_ops.py`)
- [x] MCP bridge collapses multi-call loops into single tool calls

### Safety
- [x] `AGENTD_READ_ONLY=1` refuses `edit`, `write`, `run`
- [x] JSONL audit log of every mutating call, `AGENTD_AUDIT` to relocate
- [x] rate limit, `-32002` instead of dropping, `AGENTD_RL_MAX` to tune
- [x] token from `AGENTD_TOKEN`, `AGENTD_TOKEN_FILE` or `agentd/token` instead of scraping stdout
- [x] malformed-input suite: garbage JSON, truncated frames, 2 MB lines, path escapes, 3 concurrent
      clients

### MCP
- [x] stdlib-only stdio bridge, 11 tools
- [x] `AGENTD_AUTOSTART=1` lazy daemon start & crash recovery in `mcp_bridge.py`
- [x] read-only `.tscn` scene resources: `godot://scene/<path>`, escape-checked (skips `agentd/`)
- [x] prompts: `build_player`, `add_collision`, `fix_errors`

### Benchmarks
- [x] `benchmarks/compare.py` - same work per-call vs warm, with daemon start and break-even
- [x] `benchmarks/template/bench.py` - runs the **official Godot demos** (MIT, pinned to
      `4.7-6ad6167`, downloaded not vendored): 37 / 626 / 25 / 489 node projects open, query,
      parse and re-save through the daemon
- [x] `benchmarks/game/bench.py` - "Bench Arena", built entirely from ops, 3 tiers up to
      1,089 nodes / 424 ops in 350 ms, played headless and asserted to 12/12
- [x] `benchmarks/template/feature.py` - **adds a feature to a real demo three ways** (warm daemon,
      engine process per op, direct text edit) and verifies each by running it. Includes the negative
      control: a text edit that looks fine and breaks the scene, which agentd refuses at edit time
      with `E_LOAD` in 23 ms
- [x] `docs/benchmarks.md` - the tables, the method, and where there is no win

### Docs and proof
- [x] `docs/protocol.md`, `docs/architecture.md`, `docs/cookbook.md`
- [x] `examples/build_game.py` - a whole game in one call, 7 assertions
- [x] `examples/verify_cookbook.py` - the recipes actually execute, 11 assertions
- [x] 123 assertions across 8 suites

### Distribution
- [x] zero-friction wiring: `install.cmd` writes `<project>/agentd/token`, the bridge finds it from
      `AGENTD_PROJECT`, and `--check` / `--print-config` answer "does my setup work" without opening a
      client. Covered by `mcp/test_cli.py`
- [x] `pyproject.toml` + console entry point, so `pip install .` / `pipx install .` gives a
      `godot-agentd` command. Verified in a clean venv: the installed script completes an MCP
      handshake.

### CI
- [x] `.github/workflows/test.yml` - ubuntu / windows / macos matrix
- [x] `.github/get_godot.py` downloads the real engine build from `godotengine/godot-builds`
      (verified: fetched 4.7.2 on Windows and ran all 8 suites against it)
- [x] `.github/run_suites.py` runs every suite and reports all results

## Blocked

Each of these needs something this machine cannot provide. They are listed so the reason is on
record, not because they are forgotten.

| Item | Why it is blocked |
|---|---|
Linux and macOS runners | no such host here. The workflow exists and is unverified until it runs on GitHub. |
`--check-only --json` patch | requires patching the engine's `main.cpp` and rebuilding, i.e. maintaining a fork. |
LSP client for diagnostics | the protocol ships (`--lsp-port`), but a real client is a project of its own; text parsing gets the same answers today. |
`modules/agentd/` C++ module | needs a full engine source build and a per-version module ABI. A `template_release` build was already measured (65.09 MB, 356 ms boot vs 172.5 MB, 1,010 ms) as the size/depth datapoint. |
Godot 4.2-4.6 compatibility matrix | only 4.7.2 is installed; claiming the rest would be a guess. |
30-second demo GIF | needs a screen recording of the editor, not a headless run. |
Stripped build under 40 MB | untried. 65.09 MB is the current measured figure. |
Worker thread so `run`/`check` do not block | GDScript has no preemptive threading for this; the workaround is a second process, which reintroduces boot cost. |
Deterministic mode / input-log replay | depends on `run` stepping physics in-process, which is the same blocker. |
Single-file `.exe` for the bridge | needs PyInstaller in the build; the bridge is already stdlib-only, so this is packaging only. |
Named MCP applications | not tested against Claude, Copilot, Cline, Cursor or Zed. The reference client in `mcp/test_mcp.py` is the only client exercised. |

## Corrected claims

- The old README compared 1.09 s of `agentd` work against 1,418-3,562 ms per-call figures. Those
  per-call numbers were **cold first-run** measurements. Warm engine boot is 170 ms, so the honest
  per-call speed-up is ~24x, not 200x, and `run` is 1.0x because it spawns a process either way.
- `--quit-after 0` does not mean "exit immediately"; it never exits. Boot is measured with
  `--quit-after 2`.
- A second correction: per-call cost is mostly **project boot time**, so the 165 ms baseline only
  held for the tiny synthetic project. On the official demos boot is ~1,130 ms and per-file
  `--check-only` is ~1,134 ms, which makes the daemon's advantage *larger*, not smaller - but the
  absolute `check` figure is ~1.09 s, not the 164 ms previously recorded.

## The one that matters most

Nothing here has been measured with a small local model driving the verbs. The premise - that 6.9 ms
round-trips and structured replies beat 1.4 s boots and log scraping *for a small model* - is
untested. That experiment is the highest-value next step, and it needs a model, not more code.
