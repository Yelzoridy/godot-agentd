#!/usr/bin/env python3
"""Download a Godot editor build for the current runner and export GODOT_EXE.

    python .github/get_godot.py [4.7.2]

Asset names follow the godot-builds release convention:
`Godot_v<tag>_linux.x86_64.zip`, `Godot_v<tag>_win64.exe.zip`, `Godot_v<tag>_macos.universal.zip`.
"""
import os
import platform
import stat
import sys
import urllib.request
import zipfile
from pathlib import Path

REPO = "godotengine/godot-builds"
DEST = Path(os.environ.get("GODOT_DIR", Path.home() / ".godot-ci"))


def asset_for(tag):
    system = platform.system()
    if system == "Linux":
        return f"Godot_v{tag}_linux.x86_64.zip"
    if system == "Windows":
        return f"Godot_v{tag}_win64.exe.zip"
    if system == "Darwin":
        return f"Godot_v{tag}_macos.universal.zip"
    raise SystemExit(f"unsupported platform: {system}")


def find_executable(root):
    for pattern in ("*_console.exe", "*.exe", "Godot.app/Contents/MacOS/Godot"):
        hits = list(root.rglob(pattern))
        if hits:
            return hits[0]
    plain = [p for p in root.rglob("Godot*") if p.is_file() and p.suffix == ""]
    if plain:
        return plain[0]
    raise SystemExit(f"no Godot executable found under {root}")


def main():
    tag = sys.argv[1] if len(sys.argv) > 1 else "4.7.2"
    if not tag.endswith("-stable"):
        tag = f"{tag}-stable"
    asset = asset_for(tag)
    url = f"https://github.com/{REPO}/releases/download/{tag}/{asset}"

    DEST.mkdir(parents=True, exist_ok=True)
    try:
        exe = find_executable(DEST)
    except SystemExit:
        print(f"downloading {url}", flush=True)
        archive = DEST / asset
        urllib.request.urlretrieve(url, archive)
        with zipfile.ZipFile(archive) as zf:
            zf.extractall(DEST)
        exe = find_executable(DEST)

    if os.name != "nt":
        exe.chmod(exe.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)

    print(f"GODOT_EXE={exe}")
    if os.environ.get("GITHUB_ENV"):
        with open(os.environ["GITHUB_ENV"], "a", encoding="utf-8") as fh:
            fh.write(f"GODOT_EXE={exe}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
