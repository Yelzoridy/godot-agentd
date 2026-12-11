extends SceneTree
## agentd - a persistent, agent-addressable Godot session.
##
## Run inside a project:
##   godot --headless --path <project> --script res://.agentd/agentd.gd
##
## Speaks newline-delimited JSON-RPC 2.0 over TCP. Twelve verbs:
##   ping  describe  query  edit  check  run  read  write  tx  capture  project  shutdown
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
var _port: int = PORT
var _token: String = ""
var _read_only: bool = false
var _audit_path: String = "user://agentd_audit.jsonl"
var _scene_cache: Dictionary = {}
var _rl_count: int = 0
const RL_MAX := 500            # requests per second, per daemon (AGENTD_RL_MAX overrides)
var _rl_window: int = 0
var _rl_max: int = RL_MAX
const AUDIT_PATH := "user://agentd_audit.jsonl"


func _initialize() -> void:
	_project = ProjectSettings.globalize_path("res://").trim_suffix("/")
	_godot = OS.get_executable_path()
	_read_only = OS.get_environment("AGENTD_READ_ONLY") == "1"
	if OS.get_environment("AGENTD_AUDIT") != "":
		_audit_path = OS.get_environment("AGENTD_AUDIT")
	if OS.get_environment("AGENTD_RL_MAX") != "":
		_rl_max = maxi(int(OS.get_environment("AGENTD_RL_MAX")), 1)
	if OS.get_environment("AGENTD_PORT") != "":
		var env_port: int = int(OS.get_environment("AGENTD_PORT"))
		if env_port >= 1 and env_port <= 65535:
			_port = env_port
	_token = _make_token()
	# A previous run may have died before deleting its probe.
	for stale in ["res://agentd/_scan.gd", "res://agentd/_probe.gd", "res://agentd/_capture.gd"]:
		if FileAccess.file_exists(stale):
			DirAccess.remove_absolute(ProjectSettings.globalize_path(stale))
	var err: int = _server.listen(_port, BIND)
	if err != OK:
		print("AGENTD_FAIL listen=%d" % err)
		quit(1)
		return
	print("AGENTD_READY port=%d token=%s read_only=%s engine=%s project=%s" % [
		_port, _token, str(_read_only), Engine.get_version_info().string, _project])


func _make_token() -> String:
	var env: String = OS.get_environment("AGENTD_TOKEN")
	if env != "":
		return env
	var file: String = OS.get_environment("AGENTD_TOKEN_FILE")
	if file != "" and FileAccess.file_exists(file):
		return FileAccess.get_file_as_string(file).strip_edges()
	if FileAccess.file_exists("res://agentd/token"):
		return FileAccess.get_file_as_string("res://agentd/token").strip_edges()
	if OS.get_environment("AGENTD_NO_TOKEN") == "1":
		return ""
	var rng := RandomNumberGenerator.new()
	rng.randomize()
	var raw: String = ""
	for i in 24:
		raw += "0123456789abcdef"[rng.randi_range(0, 15)]
	return raw


## Fixed-window rate limit. A runaway client is throttled, not disconnected.
func _rate_ok() -> bool:
	var now: int = Time.get_ticks_msec()
	if now - _rl_window >= 1000:
		_rl_window = now
		_rl_count = 0
	_rl_count += 1
	return _rl_count <= _rl_max


## Append-only JSONL of every mutating call. Best effort: a failure to log never fails the call.
func _audit(verb: String, request: Dictionary, result: Dictionary) -> void:
	var fa: FileAccess = FileAccess.open(_audit_path, FileAccess.READ_WRITE)
	if fa == null:
		fa = FileAccess.open(_audit_path, FileAccess.WRITE)
	if fa == null:
		return
	fa.seek_end()
	fa.store_line(JSON.stringify({"t": Time.get_unix_time_from_system(), "verb": verb,
		"request": request, "result": result}))
	fa.close()


## Scenes are re-read only when their bytes change. A modification time alone is not enough:
## timestamps have one-second resolution, so a rollback or an external write inside the same
## second would silently serve a stale scene.
func _load_scene(path: String) -> PackedScene:
	var stamp: String = FileAccess.get_md5(path)
	if _scene_cache.has(path) and String(_scene_cache[path]["stamp"]) == stamp:
		return _scene_cache[path]["ps"]
	var ps: PackedScene = ResourceLoader.load(path, "", ResourceLoader.CACHE_MODE_REPLACE) as PackedScene
	if ps != null:
		_scene_cache[path] = {"stamp": stamp, "ps": ps}
	return ps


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
	if not _rate_ok():
		return _err(id, -32002, "rate limit exceeded (%d/s)" % _rl_max)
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
		"read":
			result = _read_file(params)
		"write":
			result = _write_file(params)
		"tx":
			result = _tx_cmd(params)
		"capture":
			result = _capture(params)
		"project":
			result = _project_cmd(params)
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
	var ps: PackedScene = _load_scene(scene)
	if ps == null:
		return {"ok": false, "error": "cannot load '%s'" % scene}
	var root: Node = ps.instantiate()
	var extra_v: Variant = params.get("props", [])
	var extra: Array = extra_v if typeof(extra_v) == TYPE_ARRAY else []
	var nodes: Array = []
	_walk(root, root, scene, nodes, extra)
	root.free()
	var total: int = nodes.size()
	var offset: int = maxi(int(params.get("offset", 0)), 0)
	var limit: int = maxi(int(params.get("limit", 0)), 0)
	var page: Array = nodes
	if offset > 0 or limit > 0:
		var end: int = total if limit == 0 else mini(offset + limit, total)
		page = nodes.slice(offset, end)
	return {"ok": true, "scene": scene, "count": total, "returned": page.size(),
		"offset": offset, "nodes": page}


func _walk(node: Node, root: Node, scene: String, out: Array, extra: Array = []) -> void:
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
	for k in extra:
		var key: String = String(k)
		if key in node:
			entry[key] = _jsonable(node.get(key))
	out.append(entry)
	for child in node.get_children():
		_walk(child, root, scene, out, extra)


## Anything a script variable can hold, reduced to something JSON can carry.
func _jsonable(v: Variant) -> Variant:
	match typeof(v):
		TYPE_INT, TYPE_FLOAT, TYPE_BOOL, TYPE_STRING:
			return v
		TYPE_STRING_NAME:
			return String(v)
		TYPE_VECTOR3:
			return _vec(v)
		TYPE_VECTOR2:
			return _vec2(v)
		TYPE_COLOR:
			var c: Color = v
			return [c.r, c.g, c.b, c.a]
	return str(v)


func _query(params: Dictionary) -> Dictionary:
	var base := _describe(params)
	if not base.get("ok", false):
		return base
	var type_filter: String = str(params.get("type", ""))
	var name_filter: String = str(params.get("name", "")).to_lower()
	var has_prop: String = str(params.get("has", ""))
	var where: Variant = params.get("where", {})
	if typeof(where) != TYPE_DICTIONARY:
		return _fail("E_ARG", "where must be an object")
	var wanted: Dictionary = where
	var hits: Array = []
	for e in base["nodes"]:
		if type_filter != "" and not String(e["t"]).begins_with(type_filter):
			continue
		if name_filter != "" and String(e["n"]).to_lower().find(name_filter) < 0:
			continue
		if has_prop != "" and not e.has(has_prop):
			continue
		var skip: bool = false
		for k in wanted.keys():
			if not e.has(k) or not _match(String(wanted[k]), e[k]):
				skip = true
				break
		if skip:
			continue
		hits.append(e)
	return {"ok": true, "scene": base["scene"], "matched": hits.size(), "nodes": hits}


## Compare a node property against an expected expression such as ">0", "<=1.5", "==true"
## or a bare literal for equality. Everything is compared as text so it works for any type.
func _match(expr: String, actual: Variant) -> bool:
	var ops := [">=", "<=", "!=", "==", ">", "<"]
	for i in ops.size():
		var op: String = ops[i]
		if not expr.begins_with(op):
			continue
		var rhs: String = expr.substr(op.length()).strip_edges()
		var lnum: Variant = _as_number(actual)
		var rnum: Variant = _as_number(rhs)
		if lnum == null or rnum == null:
			if op == "==":
				return _as_text(actual) == rhs
			if op == "!=":
				return _as_text(actual) != rhs
			return false
		match op:
			">": return float(lnum) > float(rnum)
			"<": return float(lnum) < float(rnum)
			">=": return float(lnum) >= float(rnum)
			"<=": return float(lnum) <= float(rnum)
			"==": return is_equal_approx(float(lnum), float(rnum))
			"!=": return not is_equal_approx(float(lnum), float(rnum))
		return false
	return _as_text(actual) == expr.strip_edges()


func _as_text(v: Variant) -> String:
	if typeof(v) == TYPE_BOOL:
		return "true" if bool(v) else "false"
	return str(v)


func _as_number(v: Variant) -> Variant:
	match typeof(v):
		TYPE_INT, TYPE_FLOAT:
			return float(v)
		TYPE_STRING:
			var s: String = String(v).strip_edges()
			return float(s) if s.is_valid_float() or s.is_valid_int() else null
	return null


func _edit(params: Dictionary) -> Dictionary:
	if _read_only:
		return _fail("E_READ_ONLY", "daemon started with AGENTD_READ_ONLY=1")
	var scene: String = str(params.get("scene", ""))
	var ops_v: Variant = params.get("ops", [])
	if typeof(ops_v) != TYPE_ARRAY:
		return _fail("E_ARG", "ops must be an array")
	var ops: Array = ops_v
	var dry: bool = bool(params.get("dry_run", false))
	var save_as: String = str(params.get("save_as", ""))
	if scene == "":
		return _fail("E_ARG", "scene required")
	if ops.is_empty():
		return _fail("E_ARG", "ops required")
	if save_as != "" and not save_as.begins_with("res://"):
		return _fail("E_PATH", "save_as must be inside the project")
	var ps: PackedScene = _load_scene(scene)
	if ps == null:
		return _fail("E_LOAD", "cannot load '%s'" % scene)

	var root: Node = ps.instantiate()
	var before: Dictionary = _fingerprint(root)
	var applied: Array = []
	for op in ops:
		var r: Dictionary = _apply_op(root, op)
		if not bool(r.get("ok", false)) and not r.has("code"):
			r["code"] = _code_for(str(r.get("error", "")))
		applied.append(r)
		if not bool(r.get("ok", false)):
			root.free()
			_audit("edit", {"scene": scene, "ops": ops.size()}, {"ok": false,
				"code": r.get("code"), "error": r.get("error")})
			# `error` is mirrored at the top level: every other verb reports one, and a client
			# reading result["error"] should not have to reach into failed_at to find the reason.
			return {"ok": false, "code": r.get("code", "E_UNKNOWN"),
				"error": r.get("error", ""), "failed_at": r, "applied": applied}
	var after: Dictionary = _fingerprint(root)
	var diff: Array = _diff(before, after)
	var target: String = save_as if save_as != "" else scene

	if not dry:
		var packed := PackedScene.new()
		var perr: int = packed.pack(root)
		if perr != OK:
			root.free()
			return _fail("E_SAVE", "pack failed (%d)" % perr)
		var serr: int = ResourceSaver.save(packed, target)
		if serr != OK:
			root.free()
			return _fail("E_SAVE", "save failed (%d): %s" % [serr, error_string(serr)])
		_scene_cache.erase(target)
		_scene_cache.erase(scene)
	root.free()
	_audit("edit", {"scene": scene, "target": target, "ops": ops.size(), "dry_run": dry},
		{"ok": true, "changes": diff.size()})
	return {"ok": true, "scene": scene, "saved_to": target, "dry_run": dry,
		"applied": applied, "diff": diff, "handles": _handles.size()}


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
			var rprops: Variant = o.get("props", {})
			var preset: String = str(o.get("preset", ""))
			if preset != "":
				var pr: Dictionary = _preset(preset, o)
				if pr.is_empty():
					return {"ok": false, "error": "unknown preset: %s" % preset}
				rtype = String(pr["type"])
				rprops = pr["props"]
			if not ClassDB.class_exists(rtype):
				return {"ok": false, "error": "unknown resource type: %s" % rtype}
			var made: Object = ClassDB.instantiate(rtype)
			if made == null or not (made is Resource):
				return {"ok": false, "error": "%s is not a Resource" % rtype}
			var res: Resource = made
			var rs: Dictionary = _set_props(res, rprops)
			if not rs.get("ok", false):
				return rs
			host.set(prop, res)
			return {"ok": true, "op": kind, "path": String(root.get_path_to(host)),
				"prop": prop, "type": rtype, "preset": preset, "set": rs.get("set", [])}
		"set_texture":
			var tnode := _find(root, str(o.get("node", ".")))
			if tnode == null:
				return {"ok": false, "error": "node not found: %s" % o.get("node", "")}
			var tprop: String = str(o.get("prop", "texture"))
			if not (tprop in tnode):
				return {"ok": false, "error": "property '%s' not on %s" % [tprop, tnode]}
			var img: String = str(o.get("image", ""))
			if not img.begins_with("res://"):
				return {"ok": false, "error": "image must be a res:// path"}
			var tex: Texture2D = load(img) as Texture2D
			var imported: bool = false
			if tex == null and FileAccess.file_exists(img):
				# A freshly dropped asset has no import step yet; one import pass fixes that.
				var iout: Array = []
				OS.execute(_godot, ["--headless", "--path", _project, "--import"], iout, true)
				tex = load(img) as Texture2D
				imported = true
			if tex == null:
				return {"ok": false, "code": "E_LOAD",
					"error": "cannot load image '%s' - is it a texture Godot can import?" % img}
			tnode.set(tprop, tex)
			return {"ok": true, "op": kind, "path": String(root.get_path_to(tnode)),
				"prop": tprop, "image": img, "imported": imported}
		"set_cell":
			# GridMap cells take an int index into a MeshLibrary, so this is the only way to
			# place tiles without shipping the library through JSON.
			var gnode := _find(root, str(o.get("node", "")))
			if gnode == null:
				return {"ok": false, "error": "node not found: %s" % o.get("node", "")}
			if not (gnode is GridMap):
				return {"ok": false, "error": "%s is not a GridMap" % gnode}
			var gm: GridMap = gnode
			var cell := Vector3i(int(o.get("x", 0)), int(o.get("y", 0)), int(o.get("z", 0)))
			var item: int = int(o.get("item", -1))
			var orient: int = int(o.get("orientation", 0))
			if item < 0:
				gm.set_cell_item(cell, GridMap.INVALID_CELL_ITEM)
			else:
				var lib: MeshLibrary = gm.mesh_library
				if lib == null:
					return {"ok": false, "error": "GridMap has no mesh_library"}
				if lib.get_item_list().find(item) < 0:
					return {"ok": false, "error": "item %d not in mesh_library" % item}
				gm.set_cell_item(cell, item, orient)
			return {"ok": true, "op": kind, "path": String(root.get_path_to(gnode)),
				"cell": [cell.x, cell.y, cell.z], "item": item}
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
				return _fail("E_NO_NODE", "node not found: %s" % o.get("node", ""))
			var grp: String = str(o.get("group", ""))
			if grp == "":
				return _fail("E_ARG", "group required")
			gnode.add_to_group(grp, true)
			return {"ok": true, "op": kind,
				"path": String(root.get_path_to(gnode)), "group": grp}
		"instance_node":
			# Place another .tscn inside this scene. Ownership must be fixed recursively or the
			# instanced subtree is dropped the moment the scene is packed.
			var iparent := _find(root, str(o.get("parent", ".")))
			if iparent == null:
				return _fail("E_NO_NODE", "parent not found: %s" % o.get("parent", ""))
			var iscene: String = str(o.get("scene", ""))
			var ips: PackedScene = load(iscene) as PackedScene
			if ips == null:
				return _fail("E_LOAD", "cannot load scene '%s'" % iscene)
			var inst: Node = ips.instantiate()
			if inst == null:
				return _fail("E_LOAD", "instantiate failed: %s" % iscene)
			if o.has("name"):
				inst.name = str(o.get("name", inst.name))
			var iprops: Dictionary = _set_props(inst, o.get("props", {}))
			if not iprops.get("ok", false):
				return iprops
			iparent.add_child(inst)
			# default: materialise the subtree so child edits survive a reload.
			# link=true keeps the reference and leaves the prefab's children alone.
			if not bool(o.get("link", false)):
				_unlink(inst)
			inst.owner = root
			_own(inst, root)
			return {"ok": true, "op": kind, "path": String(root.get_path_to(inst)),
				"scene": iscene, "linked": bool(o.get("link", false)),
				"nodes": _count_nodes(inst)}
		"duplicate_node":
			var src := _find(root, str(o.get("node", "")))
			if src == null:
				return _fail("E_NO_NODE", "node not found: %s" % o.get("node", ""))
			if src == root:
				return _fail("E_ARG", "cannot duplicate the scene root")
			var dup: Node = src.duplicate()
			if o.has("name"):
				dup.name = str(o.get("name", dup.name))
			var dprops: Dictionary = _set_props(dup, o.get("props", {}))
			if not dprops.get("ok", false):
				return dprops
			src.get_parent().add_child(dup)
			_unlink(dup)
			dup.owner = root
			_own(dup, root)
			return {"ok": true, "op": kind, "path": String(root.get_path_to(dup)),
				"from": String(root.get_path_to(src)), "nodes": _count_nodes(dup)}
		"reparent":
			var rn := _find(root, str(o.get("node", "")))
			var np := _find(root, str(o.get("parent", ".")))
			if rn == null or np == null:
				return _fail("E_NO_NODE", "node or parent not found")
			if rn == root:
				return _fail("E_ARG", "cannot reparent the scene root")
			if rn.is_ancestor_of(np):
				return _fail("E_ARG", "cannot reparent a node into its own descendant")
			rn.reparent(np, bool(o.get("keep_global", false)))
			_own(rn, root)
			return {"ok": true, "op": kind, "path": String(root.get_path_to(rn)),
				"parent": String(root.get_path_to(np))}
		"disconnect":
			var df := _find(root, str(o.get("from", "")))
			var dt := _find(root, str(o.get("to", "")))
			if df == null or dt == null:
				return _fail("E_NO_NODE", "from/to node not found")
			var dsig: String = str(o.get("signal", ""))
			var dmeth: String = str(o.get("method", ""))
			var dcall := Callable(dt, dmeth)
			if not df.is_connected(dsig, dcall):
				return _fail("E_NOT_CONNECTED", "%s is not connected to %s" % [dsig, dmeth])
			df.disconnect(dsig, dcall)
			return {"ok": true, "op": kind, "signal": dsig, "method": dmeth}
		_:
			return _fail("E_OP", "unknown op '%s'" % kind)


func _fail(code: String, message: String) -> Dictionary:
	return {"ok": false, "code": code, "error": message}


func _own(node: Node, root: Node) -> void:
	# Never descend into a linked instance: its children already live in the referenced
	# .tscn, and packing them here serialises them twice so they double on every load.
	if not node.scene_file_path.is_empty() and node != root:
		return
	for ch in node.get_children():
		ch.owner = root
		_own(ch, root)


## Recursively drop the link to a source .tscn so the subtree becomes plain local nodes.
## Packed scenes only support true overrides from the editor, so a headless duplicate of a
## linked instance would otherwise re-add the prefab's children on top of its own copy.
func _unlink(node: Node) -> void:
	node.scene_file_path = ""
	for ch in node.get_children():
		_unlink(ch)


func _count_nodes(node: Node) -> int:
	var n: int = 1
	for ch in node.get_children():
		n += _count_nodes(ch)
	return n


## Stable machine codes for op failures. Derived once here so every error reply carries one.
func _code_for(message: String) -> String:
	if message.contains("parent not found") or message.contains("node not found") \
			or message.contains("from/to node not found"):
		return "E_NO_NODE"
	if message.contains("unknown node type") or message.contains("unknown resource type") \
			or message.contains("is not a Resource"):
		return "E_TYPE"
	if message.contains("has no property") or message.contains("not on "):
		return "E_PROP"
	if message.contains("arity"):
		return "E_ARITY"
	if message.contains("has no signal"):
		return "E_NO_SIGNAL"
	if message.contains("has no method"):
		return "E_NO_METHOD"
	if message.contains("not connected"):
		return "E_NOT_CONNECTED"
	if message.contains("cannot load scene") or message.contains("instantiate failed") \
			or message.contains("cannot load script"):
		return "E_LOAD"
	if message.contains("pack failed") or message.contains("save failed"):
		return "E_SAVE"
	if message.contains("unknown op"):
		return "E_OP"
	if message.contains("must be") or message.contains("required") \
			or message.contains("cannot ") or message.contains("refusing"):
		return "E_ARG"
	return "E_UNKNOWN"


func _find(root: Node, path: String) -> Node:
	if path == "." or path == "":
		return root
	return root.get_node_or_null(NodePath(path))


func has_method_on(obj: Object, method_name: String) -> bool:
	for m in obj.get_method_list():
		if String(m["name"]) == method_name:
			return true
	return false


## Short, model-friendly names for the resources that come up constantly, so a caller never
## has to know Godot's exact class or property spelling.
func _preset(name: String, o: Dictionary) -> Dictionary:
	match name:
		"standard_material":
			var mat: Dictionary = {}
			if o.has("albedo"):
				mat["albedo_color"] = o["albedo"]
			for k in ["roughness", "metallic"]:
				if o.has(k):
					mat[k] = o[k]
			if o.has("emission"):
				mat["emission_enabled"] = true
				mat["emission"] = o["emission"]
			if o.has("emission_energy"):
				mat["emission_energy_multiplier"] = o["emission_energy"]
			return {"type": "StandardMaterial3D", "props": mat}
		"unshaded_material":
			var um: Dictionary = {"shading_mode": 0}
			if o.has("albedo"):
				um["albedo_color"] = o["albedo"]
			return {"type": "StandardMaterial3D", "props": um}
		"box_shape":
			return {"type": "BoxShape3D", "props": {"size": o.get("size", [1, 1, 1])}}
		"sphere_shape":
			return {"type": "SphereShape3D", "props": {"radius": o.get("radius", 0.5)}}
		"capsule_shape":
			return {"type": "CapsuleShape3D", "props": {
				"radius": o.get("radius", 0.5), "height": o.get("height", 2.0)}}
		"cylinder_shape":
			return {"type": "CylinderShape3D", "props": {
				"radius": o.get("radius", 0.5), "height": o.get("height", 2.0)}}
		"box_mesh":
			return {"type": "BoxMesh", "props": {"size": o.get("size", [1, 1, 1])}}
		"sphere_mesh":
			return {"type": "SphereMesh", "props": {
				"radius": o.get("radius", 0.5), "height": o.get("height", 1.0)}}
	return {}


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
	if _read_only:
		return _fail("E_READ_ONLY", "daemon started with AGENTD_READ_ONLY=1")
	var frames: int = int(params.get("frames", 300))
	var scene: String = str(params.get("scene", ""))
	var inputs_v: Variant = params.get("inputs", [])
	var inputs: Array = inputs_v if typeof(inputs_v) == TYPE_ARRAY else []
	var want_physics: bool = bool(params.get("physics", false))
	if want_physics or not inputs.is_empty():
		return _physics_run(scene, frames, inputs, want_physics)
	var args: Array = ["--headless", "--path", _project,
		"--quit-after", str(frames), "--fixed-fps", "60"]
	if scene != "":
		args.append(scene)
	var out: Array = []
	var code: int = OS.execute(_godot, args, out, true)
	var errors: Array = []
	var warnings: Array = []
	var teardown: Array = []
	var printed: Array = []
	for ln in "\n".join(out).split("\n"):
		var s: String = str(ln).replace("\r", "").strip_edges()
		if s == "" or s.begins_with("Godot Engine v") or s.begins_with("Vulkan ") \
				or s.begins_with("OpenGL API") or s.begins_with("Using Device"):
			continue
		# Shutdown bookkeeping, not gameplay. Reported separately so a real error stays visible.
		if s.find("ObjectDB instances were leaked") >= 0 \
				or s.find("resources still in use at exit") >= 0:
			teardown.append(s)
			continue
		if s.find("ERROR") >= 0:
			errors.append(s)
		elif s.begins_with("WARNING"):
			warnings.append(s)
		elif printed.size() < 20:
			printed.append(s)
	return {"ok": code == 0 and errors.is_empty(), "exit_code": code, "frames": frames,
		"errors": errors.slice(0, 6), "warnings": warnings.slice(0, 3),
		"teardown": teardown.slice(0, 4), "output": printed}


## Read a text file inside the project. Returned as numbered lines so a caller can page
## through a long script without pulling the whole thing into one reply.
func _read_file(params: Dictionary) -> Dictionary:
	var path: String = str(params.get("path", ""))
	if not path.begins_with("res://"):
		return _fail("E_PATH", "path must start with res://")
	if not FileAccess.file_exists(path):
		return _fail("E_NO_FILE", "no such file: %s" % path)
	var all: PackedStringArray = FileAccess.get_file_as_string(path).split("\n")
	var offset: int = maxi(int(params.get("offset", 0)), 0)
	var limit: int = int(params.get("limit", 400))
	if limit <= 0:
		limit = 400
	var slice: Array = []
	var i: int = offset
	while i < all.size() and i < offset + limit:
		slice.append(String(all[i]).replace("\r", ""))
		i += 1
	return {"ok": true, "path": path, "total_lines": all.size(), "offset": offset,
		"returned": slice.size(), "truncated": offset + slice.size() < all.size(),
		"lines": slice}


## Overwrite, append or patch a text file inside the project. Patch mode demands an exact
## match count so a blind replace can never quietly hit the wrong occurrence.
func _write_file(params: Dictionary) -> Dictionary:
	if _read_only:
		return _fail("E_READ_ONLY", "daemon started with AGENTD_READ_ONLY=1")
	var path: String = str(params.get("path", ""))
	if not path.begins_with("res://"):
		return _fail("E_PATH", "path must start with res://")
	var mode: String = str(params.get("mode", "overwrite"))
	var text: String = str(params.get("text", ""))
	var before: String = FileAccess.get_file_as_string(path) if FileAccess.file_exists(path) else ""
	var after: String = before
	var replaced: int = 0
	match mode:
		"overwrite":
			after = text
		"append":
			after = before + text
		"patch":
			var old: String = str(params.get("old", ""))
			if old == "":
				return _fail("E_ARG", "patch mode needs 'old'")
			replaced = before.count(old)
			var expect: int = int(params.get("expect", 1))
			if replaced != expect:
				return _fail("E_PATCH", "'old' matched %d time(s), expected %d" % [replaced, expect])
			after = before.replace(old, text)
		_:
			return _fail("E_ARG", "mode must be one of: overwrite, append, patch")
	DirAccess.make_dir_recursive_absolute(ProjectSettings.globalize_path(path).get_base_dir())
	var fa: FileAccess = FileAccess.open(path, FileAccess.WRITE)
	if fa == null:
		return _fail("E_IO", "cannot write %s" % path)
	fa.store_string(after)
	fa.close()
	var result: Dictionary = {"ok": true, "path": path, "mode": mode, "replaced": replaced,
		"bytes": after.length(), "line_delta": after.count("\n") - before.count("\n")}
	var note: Dictionary = {"ok": true, "replaced": replaced}
	# The bytes are already on disk, so this is a warning rather than a refusal: a caller may be
	# assembling one script across several appends, and only the final state has to compile.
	if path.ends_with(".gd"):
		result["compiles"] = _script_compiles(path)
		note["compiles"] = result["compiles"]
		if not bool(result["compiles"]):
			result["code"] = "E_PARSE"
			result["notice"] = "%s was written but does not compile - run check for the message" % path
	_audit("write", {"path": path, "mode": mode, "bytes": after.length()}, note)
	return result


## Godot's own parser is the cheapest oracle there is: a script that fails to compile still loads
## as a GDScript object, but reports an empty base type. That answers "is this edit valid?" in about
## a couple of milliseconds in-process, where `check` needs a full engine boot for the same verdict.
func _script_compiles(path: String) -> bool:
	var previous: bool = Engine.print_error_messages
	Engine.print_error_messages = false
	var res = ResourceLoader.load(path, "", ResourceLoader.CACHE_MODE_IGNORE)
	Engine.print_error_messages = previous
	return res is Script and str(res.get_instance_base_type()) != ""


## Step the scene in a probe process and report what physics actually did (and/or inject scripted
## input events on specific frames). A frame count on its own cannot tell you whether the player
## fell through the floor or responded to movement input.
func _physics_run(scene: String, frames: int, inputs: Array = [], want_physics: bool = true) -> Dictionary:
	var target: String = scene
	if target == "":
		target = str(ProjectSettings.get_setting("application/run/main_scene", ""))
	if target == "":
		return _fail("E_ARG", "no scene given and run/main_scene is unset")
	if not ResourceLoader.exists(target):
		return _fail("E_LOAD", "cannot load '%s'" % target)
	var inputs_json: String = JSON.stringify(inputs).replace("\\", "\\\\").replace("'", "\\'")
	var probe: String = "res://agentd/_probe.gd"
	var src: String = """
extends SceneTree

const SCENE := '%s'
const FRAMES := %d
const INPUTS_JSON := '%s'

var _root: Node
var _applied: int = 0


func _initialize() -> void:
	var ps: PackedScene = load(SCENE)
	if ps == null:
		print('AGENTD_PHYSICS ' + JSON.stringify({'ok': false, 'error': 'cannot load scene'}))
		quit(0)
		return
	_root = ps.instantiate()
	get_root().add_child(_root)
	_step()


func _step() -> void:
	var parsed: Variant = JSON.parse_string(INPUTS_JSON)
	var events: Array = parsed if typeof(parsed) == TYPE_ARRAY else []
	for i in FRAMES:
		for ev in events:
			if typeof(ev) == TYPE_DICTIONARY and int(ev.get('frame', -1)) == i:
				_inject(ev)
		await physics_frame
	_report()
	_root.free()
	quit(0)


func _inject(ev: Dictionary) -> void:
	var pressed: bool = bool(ev.get('pressed', true))
	if ev.has('action'):
		var ie := InputEventAction.new()
		ie.action = StringName(str(ev['action']))
		ie.pressed = pressed
		ie.strength = float(ev.get('strength', 1.0 if pressed else 0.0))
		Input.parse_input_event(ie)
		_applied += 1
	elif ev.has('key'):
		var kc: int = OS.find_keycode_from_string(str(ev['key']))
		if kc != KEY_NONE:
			var ke := InputEventKey.new()
			ke.keycode = kc
			ke.physical_keycode = kc
			ke.pressed = pressed
			Input.parse_input_event(ke)
			_applied += 1


func _report() -> void:
	var bodies: Array = []
	_collect(_root, _root, bodies)
	print('AGENTD_PHYSICS ' + JSON.stringify({'ok': true, 'frames': FRAMES, 'bodies': bodies, 'inputs_applied': _applied}))


func _collect(n: Node, root: Node, out: Array) -> void:
	var path := '.' if n == root else String(root.get_path_to(n))
	if n is RigidBody3D:
		var b := n as RigidBody3D
		out.append({'p': path, 't': 'RigidBody3D', 'pos': _v(b.global_position),
			'vel': _v(b.linear_velocity), 'contacts': b.get_contact_count(),
			'monitor': b.contact_monitor, 'sleeping': b.sleeping})
	elif n is CharacterBody3D:
		var c := n as CharacterBody3D
		out.append({'p': path, 't': 'CharacterBody3D', 'pos': _v(c.global_position),
			'vel': _v(c.velocity), 'floor': c.is_on_floor()})
	for ch in n.get_children():
		_collect(ch, root, out)


func _v(x: Vector3) -> Array:
	return [x.x, x.y, x.z]
""" % [target, frames, inputs_json]
	DirAccess.make_dir_recursive_absolute(ProjectSettings.globalize_path("res://agentd"))
	var fa: FileAccess = FileAccess.open(probe, FileAccess.WRITE)
	if fa == null:
		return _fail("E_IO", "cannot write physics probe")
	fa.store_string(src)
	fa.close()

	var out: Array = []
	var code: int = OS.execute(_godot,
		["--headless", "--path", _project, "--fixed-fps", "60", "--script", probe], out, true)
	DirAccess.remove_absolute(ProjectSettings.globalize_path(probe))

	var report: Dictionary = {}
	var errors: Array = []
	var warnings: Array = []
	var teardown: Array = []
	var printed: Array = []
	for ln in "\n".join(out).split("\n"):
		var s: String = str(ln).replace("\r", "").strip_edges()
		if s == "" or s.begins_with("Godot Engine v") or s.begins_with("Vulkan ") \
				or s.begins_with("OpenGL API") or s.begins_with("Using Device"):
			continue
		if s.begins_with("AGENTD_PHYSICS "):
			var parsed: Variant = JSON.parse_string(s.substr(15))
			if typeof(parsed) == TYPE_DICTIONARY:
				report = parsed
		elif s.find("ObjectDB instances were leaked") >= 0 \
				or s.find("resources still in use at exit") >= 0:
			teardown.append(s)
		elif s.find("SCRIPT ERROR") >= 0 or s.begins_with("ERROR") or s.find("ERROR:") >= 0:
			errors.append(s)
		elif s.begins_with("WARNING"):
			warnings.append(s)
		elif printed.size() < 20:
			printed.append(s)
	if report.is_empty():
		return {"ok": false, "code": "E_PROBE", "exit_code": code,
			"errors": errors.slice(0, 6), "output": "probe produced no report"}
	if want_physics:
		var res_p: Dictionary = {"ok": bool(report.get("ok", false)), "frames": frames,
			"scene": target, "exit_code": code, "bodies": report.get("bodies", []),
			"errors": errors.slice(0, 6)}
		if not inputs.is_empty():
			res_p["inputs_applied"] = int(report.get("inputs_applied", 0))
			res_p["output"] = printed
		return res_p
	return {"ok": code == 0 and errors.is_empty() and bool(report.get("ok", false)),
		"exit_code": code, "frames": frames, "scene": target,
		"inputs_applied": int(report.get("inputs_applied", 0)),
		"errors": errors.slice(0, 6), "warnings": warnings.slice(0, 3),
		"teardown": teardown.slice(0, 4), "output": printed}


## Render N frames of a scene in a real renderer process (not --headless dummy) and save a PNG.
## Returns path, dimensions, byte size, and non_black_ratio so text-only callers can detect a black frame.
func _capture(params: Dictionary) -> Dictionary:
	if _read_only:
		return _fail("E_READ_ONLY", "daemon started with AGENTD_READ_ONLY=1")
	var target: String = str(params.get("scene", ""))
	if target == "":
		target = str(ProjectSettings.get_setting("application/run/main_scene", ""))
	if target == "":
		return _fail("E_ARG", "no scene given and run/main_scene is unset")
	if not target.begins_with("res://") or target.find("..") >= 0:
		return _fail("E_PATH", "scene must be a clean res:// path")
	if not ResourceLoader.exists(target):
		return _fail("E_LOAD", "cannot load '%s'" % target)
	var out_path: String = str(params.get("out", "res://agentd/capture.png"))
	if not out_path.begins_with("res://") or out_path.find("..") >= 0:
		return _fail("E_PATH", "out must be a clean res:// path")
	var frames: int = clampi(int(params.get("frames", 15)), 1, 300)
	var width: int = clampi(int(params.get("width", 640)), 64, 1920)
	var height: int = clampi(int(params.get("height", 360)), 64, 1920)
	var cam_v: Variant = params.get("camera", {})
	var cam: Dictionary = cam_v if typeof(cam_v) == TYPE_DICTIONARY else {}
	var cam_json: String = JSON.stringify(cam).replace("\\", "\\\\").replace("'", "\\'")
	var out_abs: String = ProjectSettings.globalize_path(out_path)
	DirAccess.make_dir_recursive_absolute(out_abs.get_base_dir())

	var probe: String = "res://agentd/_capture.gd"
	var src: String = """
extends SceneTree

const SCENE := '%s'
const OUT_ABS := '%s'
const FRAMES := %d
const CAM_JSON := '%s'

var _root: Node


func _initialize() -> void:
	var ps: PackedScene = load(SCENE)
	if ps == null:
		print('AGENTD_CAPTURE ' + JSON.stringify({'ok': false, 'error': 'cannot load scene'}))
		quit(0)
		return
	_root = ps.instantiate()
	get_root().add_child(_root)
	var cam_cfg: Variant = JSON.parse_string(CAM_JSON)
	if typeof(cam_cfg) == TYPE_DICTIONARY and not (cam_cfg as Dictionary).is_empty():
		var c := Camera3D.new()
		c.fov = float(cam_cfg.get('fov', 70.0))
		get_root().add_child(c)
		var pos_a: Variant = cam_cfg.get('pos', [0, 2, 5])
		var pos := Vector3(float(pos_a[0]), float(pos_a[1]), float(pos_a[2])) if typeof(pos_a) == TYPE_ARRAY and pos_a.size() >= 3 else Vector3(0, 2, 5)
		c.global_position = pos
		var look_a: Variant = cam_cfg.get('look_at', [0, 0, 0])
		if typeof(look_a) == TYPE_ARRAY and look_a.size() >= 3:
			var tgt := Vector3(float(look_a[0]), float(look_a[1]), float(look_a[2]))
			if tgt.distance_to(pos) > 0.001:
				c.look_at(tgt, Vector3.UP)
		c.current = true
	_go()


func _go() -> void:
	for i in FRAMES:
		await process_frame
	var tex: ViewportTexture = get_root().get_texture()
	if tex == null:
		print('AGENTD_CAPTURE ' + JSON.stringify({'ok': false, 'error': 'no viewport texture'}))
		quit(0)
		return
	var img: Image = tex.get_image()
	if img == null or img.is_empty():
		print('AGENTD_CAPTURE ' + JSON.stringify({'ok': false, 'error': 'empty image'}))
		quit(0)
		return
	var err: int = img.save_png(OUT_ABS)
	if err != OK:
		print('AGENTD_CAPTURE ' + JSON.stringify({'ok': false, 'error': 'save_png failed: ' + str(err)}))
		quit(0)
		return
	var w: int = img.get_width()
	var h: int = img.get_height()
	var non_black: int = 0
	var total: int = 0
	for gx in 16:
		for gy in 16:
			var col: Color = img.get_pixel(mini(int((gx + 0.5) * w / 16.0), w - 1), mini(int((gy + 0.5) * h / 16.0), h - 1))
			total += 1
			if col.r > 0.01 or col.g > 0.01 or col.b > 0.01:
				non_black += 1
	var ratio: float = float(non_black) / float(maxi(total, 1))
	print('AGENTD_CAPTURE ' + JSON.stringify({'ok': true, 'width': w, 'height': h, 'non_black_ratio': snappedf(ratio, 0.001)}))
	_root.free()
	quit(0)
""" % [target, out_abs.replace("\\", "/"), frames, cam_json]
	DirAccess.make_dir_recursive_absolute(ProjectSettings.globalize_path("res://agentd"))
	var fa: FileAccess = FileAccess.open(probe, FileAccess.WRITE)
	if fa == null:
		return _fail("E_IO", "cannot write capture probe")
	fa.store_string(src)
	fa.close()

	var args: Array = ["--path", _project, "--windowed", "--resolution",
		"%dx%d" % [width, height], "--script", probe]
	var driver: String = str(params.get("driver", ""))
	if driver != "":
		args.append("--rendering-driver")
		args.append(driver)
	var out: Array = []
	var code: int = OS.execute(_godot, args, out, true)
	DirAccess.remove_absolute(ProjectSettings.globalize_path(probe))

	var report: Dictionary = {}
	var errors: Array = []
	for ln in "\n".join(out).split("\n"):
		var s: String = str(ln).replace("\r", "").strip_edges()
		if s.begins_with("AGENTD_CAPTURE "):
			var parsed: Variant = JSON.parse_string(s.substr(15))
			if typeof(parsed) == TYPE_DICTIONARY:
				report = parsed
		elif s.find("SCRIPT ERROR") >= 0 or s.begins_with("ERROR"):
			errors.append(s)
	if report.is_empty():
		return {"ok": false, "code": "E_PROBE", "exit_code": code,
			"errors": errors.slice(0, 6), "output": "capture produced no report"}
	if not bool(report.get("ok", false)):
		return {"ok": false, "code": "E_IO", "error": str(report.get("error", "capture failed")),
			"exit_code": code, "errors": errors.slice(0, 6)}
	var size_bytes: int = FileAccess.get_file_as_bytes(out_path).size() if FileAccess.file_exists(out_path) else 0
	var res_c: Dictionary = {"ok": true, "scene": target, "path": out_path, "abs_path": out_abs,
		"width": int(report.get("width", width)), "height": int(report.get("height", height)),
		"frames": frames, "non_black_ratio": float(report.get("non_black_ratio", 0.0)),
		"bytes": size_bytes}
	_audit("capture", {"scene": target, "out": out_path, "frames": frames},
		{"ok": true, "bytes": size_bytes, "non_black_ratio": res_c["non_black_ratio"]})
	return res_c


## Typed project.godot operations (settings, autoloads, input actions) via ProjectSettings.save().
func _project_cmd(params: Dictionary) -> Dictionary:
	var ops_v: Variant = params.get("ops", [])
	if typeof(ops_v) != TYPE_ARRAY or (ops_v as Array).is_empty():
		return _fail("E_ARG", "project requires non-empty ops array")
	var ops: Array = ops_v
	var mutating := false
	for op_v in ops:
		if typeof(op_v) != TYPE_DICTIONARY:
			return _fail("E_ARG", "each op must be an object")
		if str((op_v as Dictionary).get("op", "")) != "get_setting":
			mutating = true
	if mutating and _read_only:
		return _fail("E_READ_ONLY", "daemon started with AGENTD_READ_ONLY=1")

	var applied: Array = []
	for op_v in ops:
		var op: Dictionary = op_v
		var kind: String = str(op.get("op", ""))
		match kind:
			"get_setting":
				var key: String = str(op.get("key", ""))
				if key == "":
					return _fail("E_ARG", "get_setting requires key")
				var has_key: bool = ProjectSettings.has_setting(key)
				applied.append({"ok": true, "op": kind, "key": key, "exists": has_key,
					"value": ProjectSettings.get_setting(key) if has_key else null})
			"set_setting":
				var key: String = str(op.get("key", ""))
				if key == "" or not op.has("value"):
					return _fail("E_ARG", "set_setting requires key and value")
				ProjectSettings.set_setting(key, op["value"])
				applied.append({"ok": true, "op": kind, "key": key})
			"add_autoload":
				var aname: String = str(op.get("name", ""))
				var apath: String = str(op.get("path", ""))
				var singleton: bool = bool(op.get("singleton", true))
				if aname == "" or not apath.begins_with("res://") or apath.find("..") >= 0:
					return _fail("E_PATH", "add_autoload requires name and clean res:// path")
				var val: String = ("*" if singleton else "") + apath
				ProjectSettings.set_setting("autoload/" + aname, val)
				applied.append({"ok": true, "op": kind, "name": aname, "value": val})
			"remove_autoload":
				var aname: String = str(op.get("name", ""))
				if aname == "":
					return _fail("E_ARG", "remove_autoload requires name")
				ProjectSettings.set_setting("autoload/" + aname, null)
				applied.append({"ok": true, "op": kind, "name": aname})
			"add_input_action":
				var aname: String = str(op.get("name", ""))
				var keys_v: Variant = op.get("keys", [])
				var dz: float = float(op.get("deadzone", 0.5))
				if aname == "" or typeof(keys_v) != TYPE_ARRAY:
					return _fail("E_ARG", "add_input_action requires name and keys array")
				var events: Array = []
				for k in (keys_v as Array):
					var ks: String = str(k)
					var kc: int = OS.find_keycode_from_string(ks)
					if kc == KEY_NONE:
						return _fail("E_ARG", "unknown key '%s'" % ks)
					var ke := InputEventKey.new()
					ke.physical_keycode = kc
					ke.keycode = kc
					events.append(ke)
				ProjectSettings.set_setting("input/" + aname, {"deadzone": dz, "events": events})
				applied.append({"ok": true, "op": kind, "name": aname, "keys": (keys_v as Array).size()})
			"remove_input_action":
				var aname: String = str(op.get("name", ""))
				if aname == "":
					return _fail("E_ARG", "remove_input_action requires name")
				ProjectSettings.set_setting("input/" + aname, null)
				applied.append({"ok": true, "op": kind, "name": aname})
			_:
				return _fail("E_OP", "unknown project op '%s'" % kind)

	if mutating:
		var err: int = ProjectSettings.save()
		if err != OK:
			return _fail("E_SAVE", "ProjectSettings.save() failed: %d" % err)
		_audit("project", {"ops": ops.size()}, {"ok": true, "applied": applied.size()})
	return {"ok": true, "saved": mutating, "applied": applied}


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
			var unchanged: int = 0
			var changed: Array = []
			for path in cp["files"].keys():
				var want: PackedByteArray = cp["files"][path]
				# Rewriting files that never changed churns mtimes for no reason and hides what the
				# rollback actually touched, so compare first and report both counts.
				if FileAccess.get_file_as_bytes(str(path)) == want:
					unchanged += 1
					continue
				var fa := FileAccess.open(str(path), FileAccess.WRITE)
				if fa != null:
					fa.store_buffer(want)
					fa.close()
					restored += 1
					changed.append(str(path))
			return {"ok": true, "tag": cp["tag"], "restored": restored, "unchanged": unchanged,
				"files": changed.slice(0, 20), "checkpoints": _tx.size()}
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
