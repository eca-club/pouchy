"""aria2 控制文件总长度解析的单元测试。"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from pouchy.aria2 import Aria2ControlError, parse_total_length, read_total_length


def make_control(
    total_length: int,
    *,
    piece_length: int = 4,
    info_hash: bytes = b"",
    version: int = 1,
) -> bytes:
    byteorder = "big" if version == 1 else sys.byteorder
    bitfield_length = ((total_length + piece_length - 1) // piece_length + 7) // 8
    return b"".join(
        [
            version.to_bytes(2, "big"),
            (0).to_bytes(4, byteorder),
            len(info_hash).to_bytes(4, byteorder),
            info_hash,
            piece_length.to_bytes(4, byteorder),
            total_length.to_bytes(8, byteorder),
            (0).to_bytes(8, byteorder),
            bitfield_length.to_bytes(4, byteorder),
            bytes(bitfield_length),
            (0).to_bytes(4, byteorder),
        ]
    )


def test_parse_total_length_for_http_download() -> None:
    data = make_control(123456)
    assert parse_total_length(data) == 123456


def test_parse_total_length_supports_multiple_pieces() -> None:
    data = make_control(10_000, piece_length=1024)
    assert parse_total_length(data) == 10_000


def test_parse_total_length_supports_torrent_control_with_info_hash() -> None:
    info_hash = bytes(range(20))
    data = make_control(500, piece_length=16, info_hash=info_hash)
    assert parse_total_length(data) == 500


def test_parse_total_length_supports_version_0_host_byte_order() -> None:
    data = make_control(777, version=0)
    assert parse_total_length(data) == 777


def test_read_total_length_reads_control_file(tmp_path: Path) -> None:
    control = tmp_path / "movie.mkv.aria2"
    control.write_bytes(make_control(4096))
    assert read_total_length(control) == 4096


@pytest.mark.parametrize(
    ("data", "message"),
    [
        (b"", "过短"),
        (b"\x00\x01\x00", "过短"),
        (b"\x00\x09" + bytes(40), "版本"),
        (b"\x00\x01" + bytes(4) + (21).to_bytes(4, "big") + bytes(40), "infoHash"),
        (
            (0).to_bytes(2, "big") + bytes(4) + (0).to_bytes(4, "big") + bytes(10),
            "不完整",
        ),
    ],
)
def test_parse_total_length_rejects_invalid_header(data: bytes, message: str) -> None:
    with pytest.raises(Aria2ControlError, match=message):
        parse_total_length(data)


def _header(total_length: int = 100, *, piece_length: int = 10) -> list[bytes]:
    return [
        b"\x00\x01",
        bytes(4),
        (0).to_bytes(4, "big"),
        piece_length.to_bytes(4, "big"),
        total_length.to_bytes(8, "big"),
        (0).to_bytes(8, "big"),
    ]


def test_parse_total_length_rejects_zero_piece_length() -> None:
    data = b"".join([*_header(piece_length=0), (0).to_bytes(4, "big"), (0).to_bytes(4, "big")])
    with pytest.raises(Aria2ControlError, match="分片长度"):
        parse_total_length(data)


def test_parse_total_length_rejects_zero_total_length() -> None:
    bitfield_length = 0
    data = b"".join(
        [
            *_header(total_length=0),
            bitfield_length.to_bytes(4, "big"),
            (0).to_bytes(4, "big"),
        ]
    )
    with pytest.raises(Aria2ControlError, match="总长度"):
        parse_total_length(data)


def test_parse_total_length_rejects_bitfield_length_mismatch() -> None:
    data = b"".join([*_header(), (99).to_bytes(4, "big"), bytes(99), (0).to_bytes(4, "big")])
    with pytest.raises(Aria2ControlError, match="bitfield 长度不匹配"):
        parse_total_length(data)


def test_parse_total_length_rejects_truncated_bitfield_and_inflight_fields() -> None:
    data = b"".join([*_header(), (2).to_bytes(4, "big"), bytes(1)])
    with pytest.raises(Aria2ControlError, match="不完整"):
        parse_total_length(data)
    data = b"".join([*_header(), (2).to_bytes(4, "big"), bytes(2)])
    with pytest.raises(Aria2ControlError, match="不完整"):
        parse_total_length(data)


def test_read_total_length_propagates_os_error(tmp_path: Path) -> None:
    with pytest.raises(OSError):
        read_total_length(tmp_path / "missing.aria2")
