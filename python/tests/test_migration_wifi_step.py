"""The WiFi step of nixos_migration.sh, with a WiFi file that only root can read.

The test takes the step out of the script and runs it in bash. A stand-in
for sudo gives the root view of the file. The file itself has mode 000, so a
read without sudo fails with "Permission denied".
"""

import os
import stat
import subprocess
import sys
from pathlib import Path

import pytest

PYTHON_ROOT = Path(__file__).parents[1]
SCRIPT = PYTHON_ROOT / "scripts" / "nixos_migration.sh"
PIOS_WPA_CONF = "/etc/wpa_supplicant/wpa_supplicant.conf"
STEP_START = 'WIFI_STAGED_DIR="${INITRAMFS_DIR}/wifi-staged"'

WPA_CONF_TEXT = """\
ctrl_interface=DIR=/var/run/wpa_supplicant GROUP=netdev
update_config=1
country=BE

network={
\tssid="Observatory"
\tpsk="clear-skies-2024"
\tkey_mgmt=WPA-PSK
}
"""

# "Observatory" as NetworkManager writes the bytes of a name.
SSID_LINE = "ssid=79;98;115;101;114;118;97;116;111;114;121;"

FAKE_SUDO = """\
#!/bin/sh
# Stand-in for sudo. root can read the WiFi file, so "cat" and "test" on it
# use the copy that only this script knows.
echo "$*" >> "$SUDO_LOG"
[ -n "${SUDO_FAILS:-}" ] && exit 1
if [ "$2" = "$WPA_CONF_PATH" ] || [ "$3" = "$WPA_CONF_PATH" ]; then
    [ -e "$ROOT_VIEW" ] || exit 1
    [ "$1" = cat ] && exec cat "$ROOT_VIEW"
    [ "$1" = test ] && exec test "$2" "$ROOT_VIEW"
fi
echo "sudo stand-in: no rule for: $*" >&2
exit 97
"""


def _wifi_step() -> str:
    """The lines of the script from the WiFi folder name to the end of its 'if'."""
    lines = SCRIPT.read_text().splitlines()
    assert (
        lines.count(STEP_START) == 1
    ), "the start of the WiFi step is not in the script"
    start = lines.index(STEP_START)
    end = lines.index("fi", start)
    step = "\n".join(lines[start : end + 1])
    assert step.count(PIOS_WPA_CONF) == 1, "the WiFi step does not name the Pi OS file"
    return step


def _shell_options() -> str:
    """The 'set' line of the script, so the step runs with the same options."""
    options = [
        line for line in SCRIPT.read_text().splitlines() if line.startswith("set -")
    ]
    assert len(options) == 1
    return options[0]


class Card:
    """A folder with the WiFi file of a card and the tools that the step calls."""

    def __init__(self, tmp_path: Path):
        self.wpa_conf = tmp_path / "etc" / "wpa_supplicant.conf"
        self.root_view = tmp_path / "root-view.conf"
        self.sudo_log = tmp_path / "sudo.log"
        self.initramfs = tmp_path / "initramfs"
        self.staged = self.initramfs / "wifi-staged"
        self.bin = tmp_path / "bin"
        self.wpa_conf.parent.mkdir()
        self.initramfs.mkdir()
        self.bin.mkdir()
        self.sudo_log.touch()
        self._tool("sudo", FAKE_SUDO)
        self._tool("python3", f'#!/bin/sh\nexec "{sys.executable}" "$@"\n')

    def _tool(self, name: str, text: str) -> None:
        tool = self.bin / name
        tool.write_text(text)
        tool.chmod(tool.stat().st_mode | stat.S_IXUSR)

    def root_only_file(self, data: bytes) -> None:
        self.root_view.write_bytes(data)
        self.wpa_conf.write_bytes(data)
        self.wpa_conf.chmod(0)

    def run_step(self, sudo_fails: bool = False) -> subprocess.CompletedProcess:
        step = _wifi_step().replace(PIOS_WPA_CONF, str(self.wpa_conf))
        script = "\n".join(
            [
                _shell_options(),
                f'INITRAMFS_DIR="{self.initramfs}"',
                f'SCRIPT_DIR="{SCRIPT.parent}"',
                step,
                "echo step-done",
            ]
        )
        env = {
            "PATH": f"{self.bin}:{os.environ['PATH']}",
            "SUDO_LOG": str(self.sudo_log),
            "ROOT_VIEW": str(self.root_view),
            "WPA_CONF_PATH": str(self.wpa_conf),
        }
        if sudo_fails:
            env["SUDO_FAILS"] = "1"
        return subprocess.run(
            ["bash", "-c", script], env=env, capture_output=True, text=True, timeout=60
        )

    def sudo_calls(self) -> list:
        return self.sudo_log.read_text().splitlines()

    def keyfiles(self) -> list:
        if not self.staged.is_dir():
            return []
        return sorted(self.staged.glob("*.nmconnection"))


@pytest.fixture
def card(tmp_path):
    if os.geteuid() == 0:
        pytest.skip("root can read a file of mode 000")
    return Card(tmp_path)


@pytest.mark.unit
class TestWifiStepWithRootOnlyFile:
    def test_this_user_cannot_read_the_file(self, card):
        card.root_only_file(WPA_CONF_TEXT.encode())
        with pytest.raises(PermissionError):
            card.wpa_conf.read_bytes()

    def test_keyfile_of_the_network(self, card):
        card.root_only_file(WPA_CONF_TEXT.encode())
        result = card.run_step()
        assert result.returncode == 0, result.stderr
        assert "step-done" in result.stdout
        assert "Permission denied" not in result.stderr
        assert "WARNING" not in result.stdout
        keyfiles = card.keyfiles()
        assert len(keyfiles) == 1
        text = keyfiles[0].read_text()
        assert SSID_LINE in text
        assert "psk=clear-skies-2024" in text

    def test_each_read_is_through_sudo(self, card):
        card.root_only_file(WPA_CONF_TEXT.encode())
        card.run_step()
        assert card.sudo_calls() == [
            f"test -f {card.wpa_conf}",
            f"cat {card.wpa_conf}",
        ]

    def test_name_that_is_not_utf8(self, card):
        data = WPA_CONF_TEXT.encode().replace(b"Observatory", b"Caf\xe9")
        card.root_only_file(data)
        result = card.run_step()
        assert result.returncode == 0, result.stderr
        assert "WARNING" not in result.stdout
        keyfiles = card.keyfiles()
        assert len(keyfiles) == 1
        assert "ssid=67;97;102;233;" in keyfiles[0].read_text()


@pytest.mark.unit
class TestWifiStepDoesNotStopTheMigration:
    def test_sudo_fails(self, card):
        card.root_only_file(WPA_CONF_TEXT.encode())
        result = card.run_step(sudo_fails=True)
        assert result.returncode == 0, result.stderr
        assert "step-done" in result.stdout
        assert card.keyfiles() == []

    def test_read_fails_after_the_file_check(self, card):
        card.root_only_file(WPA_CONF_TEXT.encode())
        sudo = card.bin / "sudo"
        sudo.write_text(
            FAKE_SUDO.replace(
                '[ "$1" = cat ] && exec cat "$ROOT_VIEW"', '[ "$1" = cat ] && exit 1'
            )
        )
        result = card.run_step()
        assert result.returncode == 0, result.stderr
        assert "WARNING: WiFi keyfile generation failed" in result.stdout
        assert "step-done" in result.stdout
        assert not card.staged.exists()

    def test_converter_fails(self, card):
        card.root_only_file(WPA_CONF_TEXT.encode())
        (card.bin / "python3").write_text("#!/bin/sh\ncat > /dev/null\nexit 1\n")
        result = card.run_step()
        assert result.returncode == 0, result.stderr
        assert "WARNING: WiFi keyfile generation failed" in result.stdout
        assert "step-done" in result.stdout
        assert not card.staged.exists()

    def test_no_wifi_file(self, card):
        result = card.run_step()
        assert result.returncode == 0, result.stderr
        assert "step-done" in result.stdout
        assert card.sudo_calls() == [f"test -f {card.wpa_conf}"]
        assert not card.staged.exists()
