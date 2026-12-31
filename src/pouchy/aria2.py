"""解析 aria2 控制文件（同名 ``.aria2``）中记录的总长度。

格式来自 aria2 的 ``DefaultBtProgressInfoFile``（版本 1 使用网络字节序）：

- 版本：2 字节（``0x0000`` 为主机字节序，``0x0001`` 为网络字节序）
- 扩展：4 字节
- ``infoHashLength``：4 字节，随后是 ``infoHash`` 字节
- ``pieceLength``：4 字节
- ``totalLength``：8 字节（本模块读取的字段）
- ``uploadLength``：8 字节
- ``bitfieldLength``：4 字节，随后是 bitfield 字节
- 在途分片数量：4 字节，随后是若干分片记录

只读取并校验计算总长度所需的最小结构；任何不完整、损坏或不支持的格式都抛出
:class:`Aria2ControlError`，由调用方按保守策略继续等待。
"""

from __future__ import annotations

import sys
from pathlib import Path

_VERSION_0 = b"\x00\x00"
_VERSION_1 = b"\x00\x01"
_MAX_INFO_HASH_LENGTH = 20


class Aria2ControlError(ValueError):
    """aria2 控制文件不完整、损坏或格式不受支持。"""


def parse_total_length(data: bytes) -> int:
    """从控制文件内容解析下载总长度；无法可靠解析时抛出 :class:`Aria2ControlError`。"""
    if len(data) < 10:
        raise Aria2ControlError("控制文件过短")
    version = data[:2]
    if version == _VERSION_1:
        byteorder = "big"
    elif version == _VERSION_0:
        # 版本 0 的整数按写入机器的主机字节序保存。
        byteorder = sys.byteorder
    else:
        raise Aria2ControlError(f"不支持的控制文件版本：{version.hex()}")
    info_hash_length = int.from_bytes(data[6:10], byteorder)
    if info_hash_length > _MAX_INFO_HASH_LENGTH:
        raise Aria2ControlError(f"无效的 infoHash 长度：{info_hash_length}")
    offset = 10 + info_hash_length
    if len(data) < offset + 24:
        raise Aria2ControlError("控制文件不完整：缺少分片或长度字段")
    piece_length = int.from_bytes(data[offset : offset + 4], byteorder)
    total_length = int.from_bytes(data[offset + 4 : offset + 12], byteorder)
    bitfield_length = int.from_bytes(data[offset + 20 : offset + 24], byteorder)
    if piece_length == 0:
        raise Aria2ControlError("分片长度不能为 0")
    if total_length == 0:
        raise Aria2ControlError("总长度为 0，无法确认下载完成")
    expected_bitfield_length = ((total_length + piece_length - 1) // piece_length + 7) // 8
    if bitfield_length != expected_bitfield_length:
        raise Aria2ControlError(
            f"bitfield 长度不匹配：期望 {expected_bitfield_length}，实际 {bitfield_length}"
        )
    if len(data) < offset + 24 + bitfield_length + 4:
        raise Aria2ControlError("控制文件不完整：缺少 bitfield 或在途分片字段")
    return total_length


def read_total_length(path: Path) -> int:
    """读取并解析控制文件；文件读取失败时抛出 ``OSError``。"""
    return parse_total_length(Path(path).read_bytes())
