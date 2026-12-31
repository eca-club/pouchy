"""解析 aria2 控制文件（同名 ``.aria2``）并判定下载是否完成。

格式来自 aria2 的 ``DefaultBtProgressInfoFile``（版本 1 使用网络字节序）：

- 版本：2 字节（``0x0000`` 为主机字节序，``0x0001`` 为网络字节序）
- 扩展：4 字节
- ``infoHashLength``：4 字节，随后是 ``infoHash`` 字节
- ``pieceLength``：4 字节
- ``totalLength``：8 字节
- ``uploadLength``：8 字节
- ``bitfieldLength``：4 字节，随后是 bitfield 字节
- 在途分片数量：4 字节，随后是若干分片记录

aria2 默认使用 ``--file-allocation=prealloc``，主文件在一开始就会预分配到总长度，
仅比较大小无法判断是否完成；必须同时检查 bitfield 的全部分片已置位且在途分片数量为 0。
bitfield 的位序与 aria2 ``BitfieldMan`` 一致：每个字节最高位对应该字节的第一个分片。

读取时按头部字段计算所需长度并限制上限，只读判定完成所需的前缀，不把整个控制文件
无界读入。任何不完整、损坏、超出上限或不支持的格式都抛出 :class:`Aria2ControlError`，
由调用方按保守策略继续等待。
"""

from __future__ import annotations

import io
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO

_VERSION_0 = b"\x00\x00"
_VERSION_1 = b"\x00\x01"
_MAX_INFO_HASH_LENGTH = 20
# 判定完成所需前缀（含 bitfield）的读取上限；超过即按无法解析保守处理。
MAX_CONTROL_BYTES = 4 * 1024 * 1024


class Aria2ControlError(ValueError):
    """aria2 控制文件不完整、损坏、超出读取上限或格式不受支持。"""


@dataclass(frozen=True)
class Aria2Control:
    """控制文件中用于完成判定的信息。"""

    total_length: int
    completed: bool


def _read_exact(stream: BinaryIO, size: int) -> bytes:
    data = stream.read(size) if size > 0 else b""
    if len(data) != size:
        raise Aria2ControlError("控制文件不完整")
    return data


def _all_pieces_set(bitfield: bytes, piece_count: int) -> bool:
    """按 aria2 的最高位优先位序检查全部分片是否已置位，忽略末字节多余位。"""
    full_bytes, remainder = divmod(piece_count, 8)
    if any(byte != 0xFF for byte in bitfield[:full_bytes]):
        return False
    if remainder:
        mask = (0xFF << (8 - remainder)) & 0xFF
        return (bitfield[full_bytes] & mask) == mask
    return True


def _parse_stream(stream: BinaryIO) -> Aria2Control:
    version = _read_exact(stream, 2)
    if version == _VERSION_1:
        byteorder = "big"
    elif version == _VERSION_0:
        # 版本 0 的整数按写入机器的主机字节序保存。
        byteorder = sys.byteorder
    else:
        raise Aria2ControlError(f"不支持的控制文件版本：{version.hex()}")
    _read_exact(stream, 4)  # extension
    info_hash_length = int.from_bytes(_read_exact(stream, 4), byteorder)
    if info_hash_length > _MAX_INFO_HASH_LENGTH:
        raise Aria2ControlError(f"无效的 infoHash 长度：{info_hash_length}")
    _read_exact(stream, info_hash_length)
    fixed = _read_exact(stream, 24)
    piece_length = int.from_bytes(fixed[0:4], byteorder)
    total_length = int.from_bytes(fixed[4:12], byteorder)
    bitfield_length = int.from_bytes(fixed[20:24], byteorder)
    if piece_length == 0:
        raise Aria2ControlError("分片长度不能为 0")
    if total_length == 0:
        raise Aria2ControlError("总长度为 0，无法确认下载完成")
    piece_count = (total_length + piece_length - 1) // piece_length
    expected_bitfield_length = (piece_count + 7) // 8
    if bitfield_length != expected_bitfield_length:
        raise Aria2ControlError(
            f"bitfield 长度不匹配：期望 {expected_bitfield_length}，实际 {bitfield_length}"
        )
    required = 2 + 4 + 4 + info_hash_length + 24 + bitfield_length + 4
    if required > MAX_CONTROL_BYTES:
        raise Aria2ControlError(f"控制文件所需读取长度 {required} 超过上限 {MAX_CONTROL_BYTES}")
    bitfield = _read_exact(stream, bitfield_length)
    in_flight_count = int.from_bytes(_read_exact(stream, 4), byteorder)
    completed = in_flight_count == 0 and _all_pieces_set(bitfield, piece_count)
    return Aria2Control(total_length=total_length, completed=completed)


def parse_control(data: bytes) -> Aria2Control:
    """从控制文件字节解析；无法可靠解析时抛出 :class:`Aria2ControlError`。"""
    return _parse_stream(io.BytesIO(data))


def read_control(path: Path) -> Aria2Control:
    """有界读取并解析控制文件；文件读取失败时抛出 ``OSError``。"""
    with open(path, "rb") as stream:
        return _parse_stream(stream)
