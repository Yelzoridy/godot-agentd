extends Node3D

## Prints one machine-readable line when the arena is cleared, so a headless run can be
## asserted instead of eyeballed.

var _coins := 0
var _crates := 0
var _cleared := false


func _ready() -> void:
	_coins = get_tree().get_nodes_in_group("pickups").size()
	_crates = get_tree().get_nodes_in_group("crates").size()
	print("ARENA coins=%d crates=%d" % [_coins, _crates])


func _process(_delta: float) -> void:
	if _cleared:
		return
	if get_tree().get_nodes_in_group("pickups").is_empty():
		_cleared = true
		print("ARENA cleared frame=%d" % Engine.get_physics_frames())
