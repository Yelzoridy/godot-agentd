extends CharacterBody3D

const SPEED := 2.5
const GRAVITY := 12.0


func _physics_process(delta: float) -> void:
	velocity.y -= GRAVITY * delta
	var target: Node3D = get_tree().get_first_node_in_group("player")
	if target != null:
		var to: Vector3 = target.global_position - global_position
		to.y = 0.0
		if to.length() > 0.2:
			var dir: Vector3 = to.normalized()
			velocity.x = dir.x * SPEED
			velocity.z = dir.z * SPEED
	move_and_slide()
