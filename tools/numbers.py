"""Build and verify the registry of every number the docs are allowed to cite.

Any time figure in the documentation must appear here. That does not make a stale number correct -
it makes an *unregistered* number impossible, which is how the 164 ms and 1,010 ms figures survived
for so long: nothing checked that they still existed anywhere else.

    python tools/numbers.py --build     # rewrite benchmarks/results.json from the docs
    python tools/numbers.py --check     # fail if a doc cites an unregistered figure
"""
import argparse
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
REGISTRY = ROOT / "benchmarks" / "results.json"
DOCS = ["README.md", "ROADMAP.md", "SECURITY.md", "docs/architecture.md",
        "docs/benchmarks.md", "docs/cookbook.md", "docs/protocol.md"]

# Figures that are quoted only to say they were wrong. Keeping them registered stops them from
# being reintroduced as if they were current.
RETIRED = {
    "164 ms": "check on a demo, measured on a toy project and generalised - real value is 1,092 ms",
    "1,010 ms": "editor boot measured with --quit-after 0, which never exits",
    "3,562 ms": "cold-start run on a heavier project, not reproducible",
    "6.9 ms": "round-trip before the client was re-measured; now 6-7 ms",
    "1.09 s": "old check figure; now 1,088-1,240 ms",
    "1.4 s": "old per-file check figure; now 1,134-1,168 ms",
}

PATTERN = re.compile(r"(\d[\d,]*(?:\.\d+)?)\s*(ms|s|MB|KB|GB)\b|(\d[\d,]*(?:\.\d+)?)x\b")


def _magnitude(figure):
    m = re.match(r"[\d.]+", figure.replace(",", ""))
    return float(m.group(0)) if m else 0.0


def scan():
    """Every time figure currently in the docs, with the files citing it."""
    found = {}
    for name in DOCS:
        text = (ROOT / name).read_text(encoding="utf-8")
        for m in PATTERN.finditer(text):
            figure = m.group(0) if m.group(2) else m.group(3) + "x"
            found.setdefault(figure, set()).add(name)
    return found


def build():
    found = scan()
    registry = {}
    for figure, where in found.items():
        registry[figure] = {
            "kind": "retired" if figure in RETIRED else "current",
            "where": sorted(where),
        }
        if figure in RETIRED:
            registry[figure]["why"] = RETIRED[figure]
    data = {
        "measured_on": {
            "date": "2026-12-10",
            "machine": "Windows 11, 16 logical cores, 31.5 GB RAM",
            "engine": "Godot 4.7.2-stable (official), headless",
            "python": "3.13",
        },
        "how_to_update": [
            "re-measure with the command in the doc",
            "edit the doc",
            "run: python tools/numbers.py --build",
            "run: python tools/numbers.py --check   and   python tools/fact_check.py",
        ],
        "registry": dict(sorted(registry.items(), key=lambda kv: _magnitude(kv[0]))),
    }
    REGISTRY.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    print(f"wrote {REGISTRY.relative_to(ROOT)}: {len(registry)} figures "
          f"({sum(1 for v in registry.values() if v['kind'] == 'retired')} retired)")


def check():
    if not REGISTRY.is_file():
        print("no benchmarks/results.json - run --build first")
        return 1
    registry = json.loads(REGISTRY.read_text(encoding="utf-8"))["registry"]
    found = scan()
    unknown = {f: sorted(w) for f, w in found.items() if f not in registry}
    stale = [f for f in registry if f not in found]
    if unknown:
        print("unregistered figures in docs:")
        for f, w in sorted(unknown.items()):
            print(f"  {f:12} {', '.join(w)}")
    if stale:
        print("registered but no longer cited (harmless, but the registry is out of date):")
        for f in sorted(stale):
            print(f"  {f}")
    print(f"\n{len(found)} figures cited, {len(registry)} registered, "
          f"{len(unknown)} unregistered")
    return 1 if unknown else 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--build", action="store_true")
    ap.add_argument("--check", action="store_true")
    a = ap.parse_args()
    if a.build:
        build()
        sys.exit(0)
    sys.exit(check())
