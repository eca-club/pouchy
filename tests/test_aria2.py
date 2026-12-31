"""aria2 控制文件解析与完成判定的单元测试。"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from pouchy.aria2 import (
    MAX_CONTROL_BYTES,
    Aria2Control,
    Aria2ControlError,
    parse_control,
    read_control,
)


def _bitfield_all_set(piece_count: int) -> bytes:
    bitfield_length = (piece_count + 7) // 8
    data = bytearray([0xFF] * bitfield_length)
    remainder = piece_count % 8
    if remainder:
        data[-1] = (0xFF << (8 - remainder)) & 0xFF
    return bytes(data)


def make_control(
    total_length: int,
    *,
    piece_length: int = 4,
    info_hash: bytes = b"",
    version: int = 1,
    bitfield: bytes | None = None,
    completed: bool = True,
    in_flight: int = 0,
) -> bytes:
    byteorder = "big" if version == 1 else sys.byteorder
    piece_count = (total_length + piece_length - 1) // piece_length
    bitfield_length = (piece_count + 7) // 8
    if bitfield is None:
        bitfield = _bitfield_all_set(piece_count) if completed else bytes(bitfield_length)
    assert len(bitfield) == bitfield_length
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
            bitfield,
            in_flight.to_bytes(4, byteorder),
        ]
    )


def test_parse_control_completed_when_all_pieces_set_and_no_in_flight() -> None:
    assert parse_control(make_control(100, piece_length=10)) == Aria2Control(100, True)


def test_parse_control_completed_ignores_unused_padding_bits_in_last_byte() -> None:
    # 10 个分片占 2 字节，末字节只有最高 2 位有效；样本的 padding 位为 0。
    data = make_control(100, piece_length=10, bitfield=b"\xff\xc0")
    assert parse_control(data) == Aria2Control(100, True)
    assert make_control(100, piece_length=10) == data


def test_parse_control_incomplete_when_any_piece_bit_is_unset() -> None:
    data = make_control(100, piece_length=10, bitfield=b"\xff\x80")
    assert parse_control(data) == Aria2Control(100, False)
    empty = make_control(10, piece_length=4, completed=False)
    assert parse_control(empty) == Aria2Control(10, False)


def test_parse_control_incomplete_when_in_flight_pieces_exist() -> None:
    data = make_control(10, piece_length=4, completed=True, in_flight=1)
    assert parse_control(data) == Aria2Control(10, False)
    many = make_control(10, piece_length=4, completed=True, in_flight=7)
    assert parse_control(many) == Aria2Control(10, False)


def test_parse_control_supports_multiple_pieces_and_torrent_info_hash() -> None:
    info_hash = bytes(range(20))
    data = make_control(500, piece_length=16, info_hash=info_hash)
    assert parse_control(data) == Aria2Control(500, True)


def test_parse_control_supports_version_0_host_byte_order() -> None:
    data = make_control(777, version=0)
    assert parse_control(data) == Aria2Control(777, True)


def test_read_control_reads_file_and_propagates_os_error(tmp_path: Path) -> None:
    control = tmp_path / "movie.mkv.aria2"
    control.write_bytes(make_control(4096, piece_length=1024))
    assert read_control(control) == Aria2Control(4096, True)
    with pytest.raises(OSError):
        read_control(tmp_path / "missing.aria2")


def test_read_control_reads_only_required_prefix(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    control = tmp_path / "movie.mkv.aria2"
    control.write_bytes(make_control(10, piece_length=4) + b"x" * 100_000)
    real_open = open
    reads: list[int] = []

    class _CountingFile:
        def __init__(self, handle: object) -> None:
            self._handle = handle

        def read(self, size: int = -1) -> bytes:
            reads.append(size)
            return self._handle.read(size)  # type: ignore[no-any-return,attr-defined]

        def __enter__(self) -> _CountingFile:
            return self

        def __exit__(self, *args: object) -> None:
            self._handle.close()  # type: ignore[attr-defined]

    def counting_open(file: object, mode: str = "r", *args: object, **kwargs: object) -> object:
        handle = real_open(file, mode, *args, **kwargs)  # type: ignore[call-overload]
        if Path(file) == control and "b" in mode:  # type: ignore[arg-type]
            return _CountingFile(handle)
        return handle

    monkeypatch.setattr("builtins.open", counting_open)
    assert read_control(control) == Aria2Control(10, True)
    # 所需前缀 = 版本 2 + 扩展 4 + infoHash 长度 4 + 固定字段 24 + bitfield 1 + 在途数量 4 = 39。
    assert all(size >= 0 for size in reads)
    assert sum(reads) == 39
    assert max(reads) <= 24


@pytest.mark.parametrize(
    ("data", "message"),
    [
        (b"", "不完整"),
        (b"\x00", "不完整"),
        (b"\x00\x09" + bytes(40), "版本"),
        (b"\x00\x01" + bytes(4) + (21).to_bytes(4, "big") + bytes(40), "infoHash"),
        (b"\x00\x01\x00\x00", "不完整"),
    ],
)
def test_parse_control_rejects_invalid_header(data: bytes, message: str) -> None:
    with pytest.raises(Aria2ControlError, match=message):
        parse_control(data)


def _header(total_length: int = 100, *, piece_length: int = 10, version: int = 1) -> list[bytes]:
    byteorder = "big" if version == 1 else sys.byteorder
    return [
        version.to_bytes(2, "big"),
        bytes(4),
        (0).to_bytes(4, byteorder),
        piece_length.to_bytes(4, byteorder),
        total_length.to_bytes(8, byteorder),
        (0).to_bytes(8, byteorder),
    ]


def test_parse_control_rejects_zero_piece_length() -> None:
    data = b"".join([*_header(piece_length=0), (0).to_bytes(4, "big"), (0).to_bytes(4, "big")])
    with pytest.raises(Aria2ControlError, match="分片长度"):
        parse_control(data)


def test_parse_control_rejects_zero_total_length() -> None:
    data = b"".join([*_header(total_length=0), (0).to_bytes(4, "big"), (0).to_bytes(4, "big")])
    with pytest.raises(Aria2ControlError, match="总长度"):
        parse_control(data)


def test_parse_control_rejects_bitfield_length_mismatch() -> None:
    data = b"".join([*_header(), (99).to_bytes(4, "big"), bytes(99), (0).to_bytes(4, "big")])
    with pytest.raises(Aria2ControlError, match="bitfield 长度不匹配"):
        parse_control(data)


def test_parse_control_rejects_truncated_bitfield_and_in_flight_fields() -> None:
    data = b"".join([*_header(), (2).to_bytes(4, "big"), bytes(1)])
    with pytest.raises(Aria2ControlError, match="不完整"):
        parse_control(data)
    data = b"".join([*_header(), (2).to_bytes(4, "big"), bytes(2)])
    with pytest.raises(Aria2ControlError, match="不完整"):
        parse_control(data)
    complete = make_control(100, piece_length=10)
    with pytest.raises(Aria2ControlError, match="不完整"):
        parse_control(complete[:-1])


def test_parse_control_rejects_declared_size_over_read_limit() -> None:
    # piece_length=1、total_length=MAX_CONTROL_BYTES*8 时 bitfield 需要 MAX_CONTROL_BYTES 字节，
    # 所需前缀超过上限；即使文件实际缺少全部 bitfield，也应在读取前按上限拒绝。
    bitfield_length = MAX_CONTROL_BYTES
    data = b"".join(
        [
            b"\x00\x01",
            bytes(4),
            (0).to_bytes(4, "big"),
            (1).to_bytes(4, "big"),
            (bitfield_length * 8).to_bytes(8, "big"),
            (0).to_bytes(8, "big"),
            bitfield_length.to_bytes(4, "big"),
        ]
    )
    with pytest.raises(Aria2ControlError, match="上限"):
        parse_control(data)
