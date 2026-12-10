#!/usr/bin/env python3
"""Run every suite and report all results, so one failure does not hide the rest."""
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SUITES = [
    ("daemon", "daemon/test_agentd.py", False),
    ("ops", "daemon/test_ops.py", False),
    ("features", "daemon/test_features.py", False),
    ("robustness", "daemon/test_robustness.py", True),
    ("mcp", "mcp/test_mcp.py", False),
    ("cli", "mcp/test_cli.py", False),
    ("game", "examples/build_game.py", False),
    ("cookbook", "examples/verify_cookbook.py", False),
]


def main():
    failed = []
    for name, script, wants_root in SUITES:
        cmd = [sys.executable, str(ROOT / script)]
        if wants_root:
            cmd.append(str(ROOT))
        print(f"\n===== {name}: {script} =====", flush=True)
        code = subprocess.call(cmd, cwd=str(ROOT))
        print(f"----- {name} exit={code} -----", flush=True)
        if code != 0:
            failed.append(name)
    print("\n===== RESULT =====")
    for name, _, _ in SUITES:
        print(f"{'FAIL' if name in failed else 'PASS'}  {name}")
    if failed:
        print(f"\n{len(failed)} suite(s) failed: {', '.join(failed)}")
        return 1
    print(f"\nall {len(SUITES)} suites passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
