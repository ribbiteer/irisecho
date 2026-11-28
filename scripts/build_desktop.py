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

import gzip
import hashlib
import os
import re
import shutil
import subprocess
import sys
import tempfile
import textwrap
import zipfile
from datetime import UTC, datetime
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
    synopsis, _, long = fields.get("Description", "").partition("\n")
    # Tauri writes the long description as one line; control lines stay under 80 columns.
    wrapped = textwrap.wrap(" ".join(long.split()), width=78)
    fields["Description"] = "\n".join([synopsis, *(f" {line}" for line in wrapped)])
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


def gzip_to(data: bytes, dest: Path) -> None:
    """Compressed the way Debian wants it: best, with no name or time inside (reproducible)."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    with (
        dest.open("wb") as raw,
        gzip.GzipFile(filename="", mode="wb", compresslevel=9, fileobj=raw, mtime=0) as z,
    ):
        z.write(data)


def release_date() -> str:
    """The date of the commit being built (or SOURCE_DATE_EPOCH), in a changelog's format."""
    stamp = os.environ.get("SOURCE_DATE_EPOCH")
    if not stamp:
        git = subprocess.run(
            ["git", "log", "-1", "--format=%ct"],
            cwd=ROOT,
            capture_output=True,
            text=True,
            stdin=subprocess.DEVNULL,
        )
        if git.returncode != 0:
            # In a container the checkout belongs to another user, and git refuses it
            # until it is marked safe.directory (the Linux CI jobs do that).
            sys.exit(f"git could not date the commit (or set SOURCE_DATE_EPOCH):\n{git.stderr}")
        stamp = git.stdout.strip()
    when = datetime.fromtimestamp(int(stamp), UTC)
    return when.strftime("%a, %d %b %Y %H:%M:%S +0000")


def debian_changelog(version: str, date: str) -> str:
    """The package's changelog: one entry for this version, pointing at its release notes."""
    return (
        f"{DEB_PACKAGE} ({version}) unstable; urgency=medium\n\n"
        f"  * IrisEcho {version}. Release notes:\n"
        f"    {DEB_HOMEPAGE}/releases/tag/v{version}\n\n"
        f" -- {DEB_MAINTAINER}  {date}\n"
    )


def add_docs(root: Path, version: str) -> None:
    """Man pages and the changelog, which Tauri's bundler cannot add compressed."""
    linux = ROOT / "desktop" / "linux"
    for page in ("irisecho.1", "irisecho-app.1"):
        gzip_to((linux / page).read_bytes(), root / "usr/share/man/man1" / f"{page}.gz")
    changelog = debian_changelog(version, release_date()).encode("utf-8")
    gzip_to(changelog, root / "usr/share/doc" / DEB_PACKAGE / "changelog.gz")


def refresh_manifest(root: Path) -> None:
    """md5sums and Installed-Size for the files as they are now (dpkg-deb keeps the old ones),
    and the usual modes: 0755 for folders and programs, 0644 for the rest, whatever the umask."""
    for p in root.rglob("*"):
        if "DEBIAN" not in p.relative_to(root).parts:
            p.chmod(0o755 if p.is_dir() or p.stat().st_mode & 0o111 else 0o644)
    files = sorted(p for p in root.rglob("*") if p.is_file() and "DEBIAN" not in p.parts)
    sums = "".join(
        f"{hashlib.md5(p.read_bytes()).hexdigest()}  {p.relative_to(root).as_posix()}\n"
        for p in files
    )
    (root / "DEBIAN" / "md5sums").write_text(sums, encoding="utf-8", newline="\n")
    control = root / "DEBIAN" / "control"
    kib = sum(-(-p.stat().st_size // 1024) for p in files)
    text = re.sub(r"(?m)^Installed-Size: .*$", f"Installed-Size: {kib}", control.read_text("utf-8"))
    control.write_text(text, encoding="utf-8", newline="\n")


def repack_deb(bundle: Path) -> Path:
    """Give Tauri's .deb its package name, maintainer, homepage, library versions,
    man pages and changelog."""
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
        add_docs(root, fields["Version"])
        refresh_manifest(root)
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
