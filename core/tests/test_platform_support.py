# SPDX-License-Identifier: AGPL-3.0-or-later
import pytest

from irisecho_core import cli
from irisecho_core.platform_support import support_tier


@pytest.mark.parametrize(
    ("system", "machine", "release", "tier"),
    [
        ("Windows", "AMD64", ("", ""), "supported"),
        ("Darwin", "arm64", ("", ""), "preview"),
        ("Darwin", "x86_64", ("", ""), "unsupported (Intel Mac)"),
        ("Linux", "x86_64", ("debian", "13"), "supported"),
        ("Linux", "x86_64", ("debian", "12"), "works, unsupported"),
        ("Linux", "x86_64", ("ubuntu", "24.04"), "works, unsupported"),
        ("Linux", "aarch64", ("debian", "13"), "works, unsupported"),
        ("Linux", "x86_64", ("", ""), "works, unsupported"),
        ("FreeBSD", "amd64", ("", ""), "unsupported"),
    ],
)
def test_support_tier(system, machine, release, tier):
    assert support_tier(system, machine, release) == tier


def test_linux_release_reads_os_release(tmp_path):
    from irisecho_core.platform_support import linux_release

    f = tmp_path / "os-release"
    f.write_text('PRETTY_NAME="Debian GNU/Linux 13 (trixie)"\nVERSION_ID="13"\nID=debian\n')
    assert linux_release(str(f)) == ("debian", "13")
    assert linux_release(str(tmp_path / "missing")) == ("", "")


def test_info_command(capsys):
    assert cli.main(["info"]) == 0
    out = capsys.readouterr().out
    assert "tier: " in out
