import io
import re
import sys

import pytest

from PiFinder.nixos_migration_wifi import _main, emit_keyfiles, sanitize_filename
from PiFinder.pios_wifi import WpaNetwork as Network


UUID_V4_RE = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$"
)


@pytest.mark.unit
class TestSanitizeFilename:
    def test_plain(self):
        assert sanitize_filename("APME") == "APME"

    def test_dot_preserved(self):
        assert sanitize_filename("hackerspace.gent") == "hackerspace.gent"

    def test_slash_replaced(self):
        assert sanitize_filename("a/b") == "a_b"

    def test_pathy_chars_replaced(self):
        assert sanitize_filename("../etc/passwd") == ".._etc_passwd"

    def test_empty_becomes_wifi(self):
        assert sanitize_filename("") == "wifi"

    def test_dot_becomes_wifi(self):
        assert sanitize_filename(".") == "wifi"

    def test_dotdot_becomes_wifi(self):
        assert sanitize_filename("..") == "wifi"


@pytest.mark.unit
class TestEmitKeyfiles:
    def test_writes_one_file_per_network(self, tmp_path):
        nets = [Network(b"a", "pw"), Network(b"b", None), Network(b"c", "pw3")]
        written = emit_keyfiles(nets, tmp_path)
        assert len(written) == 3
        assert {p.name for p in written} == {
            "a.nmconnection",
            "b.nmconnection",
            "c.nmconnection",
        }

    def test_file_mode_is_600(self, tmp_path):
        emit_keyfiles([Network(b"a", "pw")], tmp_path)
        mode = (tmp_path / "a.nmconnection").stat().st_mode & 0o777
        assert mode == 0o600

    def test_creates_output_dir(self, tmp_path):
        target = tmp_path / "nested" / "wifi"
        emit_keyfiles([Network(b"a", "pw")], target)
        assert (target / "a.nmconnection").exists()

    def test_collision_suffix(self, tmp_path):
        # Both names give the filename "a_b".
        nets = [Network(b"a/b", "pw"), Network(b"a;b", "pw")]
        written = emit_keyfiles(nets, tmp_path)
        names = sorted(p.name for p in written)
        assert names == ["a_b.nmconnection", "a_b_2.nmconnection"]

    def test_name_with_bytes_that_are_not_utf8(self, tmp_path):
        written = emit_keyfiles([Network(b"Caf\xe9/1", "pw")], tmp_path)
        assert [p.name for p in written] == ["Caf__1.nmconnection"]
        assert b"ssid=67;97;102;233;47;49;\n" in written[0].read_bytes()

    def test_each_file_gets_unique_uuid(self, tmp_path):
        nets = [Network(b"a", "pw"), Network(b"b", "pw")]
        emit_keyfiles(nets, tmp_path)
        u1 = (tmp_path / "a.nmconnection").read_text()
        u2 = (tmp_path / "b.nmconnection").read_text()
        uuid1 = re.search(r"^uuid=(.+)$", u1, re.MULTILINE).group(1)
        uuid2 = re.search(r"^uuid=(.+)$", u2, re.MULTILINE).group(1)
        assert uuid1 != uuid2
        assert UUID_V4_RE.match(uuid1)
        assert UUID_V4_RE.match(uuid2)

    def test_deterministic_with_injected_uuid(self, tmp_path):
        nets = [Network(b"a", "pw")]
        emit_keyfiles(nets, tmp_path, uuid_factory=lambda: "fixed-uuid-1234")
        body = (tmp_path / "a.nmconnection").read_text()
        assert "uuid=fixed-uuid-1234" in body

    def test_password_bytes_that_are_not_utf8(self, tmp_path):
        psk = b"pass\xe9word".decode("utf-8", "surrogateescape")
        written = emit_keyfiles([Network(b"a", psk)], tmp_path)
        assert b"psk=pass\xe9word\n" in written[0].read_bytes()

    def test_hidden_network(self, tmp_path):
        written = emit_keyfiles([Network(b"a", "pw", hidden=True)], tmp_path)
        assert "hidden=true\n" in written[0].read_text()

    def test_one_bad_network_does_not_stop_the_others(self, tmp_path):
        # A folder with the name of the first keyfile: that write fails.
        (tmp_path / "a.nmconnection").mkdir()
        written = emit_keyfiles([Network(b"a", "pw"), Network(b"b", "pw")], tmp_path)
        assert [p.name for p in written] == ["b.nmconnection"]


@pytest.mark.unit
class TestMain:
    CONF = (
        b"\xef\xbb\xbfcountry=BE\n"
        b'network={\n ssid="Caf\xe9 #1"\n psk="Sterren#2024;x\\y"\n scan_ssid=1\n'
        b" key_mgmt=WPA-PSK\n priority=5\n}\n"
    )

    def check(self, out):
        files = list(out.glob("*.nmconnection"))
        assert len(files) == 1
        body = files[0].read_bytes()
        assert b"ssid=67;97;102;233;32;35;49;\n" in body
        assert b"psk=Sterren#2024;x\\\\y\n" in body
        assert b"hidden=true\n" in body
        assert b"autoconnect-priority=5\n" in body
        assert b"pmf=1\n" in body

    def test_file(self, tmp_path):
        conf = tmp_path / "wpa_supplicant.conf"
        conf.write_bytes(self.CONF)
        out = tmp_path / "out"
        assert _main(["--wpa-conf", str(conf), "--out", str(out)]) == 0
        self.check(out)

    def test_stdin(self, tmp_path, monkeypatch):
        stdin = io.TextIOWrapper(io.BytesIO(self.CONF))
        monkeypatch.setattr(sys, "stdin", stdin)
        out = tmp_path / "out"
        assert _main(["--wpa-conf", "-", "--out", str(out)]) == 0
        self.check(out)

    def test_no_file(self, tmp_path):
        out = tmp_path / "out"
        assert _main(["--wpa-conf", str(tmp_path / "none"), "--out", str(out)]) == 0
        assert not out.exists()

    def test_no_network(self, tmp_path):
        conf = tmp_path / "wpa_supplicant.conf"
        conf.write_text("country=BE\n")
        out = tmp_path / "out"
        assert _main(["--wpa-conf", str(conf), "--out", str(out)]) == 0
        assert not out.exists()

    def test_network_outside_the_wifi_rules(self, tmp_path, capsys):
        conf = tmp_path / "wpa_supplicant.conf"
        conf.write_bytes(
            b'network={\n ssid="' + b"x" * 33 + b'"\n psk="password1"\n}\n'
            b'network={\n ssid="Home"\n psk="short"\n}\n'
        )
        out = tmp_path / "out"
        assert _main(["--wpa-conf", str(conf), "--out", str(out)]) == 0
        assert [p.name for p in out.iterdir()] == ["Home.nmconnection"]
        err = capsys.readouterr().err
        assert "33 bytes" in err
        assert "the password of the network Home" in err
