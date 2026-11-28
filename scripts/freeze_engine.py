#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Record the exact package versions of an engine environment that works.

    uv run python scripts/freeze_engine.py kokoro path/to/engines/kokoro/.venv

Writes core/src/irisecho_core/engines/<package>/constraints.txt. Installing the
engine then resolves against those versions, so a new release on PyPI cannot
change what a new install gets. Run it on an environment you have just used
successfully, after changing an engine's packages.

Packages installed from a URL are left out (the engine pins those itself), and
build tags such as +cu130 are dropped so the same file serves every CUDA
build and the CPU one.

One file serves every platform. A freeze replaces only the versions of the
platform it runs on and keeps what the others recorded: a version the same on
every recorded platform is one plain line, any other carries a
`; sys_platform == '...'` marker (Linux has packages Windows never installs,
such as the nvidia-* CUDA libraries and triton). The `# Recorded on:` line says
which platforms the file holds; a file without it was recorded on Windows.

ACE-Step and Stable Audio are installed from their projects' own uv.lock, which
already fixes every version. Each also makes one pip call next to the lock; for
those two (LOCKED) the file holds what that call can reach, the packages it
names and everything they depend on, and nothing else, so the lock stays the
one record of the rest on every platform it covers.
"""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).parents[1]
ENGINES = ROOT / "core" / "src" / "irisecho_core" / "engines"
PACKAGES = {
    "kokoro": "kokoro",
    "chatterbox": "chatterbox",
    "prompt-writer": "promptwriter",
    "comfy": "comfy",
    "ace-step": "acestep",
    "stable-audio": "stableaudio",
}
# Engines synced from an upstream uv.lock: the packages their extra pip call names.
LOCKED = {
    "ace-step": ["soundfile"],
    "stable-audio": ["torch", "torchaudio"],
}
PIN = re.compile(r"^([A-Za-z0-9][A-Za-z0-9._-]*)==([^\s;+]+)(\+\S+)?$")
TREE = re.compile(r"([A-Za-z0-9][A-Za-z0-9._-]*) v\S+")
# A line of a constraints file: name==version, for one platform or all of them.
RECORDED = re.compile(r"^([a-z0-9][a-z0-9._-]*)==(\S+?)(?:\s*;\s*sys_platform\s*==\s*'(\w+)')?$")
RECORDED_ON = "# Recorded on: "
LEGACY_PLATFORM = "win32"  # every file written before the marker format was frozen on Windows


def uv() -> str:
    from uv import find_uv_bin

    return find_uv_bin()


def canonical(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def reachable(python: Path, roots: list[str]) -> set[str]:
    """The named packages and everything they depend on, as installed."""
    args = [uv(), "pip", "tree", "--python", str(python)]
    for root in roots:
        args += ["--package", root]
    out = subprocess.run(
        args, capture_output=True, text=True, check=True, stdin=subprocess.DEVNULL
    ).stdout
    names = {canonical(m.group(1)) for line in out.splitlines() if (m := TREE.search(line))}
    missing = {canonical(r) for r in roots} - names
    if missing:
        sys.exit(f"not installed in that environment: {', '.join(sorted(missing))}")
    return names


def read_recorded(text: str) -> dict[str, dict[str, str]]:
    """{platform: {package: version}} as a constraints file records them."""
    platforms = [LEGACY_PLATFORM]
    shared: dict[str, str] = {}
    marked: dict[str, dict[str, str]] = {}
    for line in text.splitlines():
        if line.startswith(RECORDED_ON):
            platforms = [p.strip() for p in line[len(RECORDED_ON) :].split(",") if p.strip()]
            continue
        if not line.strip() or line.startswith("#"):
            continue
        m = RECORDED.match(line.strip())
        if not m:
            sys.exit(f"cannot read this constraints line: {line}")
        name, version, platform = m.groups()
        if platform:
            marked.setdefault(platform, {})[name] = version
        else:
            shared[name] = version
    unknown = set(marked) - set(platforms)
    if unknown:
        sys.exit(f"lines for {', '.join(sorted(unknown))} but not recorded on it")
    return {p: {**shared, **marked.get(p, {})} for p in platforms}


def merge(text: str, platform: str, pins: dict[str, str]) -> tuple[list[str], list[str]]:
    """Replace one platform's versions in a constraints file's text.

    Returns (the platforms now recorded, the requirement lines).
    """
    recorded = read_recorded(text) if text else {}
    recorded[platform] = pins
    platforms = sorted(recorded)
    lines = []
    for name in sorted(set().union(*recorded.values())):
        versions = {p: recorded[p].get(name) for p in platforms}
        if len(set(versions.values())) == 1:  # on every platform, the same version
            lines.append(f"{name}=={versions[platforms[0]]}")
            continue
        for p in platforms:
            if versions[p]:
                lines.append(f"{name}=={versions[p]} ; sys_platform == '{p}'")
    return platforms, lines


def main() -> int:
    if len(sys.argv) != 3 or sys.argv[1] not in PACKAGES:
        sys.exit(f"usage: freeze_engine.py {{{','.join(PACKAGES)}}} path/to/.venv")
    engine, venv = sys.argv[1], Path(sys.argv[2])
    python = venv / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")
    out = subprocess.run(
        [uv(), "pip", "freeze", "--python", str(python)],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    only = reachable(python, LOCKED[engine]) if engine in LOCKED else None
    pins = {}
    for line in out.splitlines():
        m = PIN.match(line.strip())
        if m and (only is None or canonical(m.group(1)) in only):
            pins[m.group(1).lower().replace("_", "-")] = m.group(2)
    if not pins:
        sys.exit(f"no packages found in {venv}")
    target = ENGINES / PACKAGES[engine] / "constraints.txt"
    existing = target.read_text(encoding="utf-8") if target.is_file() else ""
    platforms, lines = merge(existing, sys.platform, pins)
    if only is None:
        what = f"# The {engine} engine's packages, exactly"
    else:
        what = (
            f"# What the {engine} engine installs next to its project's uv.lock\n"
            f"# ({', '.join(LOCKED[engine])}, with dependencies), exactly"
        )
    header = (
        f"{what} as in an environment known to work.\n"
        "# Written by scripts/freeze_engine.py; do not edit by hand.\n"
        f"{RECORDED_ON}{', '.join(platforms)}\n"
    )
    target.write_text(header + "\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    print(
        f"wrote {target.relative_to(ROOT)} ({len(pins)} packages on {sys.platform}; "
        f"recorded on {', '.join(platforms)})"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
