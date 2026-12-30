"""Pouchy 命令行入口。"""

from __future__ import annotations

import argparse
from collections.abc import Sequence

from pouchy import __version__

DESCRIPTION = (
    "Pouchy 仓鼠管家：常驻监控下载目录，把已经下载完成的文件按类型自动归档到分类子文件夹。"
)


def build_parser() -> argparse.ArgumentParser:
    """构造命令行参数解析器。"""
    parser = argparse.ArgumentParser(prog="pouchy", description=DESCRIPTION)
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """命令行主入口；目前只支持查看帮助与版本。"""
    parser = build_parser()
    parser.parse_args(argv)
    parser.print_help()
    return 0
