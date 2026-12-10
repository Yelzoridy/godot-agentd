# Architecture

## The problem

An agent that drives Godot the obvious way pays for engine start-up on every action. Measured on
this machine (Godot 4.7.2, Windows, 16 cores), on the official *Squash the Creeps* demo project:

| Path | Wall clock |
|---|---|
`godot --headless --check-only --script Main.gd` | 1,168 ms |
start the project and run 240 frames | 1,218 ms |
warm `agentd` round-trip | 6-7 ms |
`agentd` `check` of every script | 1,088-1,092 ms |
`agentd` `run` of 240 frames | 1,188-1,276 ms |

So one parse check through the CLI costs the same as one engine boot, while an `edit` through a
warm daemon costs 7-17 ms. The other cost is comprehension: console output is prose meant for a
human, and agents burn context scraping it.

So one parse check through the CLI costs as much as editing a 19-op scene through a warm daemon
(`edit` 12-14 ms). The other cost is comprehension: console output is prose meant for a human, and
agents burn context scraping it.

`agentd` is one long-lived Godot process that keeps the project loaded and answers questions about
it over a socket.

## Process model

```
MCP client  ──stdio──▶  mcp_bridge.py  ──TCP 127.0.0.1:9701──▶  Godot --script agentd.gd
(Claude, Copilot,       stdlib only,                            SceneTree + TCPServer
 Cline, Zed, ...)       9 tools, resources, prompts             JSON-RPC, 10 verbs
```

`agentd.gd` extends `SceneTree`, so it *is* the main loop: `_process` polls the `TCPServer`, buffers
per-connection bytes, splits complete lines and answers each one. Nothing runs concurrently. `run`
blocks the loop for as long as the child process takes; that is why every other call is cheap and
why a long `run` should be the last call in a batch.

Engines start fast when they do not have to build a scene tree or a rendering server. Measured on
the same machine and the same demo project, three runs each, with `--quit-after 2` (the smallest
number of frames that still exits - `--quit-after 0` never returns):

| Build | Size | Boot to idle | 240 frames |
|---|---|---|---|
editor binary | 172.48 MB | 1,123-1,189 ms | 1,218 ms |
`template_release` build | 65.09 MB | 319-321 ms | 320 ms |

The daemon ships as a GDScript add-on so it works with whatever Godot the project already uses. A
`modules/agentd/` C++ module would remove the `--script` start entirely; it is on the roadmap and
not built.

## Why pack/save instead of writing `.tscn` text

`.tscn` is a serialisation format with `SubResource` ids, `ExtResource` ids, `load_steps`,
`unique_id`, packed transforms and cross-references. Generating it as text means re-implementing the
serialiser and keeping it in step with the engine. It also fails in ways that *look* fine: the file
parses, the scene loads, but a node is orphaned or a resource is duplicated.

`agentd` instead does what the editor does:

1. `PackedScene.instantiate()` the scene from disk.
2. Mutate the real node tree.
3. `PackedScene.pack(root)` and `ResourceSaver.save()`.

The engine writes its own format, so anything that loads in Godot loads here too. The invariant is
checked in `test_agentd.py`: the saved scene is re-opened by the editor binary.

Two consequences had to be handled explicitly:

- **Ownership.** `pack()` only serialises nodes whose `owner` is the packed root. Every op that adds
  a node sets `owner` recursively, or the subtree silently vanishes on save.
- **Instances.** A node instantiated from another `.tscn` is serialised as a reference, and packing
  its children as well makes them appear twice on the next load. `_own()` therefore refuses to
  descend into a linked instance, and `instance_node` materialises the subtree by default
  (`_unlink`).

## Scene cache

`describe` and `query` parse the same scene constantly. The parsed `PackedScene` is cached per path
and invalidated when the file's **content hash** changes (not its mtime - filesystem timestamps
have one-second resolution, so a rollback or an external write inside the same second was served
stale, which the ops tests caught).

## Safety

- **Loopback only.** `_server.listen(PORT, "127.0.0.1")`. Nothing outside the machine can reach it.
- **Token.** Generated per run, printed once on the `AGENTD_READY` line, required on every request.
  `AGENTD_TOKEN`, `AGENTD_TOKEN_FILE` or `agentd/token` can supply it instead.
- **Path containment.** Every file verb requires a `res://` path, so it cannot address the rest of
  the disk.
- **Read-only mode.** `AGENTD_READ_ONLY=1` refuses `edit`, `write` and `run`.
- **Audit.** Every mutating call appends one JSONL line to `user://agentd_audit.jsonl` by default;
  `AGENTD_AUDIT` moves it.
- **Rate limit.** 500 requests per second per daemon, answered with `-32002` rather than dropped, so
  a runaway client is throttled instead of disconnected.

## Diagnostics

`check` in `scan` mode writes a temporary probe that `load()`s every script in one process and reads
Godot's `at: GDScript::reload (res://path:line)` attribution out of stderr. `--import` does **not**
report parse errors (tested), so `--check-only` or `load()` are the only reliable paths.

`run physics=true` uses the same probe trick: a generated script instances the scene, awaits N
`physics_frame` signals and prints one JSON line with body positions, velocities, contact counts and
`is_on_floor`. That is what turns "the game ran for 240 frames" into "the player fell 3.1 m and came
to rest on the floor".

## What is not here

- No LSP client: diagnostics are read from engine output, not from a protocol server.
- No C++ engine patch: an in-process validator would remove the 1.1 s `check`, but it needs a fork.
- No concurrency: one request at a time, by design, because the engine is single-threaded anyway.
