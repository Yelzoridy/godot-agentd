# Cookbook

Recipes as `agentd` calls. Each is a single `edit` unless noted, so it either fully applies or
changes nothing.

Paths assume a 3D project whose main scene is `res://scenes/main.tscn`.

---

## Player that moves and falls

```json
{"method": "edit", "params": {"scene": "res://scenes/main.tscn", "ops": [
  {"op": "add_node", "parent": ".", "type": "CharacterBody3D", "name": "Player",
   "props": {"position": [0, 3, 0]}},
  {"op": "add_node", "parent": "Player", "type": "CollisionShape3D", "name": "Shape"},
  {"op": "set_resource", "node": "Player/Shape", "prop": "shape",
   "preset": "capsule_shape", "radius": 0.4, "height": 1.8},
  {"op": "add_node", "parent": "Player", "type": "MeshInstance3D", "name": "Body"},
  {"op": "set_resource", "node": "Player/Body", "prop": "mesh",
   "preset": "box_mesh", "size": [0.8, 1.8, 0.8]},
  {"op": "set_script", "node": "Player", "script": "res://scripts/player.gd"}
]}}
```

`player.gd`:

```gdscript
extends CharacterBody3D

const SPEED := 6.0
const JUMP := 4.5
const GRAVITY := 12.0


func _physics_process(delta: float) -> void:
	velocity.y -= GRAVITY * delta
	var input := Vector3(
		Input.get_axis("ui_left", "ui_right"), 0.0,
		Input.get_axis("ui_up", "ui_down"))
	velocity.x = input.x * SPEED
	velocity.z = input.z * SPEED
	if is_on_floor() and Input.is_action_just_pressed("ui_accept"):
		velocity.y = JUMP
	move_and_slide()
```

Then prove it landed instead of falling through the world:

```json
{"method": "run", "params": {"scene": "res://scenes/main.tscn", "frames": 120, "physics": true}}
```

Read `bodies[].floor` for the player and `bodies[].pos[1]` against the floor height. A `y` far
below the floor means there is no collision shape, or it is on a layer the floor does not collide
with.

---

## Solid floor under the player

```json
{"method": "edit", "params": {"scene": "res://scenes/main.tscn", "ops": [
  {"op": "add_node", "parent": ".", "type": "StaticBody3D", "name": "Floor",
   "props": {"position": [0, -0.5, 0]}},
  {"op": "add_node", "parent": "Floor", "type": "CollisionShape3D", "name": "Shape"},
  {"op": "set_resource", "node": "Floor/Shape", "prop": "shape",
   "preset": "box_shape", "size": [40, 1, 40]},
  {"op": "add_node", "parent": "Floor", "type": "MeshInstance3D", "name": "Body"},
  {"op": "set_resource", "node": "Floor/Body", "prop": "mesh",
   "preset": "box_mesh", "size": [40, 1, 40]}
]}}
```

`position` on the `StaticBody3D` is the body's origin, so a box of height 1 centred at `y = -0.5`
has its top surface at `y = 0`.

---

## Pickup that disappears on touch

```json
{"method": "edit", "params": {"scene": "res://scenes/main.tscn", "ops": [
  {"op": "add_node", "parent": ".", "type": "Area3D", "name": "Coin",
   "props": {"position": [2, 1, 0]}},
  {"op": "add_node", "parent": "Coin", "type": "CollisionShape3D", "name": "Shape"},
  {"op": "set_resource", "node": "Coin/Shape", "prop": "shape",
   "preset": "sphere_shape", "radius": 0.4},
  {"op": "add_node", "parent": "Coin", "type": "MeshInstance3D", "name": "Body"},
  {"op": "set_resource", "node": "Coin/Body", "prop": "mesh",
   "preset": "sphere_mesh", "radius": 0.4, "height": 0.8},
  {"op": "set_resource", "node": "Coin/Body", "prop": "material_override",
   "preset": "standard_material", "albedo": [1, 0.85, 0.2],
   "emission": [1, 0.7, 0], "emission_energy": 1.5},
  {"op": "add_group", "node": "Coin", "group": "pickups"},
  {"op": "set_script", "node": "Coin", "script": "res://scripts/coin.gd"}
]}}
```

`coin.gd`:

```gdscript
extends Area3D

signal collected


func _ready() -> void:
	body_entered.connect(_on_body_entered)


func _on_body_entered(_body: Node3D) -> void:
	collected.emit()
	queue_free()
```

`Area3D` detects bodies only if its collision mask covers their layer, and the body needs a
`CollisionShape3D` of its own.

---

## HUD that reacts to a signal

```json
{"method": "edit", "params": {"scene": "res://scenes/main.tscn", "ops": [
  {"op": "add_node", "parent": ".", "type": "CanvasLayer", "name": "Hud"},
  {"op": "add_node", "parent": "Hud", "type": "Label", "name": "Score",
   "props": {"text": "0"}},
  {"op": "set_script", "node": "Hud", "script": "res://scripts/hud.gd"},
  {"op": "connect", "from": "Coin", "signal": "collected", "to": "Hud", "method": "add_point"}
]}}
```

`connect` checks the method exists and can accept the signal's arguments, so this call fails loudly
if `hud.gd` does not declare `add_point()` with no required parameters. That is the point: the
error arrives at edit time, not three seconds into a test run.

```gdscript
extends CanvasLayer

var score := 0

@onready var label: Label = $Score


func add_point() -> void:
	score += 1
	label.text = str(score)
	print("SCORE ", score)
```

---

## Character-style enemy

Reuse the player recipe with `type: "CharacterBody3D"`, a `capsule_shape` and an `enemy.gd` that
walks toward a target:

```gdscript
extends CharacterBody3D

const SPEED := 2.5
const GRAVITY := 12.0

@export var chase_group := "player"


func _physics_process(delta: float) -> void:
	velocity.y -= GRAVITY * delta
	var target: Node3D = get_tree().get_first_node_in_group(chase_group)
	if target != null:
		var to := target.global_position - global_position
		to.y = 0.0
		if to.length() > 0.01:
			velocity.x = to.normalized().x * SPEED
			velocity.z = to.normalized().z * SPEED
	move_and_slide()
```

Put the player in a group so the enemy can find it:

```json
{"method": "edit", "params": {"scene": "res://scenes/main.tscn", "ops": [
  {"op": "add_group", "node": "Player", "group": "player"}]}}
```

---

## Find things before you change them

```json
{"method": "query", "params": {"scene": "res://scenes/main.tscn",
  "type": "CollisionShape3D", "has": "p"}}
```

```json
{"method": "query", "params": {"scene": "res://scenes/main.tscn",
  "props": ["layers"], "where": {"layers": ">=4"}}}
```

Page through a big scene instead of pulling all of it:

```json
{"method": "describe", "params": {"scene": "res://scenes/main.tscn", "offset": 0, "limit": 40}}
```

---

## Change one line of a script safely

```json
{"method": "write", "params": {"path": "res://scripts/player.gd", "mode": "patch",
  "old": "const SPEED := 6.0", "text": "const SPEED := 9.0"}}
```

`patch` refuses unless `old` appears exactly `expect` times (default 1). Add `"expect": 3` when a
line legitimately appears more than once.

---

## Experiment, then undo

```json
{"method": "tx", "params": {"action": "checkpoint", "tag": "before-tuning"}}
```

```json
{"method": "edit", "params": {"scene": "res://scenes/main.tscn", "ops": [ ... ]}}
```

```json
{"method": "tx", "params": {"action": "rollback"}}
```

Snapshots cover `.tscn` and `.gd`, live in memory and die with the daemon - so checkpoint before a
batch of risky ops, not before lunch.

---

## Validate before writing

`dry_run` applies every op and returns the diff without saving, which is the cheapest way to check a
batch is well-formed:

```json
{"method": "edit", "params": {"scene": "res://scenes/main.tscn", "dry_run": true,
  "ops": [ {"op": "add_node", "parent": "Player", "type": "Camera3D", "name": "Cam"} ]}}
```

---

## Wire an asset in

Drop the file into the project, then reference it. Textures import themselves on first use:

```json
{"method": "edit", "params": {"scene": "res://scenes/main.tscn", "ops": [
  {"op": "set_texture", "node": "Floor/Body", "prop": "texture", "image": "res://art/grid.png"}]}}
```

A `Texture2D` is not a material property, so for meshes add a `standard_material` with the texture
wired into it in a script or the editor.

---

## Loop

The pattern that works for a small model:

1. `describe` or `query` - see what is there.
2. `edit` with one batch of ops.
3. `check` if scripts changed.
4. `run` with `physics: true` and read the numbers.
5. Fix what the numbers say, not what they seem to say.
