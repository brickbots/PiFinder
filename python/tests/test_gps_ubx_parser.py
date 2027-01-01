import asyncio
import struct

import pytest

from PiFinder.gps_ubx_parser import UBXParser


def make_svinfo_channel(chn, svid, flags, quality, cno, elev, azim, prres=0):
    """Build one 12-byte UBX-NAV-SVINFO repeated block."""
    return struct.pack("<BBBBBbhi", chn, svid, flags, quality, cno, elev, azim, prres)


def make_svinfo_payload(channels):
    header = struct.pack("<IBBH", 1000, len(channels), 0, 0)
    return header + b"".join(make_svinfo_channel(*ch) for ch in channels)


@pytest.fixture
def parser():
    return UBXParser.__new__(UBXParser)


@pytest.mark.unit
def test_svinfo_field_alignment(parser):
    # chn, svid, flags (bit0 = used in fix), quality, cno, elev, azim
    payload = make_svinfo_payload(
        [
            (4, 17, 0x0D, 4, 27, 45, 180),
            (2, 13, 0x1C, 4, 15, -5, 300),
        ]
    )
    result = parser._parse_nav_svinfo(payload)

    assert result["class"] == "NAV-SVINFO"
    assert result["nSat"] == 2
    assert result["uSat"] == 1

    sat13, sat17 = result["satellites"]
    assert sat17["id"] == 17
    assert sat17["signal"] == 27
    assert sat17["elevation"] == 45
    assert sat17["azimuth"] == 180
    assert sat17["used"] is True

    assert sat13["id"] == 13
    assert sat13["signal"] == 15
    assert sat13["elevation"] == -5
    assert sat13["used"] is False


@pytest.mark.unit
def test_svinfo_seen_needs_acquired_signal(parser):
    # Search candidates (quality 1, estimated cno) and idle channels must
    # not inflate the seen count, but satellites being acquired (quality
    # 2-3) must count so the display climbs instead of flapping to zero
    # during marginal re-acquisition.
    payload = make_svinfo_payload(
        [
            (0, 14, 0x0D, 4, 26, 30, 90),  # code locked, used
            (7, 25, 0x00, 2, 9, 0, 0),  # signal acquired: seen
            (3, 30, 0x00, 1, 12, 0, 0),  # search candidate: not seen
            (11, 120, 0x10, 1, 0, 0, 0),  # idle SBAS channel: not seen
        ]
    )
    result = parser._parse_nav_svinfo(payload)

    assert result["nSat"] == 2
    assert result["uSat"] == 1
    assert [s["id"] for s in result["satellites"]] == [14, 25]


@pytest.mark.unit
def test_svinfo_used_count_never_exceeds_seen_count(parser):
    # svUsed set on a channel below code lock is not physically meaningful,
    # but it must not be able to push uSat above nSat if a receiver reports it.
    payload = make_svinfo_payload(
        [
            (0, 14, 0x0D, 4, 26, 30, 90),
            (7, 25, 0x01, 2, 9, 0, 0),
        ]
    )
    result = parser._parse_nav_svinfo(payload)

    assert result["nSat"] == 1
    assert result["uSat"] == 1


@pytest.mark.unit
def test_svinfo_too_short(parser):
    assert "error" in parser._parse_nav_svinfo(b"\x00" * 4)


def make_nav_sat_block(gnss_id, sv_id, cno, elev, azim, flags):
    return struct.pack("<BBBbhhI", gnss_id, sv_id, cno, elev, azim, 0, flags)


def make_nav_sat_payload(svs):
    header = struct.pack("<IBBH", 1000, 1, len(svs), 0)
    return header + b"".join(make_nav_sat_block(*sv) for sv in svs)


@pytest.mark.unit
def test_nav_sat_used_from_svused_bit(parser):
    # flags bits 0-2 = quality indicator, bit 3 = svUsed
    payload = make_nav_sat_payload(
        [
            (0, 17, 27, 45, 180, 0x0C),  # quality 4, used
            (0, 13, 15, -5, 300, 0x04),  # quality 4, tracked but not used
            (0, 25, 9, 0, 0, 0x01),  # search candidate: not seen
            (6, 3, 0, 0, 0, 0x01),  # searching, no signal: not seen
        ]
    )
    result = parser._parse_nav_sat(payload)

    assert result["nSat"] == 2
    sat17, sat13 = result["satellites"]
    assert (sat17["id"], sat17["used"], sat17["quality"]) == (17, True, 4)
    assert (sat13["id"], sat13["used"], sat13["elevation"]) == (13, False, -5)


# --- Markers -----------------------------------------------------------------
# A frame that arrives but cannot be decoded yields a marker rather than being
# dropped, so "we can't read this" stays distinguishable from "nothing is
# arriving". See docs/adr/0032-ubx-parser-yields-undecodable-frames.md.


@pytest.fixture
def registered_parser():
    """A parser with its message_parsers table populated, unlike the bare
    __new__ fixture above -- _parse_ubx dispatches through that table."""
    return UBXParser(log_queue=None)


class FakeReader:
    """Hands out canned chunks, then EOF to end parse_messages' read loop."""

    def __init__(self, *chunks):
        self.chunks = list(chunks)

    async def read(self, _n):
        return self.chunks.pop(0) if self.chunks else b""


def make_frame(msg_class, msg_id, payload=b"", corrupt=False):
    body = bytes([msg_class, msg_id]) + len(payload).to_bytes(2, "little") + payload
    ck_a = ck_b = 0
    for b in body:
        ck_a = (ck_a + b) & 0xFF
        ck_b = (ck_b + ck_a) & 0xFF
    if corrupt:
        ck_b ^= 0xFF
    return b"\xb5\x62" + body + bytes([ck_a, ck_b])


def drain(parser):
    async def collect():
        return [msg async for msg in parser.parse_messages()]

    return asyncio.run(collect())


@pytest.mark.unit
def test_unregistered_class_id_yields_a_named_marker(registered_parser):
    # 0x01/0x35 is NAV-SAT, which is registered; 0x01/0x22 is not.
    result = registered_parser._parse_ubx(make_frame(0x01, 0x22, b"\x00" * 8))

    assert result == {"class": "?0122"}


@pytest.mark.unit
def test_marker_passes_the_class_guard(registered_parser):
    """The marker must survive parse_messages' `if "class" in parsed` guard --
    that guard is what used to drop undecodable frames."""
    registered_parser.reader = FakeReader(make_frame(0x0A, 0x04, b"\x00" * 4))

    assert [msg["class"] for msg in drain(registered_parser)] == ["?0A04"]


@pytest.mark.unit
def test_checksum_mismatch_yields_a_marker(registered_parser):
    registered_parser.reader = FakeReader(
        make_frame(0x01, 0x04, b"\x00" * 18, corrupt=True)
    )

    assert [msg["class"] for msg in drain(registered_parser)] == ["?CKSUM"]


@pytest.mark.unit
def test_decodable_frame_still_yields_its_message(registered_parser):
    """Guard against the markers swallowing the normal path."""
    registered_parser.reader = FakeReader(make_frame(0x01, 0x61, b"\x00" * 4))

    assert [msg["class"] for msg in drain(registered_parser)] == ["NAV-EOE"]


def make_nav_pvt_payload(t_acc_ns, nano_ns, lon_e7, lat_e7):
    """Build a 92-byte UBX-NAV-PVT payload with the u-blox field offsets."""
    payload = bytearray(92)
    struct.pack_into("<IHBBBBBB", payload, 0, 1000, 2026, 12, 9, 21, 30, 45, 0x07)
    struct.pack_into("<Ii", payload, 12, t_acc_ns, nano_ns)
    struct.pack_into("<BBBB", payload, 20, 3, 0x01, 0, 11)
    struct.pack_into("<iiiiII", payload, 24, lon_e7, lat_e7, 120500, 75250, 3500, 5200)
    struct.pack_into("<H", payload, 76, 145)
    return bytes(payload)


@pytest.mark.unit
def test_nav_pvt_field_offsets(parser):
    # tAcc (U4) is at offset 12 and nano (I4) at 16. Before the fix the
    # parser read both from offset 24, which holds the longitude.
    payload = make_nav_pvt_payload(
        t_acc_ns=25, nano_ns=-123456, lon_e7=43512345, lat_e7=508765432
    )
    result = parser._parse_nav_pvt(payload)

    assert result["class"] == "NAV-PVT"
    assert (result["UTCyear"], result["UTCmonth"], result["UTCday"]) == (2026, 12, 9)
    assert (result["UTChour"], result["UTCminute"], result["UTCseconds"]) == (
        21,
        30,
        45,
    )
    assert result["tAcc"] == pytest.approx(25e-9)
    assert result["UTCnano"] == pytest.approx(-123456e-9)
    assert result["mode"] == 3
    assert result["numSV"] == 11
    assert result["lon"] == pytest.approx(4.3512345)
    assert result["lat"] == pytest.approx(50.8765432)
    assert result["altHAE"] == pytest.approx(120.5)
    assert result["hMSL"] == pytest.approx(75.25)
    assert result["hAcc"] == pytest.approx(3.5)
    assert result["vAcc"] == pytest.approx(5.2)
    assert result["pDOP"] == pytest.approx(1.45)


class BacklogReader:
    """A stream with unread bytes: one read returns at most the asked size."""

    def __init__(self, data):
        self.data = data
        self.reads = 0

    async def read(self, n):
        self.reads += 1
        chunk, self.data = self.data[:n], self.data[n:]
        return chunk


def backlog_of(size):
    frame = make_frame(0x01, 0x61, b"\x00" * 4)
    return frame * (size // len(frame))


@pytest.mark.unit
def test_one_read_takes_a_full_second_of_the_fastest_receiver(registered_parser):
    """11.5 KB is one second at 115200 baud. One read per READ_INTERVAL must
    take it, or the socket buffers fill and gpsd closes the connection."""
    reader = BacklogReader(backlog_of(11_500))
    registered_parser.reader = reader

    events = drain(registered_parser)

    assert len(events) == 11_500 // 12
    assert reader.reads == 2  # the data, then the end of the stream
