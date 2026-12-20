"""SID-Wizard disk interchange tests."""

import pytest

from sidwizard_driver.d64 import build_d64_with_prg, write_d64_with_swm


@pytest.mark.parametrize("size", [1, 254, 255, 600, 22 * 254, 65536])
def test_directory_and_sector_chain(size):
    payload = bytes(i % 251 for i in range(size))
    image = build_d64_with_prg(payload, "demo.swm", "music", b"42")
    assert len(image) == 174848
    bam = image[0x16500:0x16600]
    assert bam[:3] == bytes([18, 1, 65])
    assert bam[144:164] == b"MUSIC" + bytes([160]) * 13 + b"42"
    entry = image[0x16600:0x16620]
    assert entry[2] == 0x82
    assert entry[5:21] == b"DEMO.SWM" + bytes([160]) * 8
    blocks = (size + 253) // 254
    assert int.from_bytes(entry[30:32], "little") == blocks
    track, sector = entry[3:5]
    recovered = bytearray()
    zones = [21] * 17 + [19] * 7 + [18] * 6 + [17] * 5
    for _ in range(blocks):
        assert 1 <= track <= 35 and track != 18
        assert sector < zones[track - 1]
        assert not bam[4 * track + 1 + sector // 8] & (1 << (sector % 8))
        start = 256 * (sum(zones[: track - 1]) + sector)
        track, sector = image[start : start + 2]
        recovered.extend(image[start + 2 : start + (256 if track else sector + 1)])
    assert track == 0
    assert recovered == payload


def test_swm_path(tmp_path):
    song = tmp_path / "demo.swm"
    song.write_bytes(b"song")
    disk = tmp_path / "disk.d64"
    assert write_d64_with_swm(str(disk), str(song)) == "DEMO.SWM"
    assert disk.read_bytes()[0x16605:0x1660D] == b"DEMO.SWM"


def test_invalid_disk_id():
    with pytest.raises(ValueError):
        build_d64_with_prg(b"x", "T", disk_id=b"X")


def test_rejects_empty_payload():
    with pytest.raises(ValueError, match="empty"):
        build_d64_with_prg(b"", "T")


def test_rejects_non_ascii_filename():
    with pytest.raises(ValueError, match="non-printable"):
        build_d64_with_prg(b"\x00\x80x", "café")  # 'é' is outside printable ASCII


def test_rejects_filename_too_long():
    with pytest.raises(ValueError, match="too long"):
        build_d64_with_prg(b"\x00\x80x", "A" * 17)
