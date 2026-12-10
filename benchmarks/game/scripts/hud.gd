extends CanvasLayer

var score := 0

@onready var label: Label = $Score


func add_point() -> void:
	score += 1
	label.text = "SCORE %d" % score
	print("SCORE %d" % score)
