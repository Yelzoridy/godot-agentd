# Roadmap

Priority order. Each item is sized so it can land in one sitting.

## Shipped (v0.2)

- [x] MCP stdio bridge, stdlib only
- [x] `check` in one engine process - 1.1 s total instead of 1.4 s per file
- [x] `tx` covers `.gd` as well as `.tscn`
- [x] `describe` reports groups
- [x] `add_group` op
- [x] arity validation on `connect`
- [x] per-session token + loopback-only binding

- [x] `params` and `ops` type validation (bad types return an error, not silence)
- [x] robustness suite: garbage JSON, truncated frames, 2 MB lines, path escapes, 3 concurrent clients
- [x] `.gitattributes` for consistent line endings

- [x] `examples/build_game.py` - a whole game built through the daemon and asserted end to end

## Next

### Correctness / coverage
- [ ] `write_file` / `patch_file` ops, so an MCP-only agent needs no separate file tool
- [ ] `instance_node` - place a `.tscn` inside another scene (currently impossible; blocks prefabs)
- [ ] `duplicate_node` - clone a subtree, for kit-bashing
- [ ] `reparent` - move a node without losing its owner
- [ ] `disconnect` - remove a signal connection
- [ ] `save_as` - write a scene variant to a new path
- [ ] `set_resource` presets: `standard_material {albedo, roughness, metallic}`, `grid_map` cell
- [ ] Texture ops: `set_texture {node_or_material, slot, res_path}`
- [ ] Stable machine error codes per failure (`E_NO_NODE`, `E_ARITY`, `E_PATH_ESCAPE`) instead of prose
- [ ] Property getter: `query {where: {"health": ">0"}}`

### Performance
- [ ] `run` in-process: step frames without a second process (~1.1 s -> ~0)
- [ ] Worker thread so `run`/`check` don't block other verbs
- [ ] Paginate `describe` for scenes over N nodes (`offset`, `limit`)
- [ ] Cache parsed scenes keyed by mtime; invalidate on external write
- [ ] Measure p50/p99 per verb in CI, fail on regression

### Diagnostics
- [ ] `--check-only --json` patch - structured `ScriptError{line, column, message}`
- [ ] LSP client for diagnostics (no text parsing at all)
- [ ] Runtime assert capture: return the frame and stack of the first error
- [ ] `run` returns physics state summary (positions, velocities, contacts)

### Usability
- [ ] Token from a file (`agentd/token`) instead of scraping stdout
- [ ] `AGENTD_TOKEN` auto-load from `.env` next to the bridge
- [ ] One-line installer per client: Claude, Copilot, Cline, Cursor, Zed
- [ ] MCP resources: expose `scene://` and `file://` for read-only context
- [ ] MCP prompts: `build_player`, `fix_errors`, `add_collision`
- [ ] Progress notifications for long `run`/`check`
- [ ] `--watch` mode: re-run check on file change, push diagnostics

### Cross-platform
- [ ] Linux test (GDScript daemon should be portable free - prove it)
- [ ] macOS test
- [ ] GitHub Actions: matrix on 3 OSes, headless Godot
- [ ] Godot 4.2 through 4.7 compatibility matrix

### Engine-level (v0.3)
- [ ] `modules/agentd/` C++ module: same protocol, in-process validate, `--agentd` flag
- [ ] Patch: ungate LSP/DAP from `FEATURE_EDITOR`
- [ ] Patch: `--agent` preset (headless + no-header + dummy audio + fixed-fps)
- [ ] Deterministic mode: fixed step, no interpolation, physics-only tick
- [ ] Input-log replay for reproducible gameplay tests
- [ ] Stripped build profile: target < 40 MB, < 200 ms boot (current 65 MB / 356 ms)

### Safety
- [x] Deterministic malformed-input cases (garbage JSON, truncated frames, oversized lines)
- [ ] Rate limit per connection
- [ ] Audit log of every mutating call
- [ ] Opt-in `--read-only` that refuses all writes and runs

### Docs
- [ ] 30-second demo GIF: agent builds a scene, editor opens it
- [ ] `docs/architecture.md`: why pack/save instead of `.tscn` text
- [ ] `docs/cookbook.md`: player, pickup, HUD, enemy, save/load recipes
- [ ] Comparison table vs godot-mcp and godot-ai

### Distribution
- [ ] `pipx install godot-agentd` entry point wrapping the bridge
- [ ] Single-file Windows `.exe` for the bridge (no Python)
- [ ] Publish the 65 MB runtime as a GitHub release artifact
