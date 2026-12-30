"""Pouchy 命令行入口。"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path

from pouchy import __version__
from pouchy.locations import default_download_dir
from pouchy.organizer import OrganizeResult, organize_directory

DESCRIPTION = "Pouchy 仓鼠管家：把下载目录根目录的文件按类型归档到分类子文件夹。"


def build_parser() -> argparse.ArgumentParser:
    """构造命令行参数解析器。"""
    parser = argparse.ArgumentParser(prog="pouchy", description=DESCRIPTION)
    parser.add_argument(
        "path",
        nargs="?",
        type=Path,
        help="要整理的目录；省略时使用当前系统的默认下载目录",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    return parser


def format_summary(result: OrganizeResult) -> str:
    """把整理结果格式化为可读摘要。"""
    lines = [
        f"整理目录：{result.root}",
        f"移动 {result.moved_count} 个文件，跳过 {result.skipped_count} 个文件",
    ]
    if result.moved:
        lines.append("已移动：")
        for record in result.moved:
            relative = record.destination.relative_to(result.root).as_posix()
            lines.append(f"  {record.source.name} -> {relative}")
    if result.skipped:
        lines.append("已跳过：")
        for skip in result.skipped:
            lines.append(f"  {skip.path.name}：{skip.reason}")
    return "\n".join(lines)


def main(argv: Sequence[str] | None = None) -> int:
    """命令行主入口：执行一次整理并输出摘要。"""
    parser = build_parser()
    args = parser.parse_args(argv)
    root = args.path if args.path is not None else default_download_dir()
    if not root.exists():
        print(f"错误：整理目录不存在：{root}", file=sys.stderr)
        return 2
    if not root.is_dir():
        print(f"错误：整理路径不是目录：{root}", file=sys.stderr)
        return 2

    result = organize_directory(root)
    print(format_summary(result))
    return 0
