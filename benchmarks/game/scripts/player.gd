extends CharacterBody3D

## Walks a fixed square route with no input, so a run is reproducible frame for frame.

const SPEED := 4.0
const GRAVITY := 12.0
const ROUTE := [Vector3(6, 0, 6), Vector3(6, 0, -6), Vector3(-6, 0, -6), Vector3(-6, 0, 6)]

var _leg := 0
var _target: Vector3 = ROUTE[0]


func _physics_process(delta: float) -> void:
	var to: Vector3 = _target - global_position
	to.y = 0.0
	if to.length() < 0.1:
		_leg = (_leg + 1) % ROUTE.size()
		_target = ROUTE[_leg]
		return
	var dir: Vector3 = to.normalized()
	velocity.x = dir.x * SPEED
	velocity.z = dir.z * SPEED
	velocity.y -= GRAVITY * delta
	move_and_slide()
	var frame: int = Engine.get_physics_frames()
	if frame > 0 and frame % 200 == 0:
		print("BENCH f=%d pos=%s" % [frame, str(global_position.round())])
