#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Build the desktop installer for this platform.

    uv run python scripts/build_desktop.py

1. builds the web UI into the core package
2. builds the core wheel and checks the UI is inside it
3. stages the wheel, a `uv` binary and the core's dependencies as uv.lock pins
   them (constraints.txt) as app resources
4. runs `tauri build` (NSIS installer on Windows, .app and .dmg on macOS, a
   .deb on Linux)
5. on Linux, fills in what Tauri's .deb bundler cannot set (see repack_deb)

Needs Node.js and a Rust toolchain, and on Linux dpkg-dev. Output lands in
desktop/src-tauri/target/release/bundle/ (or under $CARGO_TARGET_DIR).
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RES = ROOT / "desktop" / "src-tauri" / "resources"
NPM = "npm.cmd" if sys.platform == "win32" else "npm"
NPX = "npx.cmd" if sys.platform == "win32" else "npx"
CONSTRAINTS = "constraints.txt"  # the shell looks for this name (main.rs)
PINNED = re.compile(r"^([A-Za-z0-9][A-Za-z0-9._-]*)==([^\s;\\]+)")
REQUIRES = re.compile(r"(?m)^Requires-Dist: ([A-Za-z0-9][A-Za-z0-9._-]*)")

# The Linux package. Tauri names it after the product (iris-echo) and gives it
# no maintainer address, no homepage and no library versions.
DEB_PACKAGE = "irisecho"
DEB_MAINTAINER = "The IrisEcho contributors <335791650+ribbiteer@users.noreply.github.com>"
DEB_HOMEPAGE = "https://github.com/ribbiteer/irisecho"
# What Tauri always writes into Depends; dpkg-shlibdeps names the same libraries
# under their current package names (libgtk-3-0t64), with versions.
TAURI_DEPENDS = {"libwebkit2gtk-4.1-0", "libgtk-3-0"}
DEB_FIELDS = [
    "Package",
    "Version",
    "Architecture",
    "Installed-Size",
    "Maintainer",
    "Section",
    "Priority",
    "Homepage",
    "Depends",
    "Recommends",
    "Description",
]


def run(args: list[str], cwd: Path) -> None:
    print(f"$ {' '.join(args)}", flush=True)
    subprocess.run(args, cwd=cwd, check=True)


def canonical(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def export_constraints(dest: Path) -> dict[str, list[str]]:
    """Write the core's runtime dependencies, exactly as uv.lock records them.

    The shell installs the core wheel with this file as its constraints, so an
    installer keeps installing the versions it was released with whatever is
    published later. Versions for every platform are in it, each behind its
    marker, with the hashes of the files uv may download. Returns the versions
    recorded for each package.
    """
    from uv import find_uv_bin

    args = [find_uv_bin(), "export", "--locked", "--no-dev", "--package", "irisecho-core"]
    args += ["--no-emit-workspace", "--no-header", "--format", "requirements.txt"]
    run([*args, "--output-file", str(dest), "--quiet"], ROOT)
    pins: dict[str, list[str]] = {}
    for line in dest.read_text(encoding="utf-8").splitlines():
        m = PINNED.match(line)
        if m:
            pins.setdefault(canonical(m.group(1)), []).append(m.group(2))
        elif line and not line.startswith((" ", "#")):
            sys.exit(f"{dest.name} has a requirement without an exact version: {line}")
    if not pins:
        sys.exit(f"{dest.name} is empty")
    return pins


def read_control(text: str) -> dict[str, str]:
    """A DEBIAN/control file's fields; continuation lines stay with their field."""
    fields: dict[str, str] = {}
    name = ""
    for line in text.splitlines():
        if line.startswith((" ", "\t")) and name:
            fields[name] += "\n" + line
        elif ":" in line:
            name, value = line.split(":", 1)
            fields[name] = value.strip()
    return fields


def debian_control(tauri_control: str, shlibs: str) -> str:
    """The control file of the package as shipped, from the one Tauri wrote.

    `shlibs` is dpkg-shlibdeps' list for the binaries inside (libc6, GTK,
    WebKitGTK, ... with versions). It takes the place of Tauri's own two
    unversioned entries; the rest of Tauri's Depends (the GStreamer plugins from
    tauri.linux.conf.json) is kept.
    """
    fields = read_control(tauri_control)
    tauri = [d.strip() for d in fields.get("Depends", "").split(",") if d.strip()]
    depends = [d.strip() for d in shlibs.split(",") if d.strip()]
    depends += [d for d in tauri if d not in TAURI_DEPENDS and d not in depends]
    fields.update(
        {
            "Package": DEB_PACKAGE,
            "Maintainer": DEB_MAINTAINER,
            "Homepage": DEB_HOMEPAGE,
            "Depends": ", ".join(depends),
        }
    )
    unknown = set(fields) - set(DEB_FIELDS)
    if unknown:
        sys.exit(f"Tauri wrote control fields this script does not know: {', '.join(unknown)}")
    return "".join(f"{k}: {fields[k]}\n" for k in DEB_FIELDS if fields.get(k))


def shlib_depends(binaries: list[Path]) -> str:
    """dpkg-shlibdeps' Depends for these files (it wants a debian/control to run beside)."""
    with tempfile.TemporaryDirectory() as tmp:
        (Path(tmp) / "debian").mkdir()
        (Path(tmp) / "debian" / "control").write_text(
            f"Source: {DEB_PACKAGE}\n\nPackage: {DEB_PACKAGE}\nArchitecture: any\n",
            encoding="utf-8",
        )
        args = ["dpkg-shlibdeps", "-O", *(f"-e{b}" for b in binaries)]
        out = subprocess.run(
            args, cwd=tmp, capture_output=True, text=True, check=True, stdin=subprocess.DEVNULL
        ).stdout
    for line in out.splitlines():
        if line.startswith("shlibs:Depends="):
            return line.split("=", 1)[1]
    sys.exit("dpkg-shlibdeps found no libraries")


def repack_deb(bundle: Path) -> Path:
    """Give Tauri's .deb its package name, maintainer, homepage and library versions."""
    (deb,) = bundle.glob("deb/*.deb")
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp) / "root"
        run(["dpkg-deb", "--raw-extract", str(deb), str(root)], ROOT)
        control = root / "DEBIAN" / "control"
        binaries = [
            root / "usr" / "bin" / "irisecho-app",
            next(root.glob("usr/lib/*/resources/uv")),
        ]
        text = debian_control(control.read_text(encoding="utf-8"), shlib_depends(binaries))
        control.write_text(text, encoding="utf-8", newline="\n")
        fields = read_control(text)
        out = deb.with_name(f"{DEB_PACKAGE}_{fields['Version']}_{fields['Architecture']}.deb")
        run(["dpkg-deb", "--root-owner-group", "--build", str(root), str(out)], ROOT)
    deb.unlink()
    return out


def main() -> int:
    run([NPM, "ci", "--no-audit", "--no-fund"], ROOT / "ui")
    run([NPM, "run", "build"], ROOT / "ui")

    if RES.exists():
        shutil.rmtree(RES)
    RES.mkdir(parents=True)
    run(["uv", "build", "--wheel", "--out-dir", str(RES), str(ROOT / "core")], ROOT)
    (RES / ".gitignore").unlink(missing_ok=True)  # uv build writes one; keep it out of the app
    (wheel,) = RES.glob("irisecho_core-*.whl")
    with zipfile.ZipFile(wheel) as z:
        if "irisecho_core/web/index.html" not in z.namelist():
            sys.exit("The wheel is missing the web UI.")

    from uv import find_uv_bin

    uv = Path(find_uv_bin())
    shutil.copy2(uv, RES / uv.name)
    pins = export_constraints(RES / CONSTRAINTS)
    with zipfile.ZipFile(wheel) as z:
        (metadata,) = [n for n in z.namelist() if n.endswith(".dist-info/METADATA")]
        needs = REQUIRES.findall(z.read(metadata).decode("utf-8"))
    unpinned = sorted({canonical(n) for n in needs} - set(pins))
    if unpinned:
        sys.exit(f"uv.lock records no version for: {', '.join(unpinned)}")
    print(f"staged {wheel.name}, {uv.name} and {CONSTRAINTS} ({len(pins)} pinned packages)")

    bundles = {"win32": "nsis", "darwin": "app,dmg"}.get(sys.platform, "deb")
    target = os.environ.get("CARGO_TARGET_DIR") or ROOT / "desktop" / "src-tauri" / "target"
    out = Path(target) / "release" / "bundle"
    shutil.rmtree(out / "deb", ignore_errors=True)  # an earlier build's package is not this one
    run([NPM, "ci", "--no-audit", "--no-fund"], ROOT / "desktop")
    run([NPX, "tauri", "build", "--bundles", bundles], ROOT / "desktop")
    if bundles == "deb":
        repack_deb(out)
    for f in sorted(out.rglob("*")):
        if f.suffix in (".exe", ".dmg", ".AppImage", ".deb") and f.is_file():
            print(f"built {f} ({f.stat().st_size / 2**20:.1f} MB)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
