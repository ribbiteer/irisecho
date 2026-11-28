# SPDX-License-Identifier: AGPL-3.0-or-later
"""Which support tier the current machine falls into (the README's platform table)."""

from __future__ import annotations

import platform
import sys
from dataclasses import dataclass


@dataclass(frozen=True)
class PlatformInfo:
    system: str
    machine: str
    python: str
    tier: str


# The Linux release the .deb is built and tested on (/etc/os-release ID and VERSION_ID).
SUPPORTED_LINUX = {("debian", "13")}


def linux_release(path: str = "/etc/os-release") -> tuple[str, str]:
    """(ID, VERSION_ID) of this Linux, e.g. ("debian", "13"); empty when unknown."""
    fields: dict[str, str] = {}
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                key, sep, value = line.strip().partition("=")
                if sep:
                    fields[key] = value.strip().strip("\"'")
    except OSError:
        pass
    return fields.get("ID", ""), fields.get("VERSION_ID", "")


def support_tier(system: str, machine: str, release: tuple[str, str] = ("", "")) -> str:
    machine = machine.lower()
    if system == "Windows":
        return "supported"
    if system == "Darwin":
        if machine in ("arm64", "aarch64"):
            return "preview"
        return "unsupported (Intel Mac)"
    if system == "Linux":
        if machine in ("x86_64", "amd64") and release in SUPPORTED_LINUX:
            return "supported"
        return "works, unsupported"
    return "unsupported"


def detect() -> PlatformInfo:
    system, machine = platform.system(), platform.machine()
    release = linux_release() if system == "Linux" else ("", "")
    return PlatformInfo(
        system=system,
        machine=machine,
        python=sys.version.split()[0],
        tier=support_tier(system, machine, release),
    )
