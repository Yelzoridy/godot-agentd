# Benchmarks

Everything here was measured on one machine: **Windows 11, 16 logical cores, 31.5 GB RAM**,
**Godot 4.7.2** (`4.7.2.stable.official.ed1daf0bf`, console build, `--headless`), **Python 3.13**.
Median of 3-5 repeats. Reproduce with the commands at the bottom.

## Per call: spawning a process vs staying warm

Same work, same project, both sides doing the real thing. "Per-call process" starts Godot for every
action; "agentd" is one process that is already running.

| Operation | Per-call process | Warm agentd | Speed-up |
|---|---|---|---|
`describe` a 19-node scene | 165 ms | 7 ms | **24x** |
`query` nodes by class prefix | 166 ms | 7 ms | **24x** |
`edit` 1 node + save | 168 ms | 7 ms | **25x** |
`edit` 19 nodes in one batch | 169 ms | 16 ms | **10x** |
`check` 3 scripts | 509 ms | 170 ms | **3x** |
`run` 240 frames | 168 ms | 170 ms | **1.0x** |
19 nodes, one process per node | 3,190 ms | 21 ms | **155x** |
8-step mixed session (look, change, verify, run) | 1,655 ms | 415 ms | **4x** |

Costs that frame the table:

| | Measured |
|---|---|
Warm engine boot (`--quit-after 2`) | 170 ms |
Daemon start to first answer | 524 ms |
First agentd call | 6 ms |

So the daemon pays for itself after **~3 structural calls** (524 ms / 158 ms saved per call).

**Scale matters more than any single number here.** Per-call cost is mostly the project booting, so
the same comparison on a real project looks different: these demos take ~1,130 ms to boot, which
makes the per-call process ~1,150 ms against 18-97 ms warm. The table above uses a deliberately tiny
project; treat its ratios as a lower bound.

### Where there is no win

`run` is **1.0x**. `run` and `check` execute a child engine process, so they cost the same either
way - at 343 crates agentd is 5% *slower* (1,558 ms vs 1,483 ms). The daemon's advantage is in the
calls that touch the project's structure, not in launching the game. Any claim that `run` gets
faster through agentd is false.

`check` is 3x here only because the caller batches three files into three processes. On the demos
the honest number is different again: per-file `--check-only` costs ~1,134 ms each, so one file costs
the same as checking all of them through the daemon.

Earlier versions of this file reported 164-256 ms for `check` on the demos, measured at 600 frames.
Those numbers do not reproduce: re-running the same benchmark gives ~1,083-1,189 ms, and a direct
probe of `check` three times in a row gives 1,087 / 1,093 / 1,092 ms. The corrected figures are used
below.

## Real projects: official Godot demos

[godot-demo-projects](https://github.com/godotengine/godot-demo-projects) (MIT), pinned to tag
`4.7-6ad6167`, downloaded at run time, imported once, then driven through agentd. 300 frames each.

| Demo | Nodes | Scripts | describe | query | check (all scripts) | boot | run via agentd | one-shot process | edit + `save_as` |
|---|---|---|---|---|---|---|---|---|---|
`3d/squash_the_creeps` | 37 | 4 | 21 ms | 8 ms | 1,092 ms | ~1,130 ms | 1,276 ms | 1,347 ms | 18 ms |
`3d/platformer` | 626 | 8 | 77 ms | 13 ms | 1,083 ms | ~1,130 ms | 1,461 ms | 1,537 ms | 163 ms |
`3d/truck_town` | 25 | 5 | 97 ms | 8 ms | 1,189 ms | ~1,190 ms | 1,197 ms | 1,268 ms | 25 ms |
`2d/platformer` | 489 | 10 | 59 ms | 5 ms | 1,091 ms | ~1,100 ms | 1,385 ms | 1,369 ms | 119 ms |

Per-file `--check-only` on `3d/squash_the_creeps` measures 1,134 ms, so the daemon turns 4,536 ms of
checking into 1,092 ms - and turns 11,340 ms of checking on the 10-script 2D project into 1,091 ms.

What this proves beyond speed: the daemon opens, parses, queries and **re-saves** real scenes from
the official demos - including a 626-node 3D platformer and a 489-node 2D project - with
`save_as` reporting exactly one extra node each time, and every script parsing clean.

One-time import per project: 2.2-2.5 s. Both approaches pay it.

## Adding a feature to a real project, three ways

One feature on `3d/squash_the_creeps`: a HUD label that counts mobs, driven by a script attached to
two new nodes under a new `CanvasLayer`. It uses the demo's existing `mob` group, so the whole change
is one script file plus two scene nodes. Applied three ways, then verified the same way - run the
project headless and look for `MOBCOUNT`.

| Way | Apply | Verify | Total | Feature seen |
|---|---|---|---|---|
untouched baseline | - | 1,349 ms | 1,349 ms | absent (as expected) |
agentd: one `write` + one `edit` | 37 ms | 1,313 ms | 1,350 ms | 20 `MOBCOUNT` lines |
one engine process per operation | 3,354 ms | 1,306 ms | 4,660 ms | 20 `MOBCOUNT` lines |
scene file edited as text | 1 ms | 1,325 ms | 1,326 ms | 20 `MOBCOUNT` lines |
text edit with the `ext_resource` line omitted | 1 ms | 1,122 ms | 1,123 ms | **fails to load** |

Mob counts differ run to run - the demo spawns on a timer with `randf()` - so only the presence of
the feature is comparable.

What the numbers mean:

1. **Text editing wins on apply time** by 36 ms. Writing the file is the cheapest way to make the
   change.
2. **Verification costs the same either way** (~1.3 s), so end-to-end the two are level. Verification
   is the floor, not the edit.
3. **The failure mode is the actual difference.** The last row is the identical text edit minus one
   line: the project no longer loads (`Parse error, Main.tscn:192`). agentd cannot produce that class
   of file - it packs and saves through the engine - and on that broken project the next `edit` is
   refused in **23 ms with `E_LOAD`** rather than failing later at run time.
4. A per-operation tool costs **90x** more than agentd for the same change.

Per-call process: three separate engine launches, one per operation (add `CanvasLayer`, add `Label`,
attach script), which is how single-node MCP tools behave.

## Scale: building a game through the ops pipeline

`benchmarks/game/bench.py` builds "Bench Arena" - floor, auto-walking player, 12 pickups wired to a
HUD, 4 chasers and a pile of stacked crates - entirely through `edit` ops, then plays it headless
and asserts the outcome.

| Crates | Nodes | Scene | Ops | Build | check | run via agentd | one-shot | Score | Cleared |
|---|---|---|---|---|---|---|---|---|---|
27 | 141 | 24 KB | 108 | 107 ms | 159 ms | 256 ms | 265 ms | 12/12 | yes |
125 | 435 | 68 KB | 206 | 204 ms | 167 ms | 449 ms | 457 ms | 12/12 | yes |
343 | 1,089 | 165 KB | 424 | 350 ms | 166 ms | 1,558 ms | 1,483 ms | 12/12 | yes |

1,089 nodes from 424 ops in **350 ms**, and the game plays itself to a 12/12 score with the player
on the floor and every crate resting at a sane height.

## Your own project

`benchmarks/project.py --project <path>` measures whatever project you point it at, as long as
`install.cmd` has been run there. This run is a 12-node scene with **Terrain3D 1.1.0, Voxel Tools 1.7
and Effekseer 1.80.7** loaded (340 MB of GDExtensions), Jolt Physics and navmesh enabled:

| Measurement | Value |
|---|---|
Engine boot, this project | 1,260 ms |
Daemon start to first answer | 1,250 ms |
`describe` (12 nodes) | 6 ms |
`query` Node3D | 7 ms |
`check` all scripts | 1,188 ms |
`run` 120 frames + physics | 1,188 ms |

- Per-call process: ~1,260 ms. Warm `describe`: 6 ms. **210x.**
- Startup is repaid after **one call**, not three.
- `check` and `run` are 0.94x a boot - they start the engine, so they cannot be cheaper than one.

The extensions add roughly 120 ms to boot over a plain demo (~1,130 ms), which makes the per-call win
larger, not smaller.

## What these numbers do and do not say

- **Do:** structural reads and edits are ~24x cheaper per call against a warm daemon, and the
  advantage grows with the number of separate calls an agent makes.
- **Do:** overhead is small. 7 ms round-trip, and `edit` of 19 ops costs 16 ms.
- **Do not:** claim a win for `run` or `check`. They are process launches either way.
- **Do not:** compare agentd's warm numbers against a *cold* first run of a project. The first run
  pays import (2.2-2.5 s) and shader compilation; after that the engine boots in ~170 ms. Earlier
  versions of this README compared 1.1 s against 3.5 s, which were cold-start figures and
  over-stated the difference. The table above is the honest version.
- **Do not:** treat these as universal. This is one machine, one engine build, headless.

## Keeping these numbers honest

Every time, size and multiplier in these docs is registered in
[`benchmarks/results.json`](../benchmarks/results.json) - 117 figures, each marked `current` or
`retired` with the reason. `python tools/numbers.py --check` fails if a doc cites a figure that is
not registered, and `python tools/fact_check.py` fails if a count, error code, version or link
disagrees with the code. Both run in CI before the engine suites.

To change a number: re-measure with the command below, edit the doc, then run
`python tools/numbers.py --build` to re-register and `--check` to confirm.

Figures marked `retired` are quoted only where the docs explain that they were wrong. That is how
`164 ms` and `1,010 ms` survive in the text without being mistaken for current values.

## Reproduce

```bat
set GODOT_EXE=C:\path\to\Godot_v4.7.2-stable_win64_console.exe

python benchmarks\compare.py --repeats 5                    :: per-call table
python benchmarks\template\bench.py --frames 600            :: official demos
python benchmarks\template\feature.py --frames 300          :: feature, three ways
python benchmarks\game\bench.py --tiers 27,125,343          :: arena, all tiers
python benchmarks\project.py --project A:\project           :: your own project
```

`compare.py` writes `%TEMP%\agentd_bench\results.json`; the other two write their own `results.json`
next to their scratch projects.

## Credit

The demo projects are MIT licensed, (c) Godot Engine contributors, from
`github.com/godotengine/godot-demo-projects`. They are downloaded at benchmark time and are not
redistributed here.
