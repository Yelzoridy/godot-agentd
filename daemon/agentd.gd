extends SceneTree
## agentd - a persistent, agent-addressable Godot session.
##
## Run inside a project:
##   godot --headless --path <project> --script res://.agentd/agentd.gd
##
## Speaks newline-delimited JSON-RPC 2.0 over TCP. Six verbs:
##   ping  describe  query  edit  check  run  tx
##
## Design notes:
## - Scenes are mutated by instantiating, editing and re-packing. Never by writing .tscn text,
##   which is what makes hand-editing brittle (parent="." on roots, uid churn, resource ids).
## - Every edit can be dry-run and returns a diff.
## - `tx checkpoint/rollback` snapshots .tscn bytes in memory; no engine support needed.

const PORT := 9701
const BIND := "127.0.0.1"
const MAX_LINE := 1 << 20

var _server := TCPServer.new()
var _conns: Array = []
var _handles: Dictionary = {}
var _handle_seq: int = 0
var _tx: Array = []
var _godot: String = ""
var _project: String = ""
var _token: String = ""


func _initialize() -> void:
	_project = ProjectSettings.globalize_path("res://").trim_suffix("/")
	_godot = OS.get_executable_path()
	_token = _make_token()
	# A previous run may have died before deleting its scan probe.
	if FileAccess.file_exists("res://agentd/_scan.gd"):
		DirAccess.remove_absolute(ProjectSettings.globalize_path("res://agentd/_scan.gd"))
	var err: int = _server.listen(PORT, BIND)
	if err != OK:
		print("AGENTD_FAIL listen=%d" % err)
		quit(1)
		return
	print("AGENTD_READY port=%d token=%s engine=%s project=%s" % [
		PORT, _token, Engine.get_version_info().string, _project])


func _make_token() -> String:
	var env: String = OS.get_environment("AGENTD_TOKEN")
	if env != "":
		return env
	if OS.get_environment("AGENTD_NO_TOKEN") == "1":
		return ""
	var rng := RandomNumberGenerator.new()
	rng.randomize()
	var raw: String = ""
	for i in 24:
		raw += "0123456789abcdef"[rng.randi_range(0, 15)]
	return raw


## Loopback-only by construction. A request must carry the session token.
func _authorized(req: Dictionary) -> bool:
	if _token == "":
		return true
	return str(req.get("token", "")) == _token


func _process(_delta: float) -> bool:
	while _server.is_connection_available():
		var peer: StreamPeerTCP = _server.take_connection()
		_conns.append({"peer": peer, "buf": ""})
		print("AGENTD_CONNECT connections=%d" % _conns.size())

	var keep: Array = []
	for c in _conns:
		var peer: StreamPeerTCP = c["peer"]
		peer.poll()
		if peer.get_status() != StreamPeerTCP.STATUS_CONNECTED:
			continue
		var avail: int = peer.get_available_bytes()
		if avail > 0:
			var res: Array = peer.get_partial_data(avail)
			if res[0] == OK:
				c["buf"] = String(c["buf"]) + (res[1] as PackedByteArray).get_string_from_utf8()
		var buf: String = c["buf"]
		while true:
			var idx: int = buf.find("\n")
			if idx < 0:
				break
			var line: String = buf.substr(0, idx)
			buf = buf.substr(idx + 1)
			if line.strip_edges() == "":
				continue
			if line.length() > MAX_LINE:
				peer.put_data(("{\"jsonrpc\":\"2.0\",\"id\":null,\"error\":{\"code\":-32600,\"message\":\"line too long\"}}\n").to_utf8_buffer())
				continue
			var reply: String = _handle_line(line)
			if reply != "":
				peer.put_data((reply + "\n").to_utf8_buffer())
		c["buf"] = buf
		keep.append(c)
	_conns = keep
	return false


# ------------------------------------------------------------------ dispatch
func _handle_line(line: String) -> String:
	var parsed: Variant = JSON.parse_string(line)
	if typeof(parsed) != TYPE_DICTIONARY:
		return _err(null, -32700, "parse error")
	var req: Dictionary = parsed
	var id: Variant = req.get("id", null)
	if not _authorized(req):
		return _err(id, -32001, "unauthorized: missing or wrong token")
	var method: String = str(req.get("method", ""))
	var params_v: Variant = req.get("params", {})
	if typeof(params_v) != TYPE_DICTIONARY:
		return _err(id, -32602, "params must be an object")
	var params: Dictionary = params_v
	var result: Dictionary
	match method:
		"ping":
			result = _ping()
		"describe":
			result = _describe(params)
		"query":
			result = _query(params)
		"edit":
			result = _edit(params)
		"check":
			result = _check(params)
		"run":
			result = _run(params)
		"tx":
			result = _tx_cmd(params)
		"shutdown":
			var r := {"ok": true}
			_server.stop()
			print("AGENTD_SHUTDOWN")
			quit(0)
			return JSON.stringify({"jsonrpc": "2.0", "id": id, "result": r})
		_:
			return _err(id, -32601, "unknown method '%s'" % method)
	return JSON.stringify({"jsonrpc": "2.0", "id": id, "result": result})


func _err(id: Variant, code: int, msg: String) -> String:
	return JSON.stringify({"jsonrpc": "2.0", "id": id,
		"error": {"code": code, "message": msg}})


# --------------------------------------------------------------------- verbs
func _ping() -> Dictionary:
	return {"ok": true, "engine": Engine.get_version_info().string,
		"project": _project, "scenes": _files("tscn").size(),
		"scripts": _files("gd").size(), "checkpoints": _tx.size(),
		"clients": _conns.size()}


func _describe(params: Dictionary) -> Dictionary:
	var scene: String = str(params.get("scene", ""))
	if scene == "":
		scene = str(ProjectSettings.get_setting("application/run/main_scene", ""))
	if scene == "":
		return {"ok": false, "error": "no scene given and run/main_scene is unset"}
	var ps: PackedScene = ResourceLoader.load(scene, "", ResourceLoader.CACHE_MODE_REPLACE) as PackedScene
	if ps == null:
		return {"ok": false, "error": "cannot load '%s'" % scene}
	var root: Node = ps.instantiate()
	var nodes: Array = []
	_walk(root, root, scene, nodes)
	root.free()
	return {"ok": true, "scene": scene, "count": nodes.size(), "nodes": nodes}


func _walk(node: Node, root: Node, scene: String, out: Array) -> void:
	var path: String = "." if node == root else String(root.get_path_to(node))
	var entry: Dictionary = {"h": _handle_for(scene, path), "p": path,
		"t": node.get_class(), "n": String(node.name)}
	if node is Node3D:
		entry["pos"] = _vec((node as Node3D).position)
	elif node is Node2D:
		entry["pos"] = _vec2((node as Node2D).position)
	if node is CollisionObject3D:
		var co := node as CollisionObject3D
		entry["layers"] = co.collision_layer
		entry["mask"] = co.collision_mask
	if node.get_script() != null:
		entry["script"] = String((node.get_script() as Script).resource_path)
	var groups: Array = node.get_groups()
	if not groups.is_empty():
		entry["groups"] = groups
	out.append(entry)
	for child in node.get_children():
		_walk(child, root, scene, out)


func _query(params: Dictionary) -> Dictionary:
	var base := _describe(params)
	if not base.get("ok", false):
		return base
	var type_filter: String = str(params.get("type", ""))
	var name_filter: String = str(params.get("name", "")).to_lower()
	var has_prop: String = str(params.get("has", ""))
	var hits: Array = []
	for e in base["nodes"]:
		if type_filter != "" and not String(e["t"]).begins_with(type_filter):
			continue
		if name_filter != "" and String(e["n"]).to_lower().find(name_filter) < 0:
			continue
		if has_prop != "" and not e.has(has_prop):
			continue
		hits.append(e)
	return {"ok": true, "scene": base["scene"], "matched": hits.size(), "nodes": hits}


func _edit(params: Dictionary) -> Dictionary:
	var scene: String = str(params.get("scene", ""))
	var ops_v: Variant = params.get("ops", [])
	if typeof(ops_v) != TYPE_ARRAY:
		return {"ok": false, "error": "ops must be an array"}
	var ops: Array = ops_v
	var dry: bool = bool(params.get("dry_run", false))
	if scene == "":
		return {"ok": false, "error": "scene required"}
	if ops.is_empty():
		return {"ok": false, "error": "ops required"}
	var ps: PackedScene = ResourceLoader.load(scene, "", ResourceLoader.CACHE_MODE_REPLACE) as PackedScene
	if ps == null:
		return {"ok": false, "error": "cannot load '%s'" % scene}

	var root: Node = ps.instantiate()
	var before: Dictionary = _fingerprint(root)
	var applied: Array = []
	for op in ops:
		var r: Dictionary = _apply_op(root, op)
		applied.append(r)
		if not bool(r.get("ok", false)):
			root.free()
			return {"ok": false, "failed_at": r, "applied": applied}
	var after: Dictionary = _fingerprint(root)
	var diff: Array = _diff(before, after)

	if not dry:
		var packed := PackedScene.new()
		var perr: int = packed.pack(root)
		if perr != OK:
			root.free()
			return {"ok": false, "error": "pack failed (%d)" % perr, "applied": applied}
		var serr: int = ResourceSaver.save(packed, scene)
		if serr != OK:
			root.free()
			return {"ok": false, "error": "save failed (%d): %s" % [serr, error_string(serr)],
				"applied": applied}
	root.free()
	return {"ok": true, "scene": scene, "dry_run": dry, "applied": applied,
		"diff": diff, "handles": _handles.size()}


func _apply_op(root: Node, op: Variant) -> Dictionary:
	if typeof(op) != TYPE_DICTIONARY:
		return {"ok": false, "error": "op must be an object"}
	var o: Dictionary = op
	var kind: String = str(o.get("op", ""))
	match kind:
		"add_node":
			var parent: String = str(o.get("parent", "."))
			var target: Node = root if parent == "." else root.get_node_or_null(NodePath(parent))
			if target == null:
				return {"ok": false, "error": "parent not found: %s" % parent}
			var ntype: String = str(o.get("type", ""))
			if not ClassDB.class_exists(ntype):
				return {"ok": false, "error": "unknown node type: %s" % ntype}
			var created: Object = ClassDB.instantiate(ntype)
			if created == null or not (created is Node):
				return {"ok": false, "error": "cannot instantiate %s" % ntype}
			var new_node: Node = created
			new_node.name = str(o.get("name", ntype))
			target.add_child(new_node)
			new_node.owner = root
			var setres: Dictionary = _set_props(new_node, o.get("props", {}))
			if not setres.get("ok", false):
				return setres
			return {"ok": true, "op": kind,
				"path": String(root.get_path_to(new_node)), "type": ntype}
		"set_prop":
			var node := _find(root, str(o.get("node", ".")))
			if node == null:
				return {"ok": false, "error": "node not found: %s" % o.get("node", "")}
			var r: Dictionary = _set_props(node, o.get("props", {}))
			if r.get("ok", false):
				r["op"] = kind
				r["path"] = String(root.get_path_to(node))
			return r
		"remove_node":
			var victim := _find(root, str(o.get("node", "")))
			if victim == null:
				return {"ok": false, "error": "node not found: %s" % o.get("node", "")}
			if victim == root:
				return {"ok": false, "error": "cannot remove the scene root"}
			var path := String(root.get_path_to(victim))
			victim.get_parent().remove_child(victim)
			victim.free()
			return {"ok": true, "op": kind, "removed": path}
		"rename":
			var ren := _find(root, str(o.get("node", ".")))
			if ren == null:
				return {"ok": false, "error": "node not found"}
			ren.name = str(o.get("name", ren.name))
			return {"ok": true, "op": kind, "name": String(ren.name)}
		"set_resource":
			# Create a Resource (Shape3D, Mesh, Material, Curve...) and assign it to a property.
			# This is what makes collision shapes and meshes possible at all - they are Resources,
			# so plain JSON props can never carry them.
			var host := _find(root, str(o.get("node", ".")))
			if host == null:
				return {"ok": false, "error": "node not found: %s" % o.get("node", "")}
			var prop: String = str(o.get("prop", ""))
			if prop == "" or not (prop in host):
				return {"ok": false, "error": "property '%s' not on %s" % [prop, host]}
			var rtype: String = str(o.get("type", ""))
			if not ClassDB.class_exists(rtype):
				return {"ok": false, "error": "unknown resource type: %s" % rtype}
			var made: Object = ClassDB.instantiate(rtype)
			if made == null or not (made is Resource):
				return {"ok": false, "error": "%s is not a Resource" % rtype}
			var res: Resource = made
			var rs: Dictionary = _set_props(res, o.get("props", {}))
			if not rs.get("ok", false):
				return rs
			host.set(prop, res)
			return {"ok": true, "op": kind, "path": String(root.get_path_to(host)),
				"prop": prop, "type": rtype, "set": rs.get("set", [])}
		"set_script":
			var snode := _find(root, str(o.get("node", ".")))
			if snode == null:
				return {"ok": false, "error": "node not found: %s" % o.get("node", "")}
			var spath: String = str(o.get("script", ""))
			var scr: Script = load(spath) as Script
			if scr == null:
				return {"ok": false, "error": "cannot load script '%s'" % spath}
			snode.set_script(scr)
			if snode.get_script() == null:
				return {"ok": false, "error": "set_script failed (type mismatch?)"}
			return {"ok": true, "op": kind, "path": String(root.get_path_to(snode)),
				"script": spath}
		"connect":
			var from := _find(root, str(o.get("from", "")))
			var to := _find(root, str(o.get("to", "")))
			if from == null or to == null:
				return {"ok": false, "error": "from/to node not found"}
			var sig: String = str(o.get("signal", ""))
			var meth: String = str(o.get("method", ""))
			if not from.has_signal(sig):
				return {"ok": false, "error": "%s has no signal '%s'" % [from, sig]}
			if not has_method_on(to, meth):
				return {"ok": false, "error": "%s has no method '%s'" % [to, meth]}
			# Arity check: catch at edit time what would otherwise fail at runtime.
			var sig_args: int = -1
			for s in from.get_signal_list():
				if String(s["name"]) == sig:
					sig_args = (s["args"] as Array).size()
					break
			var m_args: int = -1
			var m_defaults: int = 0
			for m in to.get_method_list():
				if String(m["name"]) == meth:
					m_args = (m["args"] as Array).size()
					m_defaults = int(m.get("default_args", []).size())
					break
			if sig_args >= 0 and m_args >= 0 and (m_args - m_defaults) > sig_args:
				return {"ok": false,
					"error": "arity mismatch: signal '%s' emits %d arg(s) but '%s' requires %d" % [
						sig, sig_args, meth, m_args - m_defaults],
					"fix": "declare '%s' with %d parameter(s) or fewer, or use binds" % [
						meth, sig_args]}
			var callable := Callable(to, meth)
			if from.is_connected(sig, callable):
				return {"ok": true, "op": kind, "already": true}
			# CONNECT_PERSIST is what makes the connection part of the saved scene.
			var cerr: int = from.connect(sig, callable, Object.CONNECT_PERSIST)
			if cerr != OK:
				return {"ok": false, "error": "connect failed (%d): %s" % [cerr, error_string(cerr)]}
			return {"ok": true, "op": kind, "from": String(root.get_path_to(from)),
				"signal": sig, "to": String(root.get_path_to(to)), "method": meth}
		"add_group":
			var gnode := _find(root, str(o.get("node", ".")))
			if gnode == null:
				return {"ok": false, "error": "node not found: %s" % o.get("node", "")}
			var grp: String = str(o.get("group", ""))
			if grp == "":
				return {"ok": false, "error": "group required"}
			gnode.add_to_group(grp, true)
			return {"ok": true, "op": kind,
				"path": String(root.get_path_to(gnode)), "group": grp}
		_:
			return {"ok": false, "error": "unknown op '%s'" % kind}


func _find(root: Node, path: String) -> Node:
	if path == "." or path == "":
		return root
	return root.get_node_or_null(NodePath(path))


func has_method_on(obj: Object, method_name: String) -> bool:
	for m in obj.get_method_list():
		if String(m["name"]) == method_name:
			return true
	return false


func _set_props(node: Object, props: Variant) -> Dictionary:
	if typeof(props) != TYPE_DICTIONARY:
		return {"ok": true, "set": []}
	var set_keys: Array = []
	for key in (props as Dictionary).keys():
		var k := String(key)
		if not (k in node):
			return {"ok": false, "error": "%s has no property '%s'" % [node, k]}
		var current: Variant = node.get(k)
		node.set(k, _coerce(current, (props as Dictionary)[key]))
		set_keys.append(k)
	return {"ok": true, "set": set_keys}


func _coerce(current: Variant, value: Variant) -> Variant:
	if current is Vector3 and typeof(value) == TYPE_ARRAY:
		var a: Array = value
		return Vector3(float(a[0]), float(a[1]), float(a[2])) if a.size() >= 3 else current
	if current is Vector2 and typeof(value) == TYPE_ARRAY:
		var a2: Array = value
		return Vector2(float(a2[0]), float(a2[1])) if a2.size() >= 2 else current
	if current is Color and typeof(value) == TYPE_ARRAY:
		var c: Array = value
		if c.size() >= 3:
			return Color(float(c[0]), float(c[1]), float(c[2]),
				float(c[3]) if c.size() > 3 else 1.0)
		return current
	if typeof(current) == TYPE_BOOL:
		return bool(value)
	if typeof(current) == TYPE_INT:
		return int(value)
	if typeof(current) == TYPE_FLOAT:
		return float(value)
	if typeof(current) == TYPE_STRING or typeof(current) == TYPE_STRING_NAME:
		return str(value)
	return value


func _fingerprint(root: Node) -> Dictionary:
	var out: Dictionary = {}
	_fp_walk(root, root, out)
	return out


func _fp_walk(node: Node, root: Node, out: Dictionary) -> void:
	var path: String = "." if node == root else String(root.get_path_to(node))
	var props: Dictionary = {}
	for p in node.get_property_list():
		var usage: int = int(p["usage"])
		var name := String(p["name"])
		if usage & PROPERTY_USAGE_STORAGE == 0 or usage & PROPERTY_USAGE_EDITOR == 0:
			continue
		if name.begins_with("resource_") or name == "script" or name == "name":
			continue
		props[name] = str(node.get(name))
	out[path] = {"type": node.get_class(), "props": props}
	for child in node.get_children():
		_fp_walk(child, root, out)


func _diff(before: Dictionary, after: Dictionary) -> Array:
	var changes: Array = []
	for path in after.keys():
		if not before.has(path):
			changes.append({"change": "added", "path": path, "type": after[path]["type"]})
			continue
		var b: Dictionary = before[path]["props"]
		var a: Dictionary = after[path]["props"]
		for k in a.keys():
			if not b.has(k):
				changes.append({"change": "set", "path": path, "prop": k, "to": a[k]})
			elif str(b[k]) != str(a[k]):
				changes.append({"change": "changed", "path": path, "prop": k,
					"from": b[k], "to": a[k]})
	for path in before.keys():
		if not after.has(path):
			changes.append({"change": "removed", "path": path})
	return changes


func _check(params: Dictionary) -> Dictionary:
	var only: Array = params.get("files", [])
	var mode: String = str(params.get("mode", "scan"))
	var files: Array = []
	if only.is_empty():
		for p in _files("gd"):
			files.append("res://" + p)
	else:
		for f in only:
			files.append(str(f))
	if files.is_empty():
		return {"ok": true, "mode": mode, "checked": 0, "failed": 0, "failures": []}

	if mode == "scan":
		return _check_scan(files)

	var failures: Array = []
	for f in files:
		var out: Array = []
		var code: int = OS.execute(_godot,
			["--headless", "--path", _project, "--check-only", "--script", str(f)], out, true)
		if code != 0:
			var first: String = ""
			for ln in "\n".join(out).split("\n"):
				var s: String = str(ln).strip_edges()
				if s.find("SCRIPT ERROR") >= 0 or s.find("Parse Error") >= 0:
					first = s
					break
			failures.append({"file": str(f), "error": first})
	return {"ok": failures.is_empty(), "mode": "exact", "checked": files.size(),
		"failed": failures.size(), "failures": failures}


## One engine process for every file. ~1.1 s total instead of ~1.4 s per file.
func _check_scan(files: Array) -> Dictionary:
	var probe: String = "res://agentd/_scan.gd"
	var lines: PackedStringArray = PackedStringArray()
	lines.append("extends SceneTree")
	lines.append("")
	lines.append("const FILES := %s" % JSON.stringify(files))
	lines.append("")
	lines.append("func _initialize() -> void:")
	lines.append("\tfor f in FILES:")
	lines.append("\t\tResourceLoader.load(str(f), \"\", ResourceLoader.CACHE_MODE_REPLACE)")
	lines.append("\tquit(0)")
	var fa: FileAccess = FileAccess.open(probe, FileAccess.WRITE)
	if fa == null:
		return _err_dict("cannot write scan probe")
	fa.store_string("\n".join(lines) + "\n")
	fa.close()

	var out: Array = []
	var code: int = OS.execute(_godot,
		["--headless", "--path", _project, "--script", probe], out, true)
	DirAccess.remove_absolute(ProjectSettings.globalize_path(probe))

	var failures: Array = []
	var seen: Dictionary = {}
	var pending: String = ""
	for ln in "\n".join(out).split("\n"):
		var s: String = str(ln).replace("\r", "").strip_edges()
		if s == "":
			continue
		if s.find("SCRIPT ERROR") >= 0 or s.find("Parse Error") >= 0:
			# drop the executable-prefix duplication some shells add
			var cut: int = s.find("SCRIPT ERROR")
			pending = s.substr(cut) if cut > 0 else s
			continue
		var marker: String = "GDScript::reload ("
		var at: int = s.find(marker)
		if at >= 0:
			var rest: String = s.substr(at + marker.length())
			var close: int = rest.find(")")
			var ref: String = rest.substr(0, close) if close > 0 else rest
			var file: String = ref
			var colon: int = ref.rfind(":")
			if colon > 0:
				file = ref.substr(0, colon)
			var key: String = file + "|" + pending
			if not seen.has(key):
				seen[key] = true
				failures.append({"file": file, "error": pending, "at": ref})
			pending = ""
	# A message with no file attribution must never be silently dropped: dropping it would turn a
	# real error into a clean result. Report it as unattributed instead.
	if pending != "":
		failures.append({"file": "", "error": pending, "at": "",
				"note": "error without a file attribution"})
	return {"ok": failures.is_empty(), "mode": "scan", "checked": files.size(),
		"failed": failures.size(), "failures": failures.slice(0, 10)}


func _err_dict(msg: String) -> Dictionary:
	return {"ok": false, "error": msg}


func _run(params: Dictionary) -> Dictionary:
	var frames: int = int(params.get("frames", 300))
	var scene: String = str(params.get("scene", ""))
	var args: Array = ["--headless", "--path", _project,
		"--quit-after", str(frames), "--fixed-fps", "60"]
	if scene != "":
		args.append(scene)
	var out: Array = []
	var code: int = OS.execute(_godot, args, out, true)
	var errors: Array = []
	var warnings: Array = []
	var printed: Array = []
	for ln in "\n".join(out).split("\n"):
		var s: String = str(ln).replace("\r", "").strip_edges()
		if s == "" or s.begins_with("Godot Engine v") or s.begins_with("Vulkan ") \
				or s.begins_with("OpenGL API") or s.begins_with("Using Device"):
			continue
		if s.find("ERROR") >= 0:
			errors.append(s)
		elif s.begins_with("WARNING"):
			warnings.append(s)
		elif printed.size() < 20:
			printed.append(s)
	return {"ok": code == 0 and errors.is_empty(), "exit_code": code, "frames": frames,
		"errors": errors.slice(0, 6), "warnings": warnings.slice(0, 3), "output": printed}


func _tx_cmd(params: Dictionary) -> Dictionary:
	var action: String = str(params.get("action", ""))
	match action:
		"checkpoint":
			var tag: String = str(params.get("tag", "cp%d" % _tx.size()))
			var snap: Dictionary = {}
			# scripts and scenes: the two things an agent edits
			for ext in ["tscn", "gd"]:
				for f in _files(ext):
					snap["res://" + f] = FileAccess.get_file_as_bytes("res://" + f)
			_tx.append({"tag": tag, "files": snap})
			return {"ok": true, "tag": tag, "files": snap.size(), "checkpoints": _tx.size()}
		"rollback":
			if _tx.is_empty():
				return {"ok": false, "error": "no checkpoint to roll back to"}
			var cp: Dictionary = _tx.pop_back()
			var restored: int = 0
			for path in cp["files"].keys():
				var fa := FileAccess.open(str(path), FileAccess.WRITE)
				if fa != null:
					fa.store_buffer(cp["files"][path])
					fa.close()
					restored += 1
			return {"ok": true, "tag": cp["tag"], "restored": restored,
				"checkpoints": _tx.size()}
		"list":
			var tags: Array = []
			for c in _tx:
				tags.append(c["tag"])
			return {"ok": true, "checkpoints": tags}
		_:
			return {"ok": false, "error": "action must be checkpoint|rollback|list"}


# ------------------------------------------------------------------- helpers
func _handle_for(scene: String, path: String) -> int:
	var key: String = scene + "|" + path
	if _handles.has(key):
		return int(_handles[key])
	_handle_seq += 1
	_handles[key] = _handle_seq
	return _handle_seq


func _vec(v: Vector3) -> Array:
	return [snappedf(v.x, 0.001), snappedf(v.y, 0.001), snappedf(v.z, 0.001)]


func _vec2(v: Vector2) -> Array:
	return [snappedf(v.x, 0.001), snappedf(v.y, 0.001)]


func _files(ext: String) -> Array:
	var found: Array = []
	_scan("res://", ext, found, 0)
	found.sort()
	return found


func _scan(dir_path: String, ext: String, out: Array, depth: int) -> void:
	if depth > 8:
		return
	var d := DirAccess.open(dir_path)
	if d == null:
		return
	d.list_dir_begin()
	var name := d.get_next()
	while name != "":
		if name.begins_with("."):
			name = d.get_next()
			continue
		var full: String = dir_path.path_join(name)
		if d.current_is_dir():
			if name != "addons" and name != "agentd":
				_scan(full, ext, out, depth + 1)
		elif name.get_extension() == ext:
			out.append(full.trim_prefix("res://"))
		name = d.get_next()
	d.list_dir_end()
