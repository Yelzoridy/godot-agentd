"""Fact-check the repo against its own code.

Ground truth is parsed from the implementation, then every doc is diffed against it. Run from the
repo root:  python tools/fact_check.py
"""
import json
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
fails = []
notes = []


def read(p):
    return (ROOT / p).read_text(encoding="utf-8", errors="replace")


def tracked():
    out = subprocess.run(["git", "ls-files"], cwd=ROOT, capture_output=True, text=True).stdout
    return [x for x in out.splitlines() if x]


def section(text, start, end):
    i = text.find(start)
    if i < 0:
        return ""
    j = text.find(end, i + len(start))
    return text[i:j if j > 0 else len(text)]


# ---------------------------------------------------------------- ground truth
gd = read("daemon/agentd.gd")
dispatch = section(gd, "var result: Dictionary\n\tmatch method:", "return JSON.stringify")
verbs = re.findall(r'^\t\t"([a-z_]+)":$', dispatch, re.M)
ops = re.findall(r'^\t\t"([a-z_]+)":$', section(gd, "match kind:", "var made: Object"), re.M)
apply = section(gd, "func _apply_op", "func _find")
ops = sorted(set(re.findall(r'^\t\t"([a-z_]+)":$', apply, re.M)))

bridge = read("mcp/mcp_bridge.py")
tools = re.findall(r'"name": "(godot_[a-z]+)"', bridge)
version_bridge = re.search(r'VERSION = "([\d.]+)"', bridge).group(1)
version_pyproject = re.search(r'version = "([\d.]+)"', read("pyproject.toml")).group(1)

codes = sorted(set(re.findall(r'_fail\("(E_[A-Z_]+)"', gd)
                   + re.findall(r'return "(E_[A-Z_]+)"', gd)
                   + re.findall(r'"code": "(E_[A-Z_]+)"', gd)
                   + re.findall(r'\["code"\] = "(E_[A-Z_]+)"', gd)))
rpc = sorted(set(re.findall(r'_err\(id, (-\d+)', gd)))
env_gd = sorted(set(re.findall(r'OS\.get_environment\("([A-Z_]+)"\)', gd)))
env_bridge = sorted(set(re.findall(r'os\.environ\.get\("([A-Z_]+)"', bridge)))
rl_max = re.search(r"const RL_MAX := (\d+)", gd).group(1)
max_line = re.search(r'MAX_LINE\w*\s*:?=\s*([\d\s\*]+)', gd)
port = re.search(r"const PORT := (\d+)", gd).group(1)

truth = {
    "verbs": verbs,
    "ops": ops,
    "tools": tools,
    "version_bridge": version_bridge,
    "version_pyproject": version_pyproject,
    "codes": codes,
    "rpc": rpc,
    "env": sorted(set(env_gd + env_bridge)),
    "rl_max": rl_max,
    "port": port,
}
print("=== ground truth ===")
print(f"verbs ({len(verbs)}): {', '.join(verbs)}")
print(f"ops ({len(ops)}): {', '.join(ops)}")
print(f"mcp tools ({len(tools)}): {', '.join(tools)}")
print(f"error codes ({len(codes)}): {', '.join(codes)}")
print(f"rpc codes: {', '.join(rpc)}")
print(f"env: {', '.join(truth['env'])}")
print(f"rate limit: {rl_max}/s   port: {port}")
print(f"version bridge={version_bridge} pyproject={version_pyproject}")

if version_bridge != version_pyproject:
    fails.append(f"version mismatch: bridge {version_bridge} vs pyproject {version_pyproject}")


def check_doc_lists(doc, name):
    """Any doc that lists ops, verbs, tools or codes must match the implementation."""
    text = read(doc)

    mentioned_ops = sorted(set(re.findall(r"`([a-z_]+)`", text)) & set(ops))
    for op in mentioned_ops:
        if op not in text:
            fails.append(f"{doc}: op {op} referenced but missing from text")
    # an op named backticked in the ops section must exist in code
    for cand in sorted(set(re.findall(r"`([a-z_]+)`", text))):
        if cand in {"set_prop", "add_node", "remove_node", "set_script", "add_group", "set_cell",
                    "set_texture", "rename", "reparent", "disconnect", "connect", "instance_node",
                    "duplicate_node", "set_resource"} and cand not in ops:
            fails.append(f"{doc}: documents op '{cand}' that does not exist in _apply_op")
    for code in sorted(set(re.findall(r"`(E_[A-Z_]+)`", text))):
        if code not in codes:
            fails.append(f"{doc}: documents error code '{code}' that the daemon never returns")
    notes.append(f"{doc}: {len(mentioned_ops)} ops mentioned, "
                 f"{len(set(re.findall(r'`(E_[A-Z_]+)`', text)))} codes")


for doc in ("README.md", "docs/protocol.md", "docs/cookbook.md", "ROADMAP.md", "SECURITY.md"):
    check_doc_lists(doc, ROOT / doc)

# ---------------------------------------------------------------- counts in prose
readme = read("README.md")
roadmap = read("ROADMAP.md")
protocol = read("docs/protocol.md")

for doc, text in (("README.md", readme), ("ROADMAP.md", roadmap), ("docs/protocol.md", protocol)):
    m = re.search(r"([A-Za-z ]+?)verbs", text)
    for num_word, n in (("one", 1), ("two", 2), ("three", 3), ("four", 4), ("five", 5),
                        ("six", 6), ("seven", 7), ("eight", 8), ("nine", 9), ("ten", 10),
                        ("eleven", 11), ("twelve", 12), ("thirteen", 13), ("fourteen", 14),
                        ("fifteen", 15)):
        if re.search(rf"\b{num_word}\b (verbs|ops)", text, re.I):
            kind = "verbs" if re.search(rf"\b{num_word}\b verbs", text, re.I) else "ops"
            actual = len(verbs) if kind == "verbs" else len(ops)
            if n != actual:
                fails.append(f"{doc}: says '{num_word} {kind}' but there are {actual}")
            else:
                notes.append(f"{doc}: '{num_word} {kind}' matches ({actual})")

m = re.search(r"(\d+) assertions", readme)
if m:
    claimed = int(m.group(1))
    notes.append(f"README claims {claimed} assertions")

suite_list = re.findall(r'\("([a-z]+)", "[^"]+", (?:True|False)\)', read("..github/run_suites.py".replace("..", ".")))
suite_count = len(suite_list)
for doc_name, text in (("README.md", readme), ("ROADMAP.md", roadmap)):
    for n in re.findall(r"(\d+) suites", text):
        if int(n) != suite_count:
            fails.append(f"{doc_name}: says '{n} suites' but run_suites.py has {suite_count}")
        else:
            notes.append(f"{doc_name}: '{n} suites' matches run_suites.py ({suite_count})")

# op count spelled as digits anywhere
for doc, text in (("README.md", readme), ("docs/protocol.md", protocol)):
    for n in re.findall(r"(\d+)\s+ops\b", text):
        if int(n) <= 30 and int(n) != len(ops):
            fails.append(f"{doc}: says '{n} ops' but _apply_op has {len(ops)}")

# ---------------------------------------------------------------- protocol numbers
if f"{rl_max}" not in protocol:
    fails.append(f"protocol.md: rate limit {rl_max} not mentioned")
for word, val in (("1 MB", None),):
    if "1 MB" in protocol and max_line is None:
        notes.append("protocol says 1 MB line cap; no MAX_LINE constant found - check manually")

for env in truth["env"]:
    if env not in protocol and env not in readme:
        fails.append(f"{env} is read by the code but documented nowhere")

for code in codes:
    if code not in protocol:
        fails.append(f"error code {code} exists but protocol.md does not document it")

# ---------------------------------------------------------------- stale booby traps
arch = read("docs/architecture.md")
for line in arch.splitlines():
    if "quit-after 0" in line and "MB" in line:
        fails.append("architecture.md: measures with `--quit-after 0`, which never exits")
if "1,010 ms" in arch:
    notes.append("architecture.md still cites 1,010 ms boot - measured with a flag that hangs")

# Retired figures are tracked by tools/numbers.py, which knows they may only appear where the
# docs explain that they were wrong. Re-checking them here duplicated that logic and produced a
# false positive on the very paragraph that documents the retirement.

# ---------------------------------------------------------------- links
urls = set()
for f in tracked():
    if Path(f).suffix in {".md", ".cmd", ".py", ".toml", ".gd"}:
        urls |= set(re.findall(r"https?://[^\s)\"'<>]+", read(f)))
urls = {u.rstrip(".,;:)`") for u in urls}
urls = {u for u in urls if "{" not in u and "}" not in u}
print(f"\n=== links ({len(urls)}) ===")
import urllib.request
import urllib.error
for u in sorted(urls):
    if any(x in u for x in ("godotengine.org/", "godotengine.org\"")):
        pass
    try:
        req = urllib.request.Request(u, method="HEAD", headers={"User-Agent": "fact-check"})
        with urllib.request.urlopen(req, timeout=20) as r:
            status = r.status
    except urllib.error.HTTPError as e:
        status = e.code
    except Exception as e:
        status = type(e).__name__
    flag = "OK " if status in (200, 301, 302) else "BAD"
    if flag == "BAD":
        fails.append(f"link {u} -> {status}")
    print(f"{flag} {status} {u}")

print("\n=== notes ===")
for n in notes:
    print(" ", n)
print("\n=== FAILURES ===")
if fails:
    for f in fails:
        print(" !", f)
else:
    print("  none")
(ROOT / "tools" / "fact_check.json").write_text(
    json.dumps({"truth": truth, "fails": fails, "notes": notes}, indent=2), encoding="utf-8")
sys.exit(1 if fails else 0)
