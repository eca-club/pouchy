"""Pouchy 命令行入口。"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path

from pouchy import __version__
from pouchy.config import ConfigError, load_config
from pouchy.locations import default_download_dir
from pouchy.organizer import (
    OrganizeResult,
    RootDirectoryError,
    TargetDirectoryError,
    organize_directory,
)

DESCRIPTION = "Pouchy 仓鼠管家：把下载目录根目录的文件按规则归档到目标文件夹。"


def build_parser() -> argparse.ArgumentParser:
    """构造命令行参数解析器。"""
    parser = argparse.ArgumentParser(prog="pouchy", description=DESCRIPTION)
    parser.add_argument(
        "path",
        nargs="?",
        type=Path,
        help="要整理的目录；省略时使用当前系统的默认下载目录",
    )
    parser.add_argument(
        "--config",
        type=Path,
        metavar="文件",
        help="配置文件路径；省略时读取用户配置目录下的 pouchy/config.toml（不存在则用默认值）",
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
            try:
                relative = record.destination.relative_to(result.root).as_posix()
            except ValueError:
                relative = str(record.destination)
            suffix = "（已覆盖同名文件）" if record.overwritten else ""
            lines.append(f"  {record.source.name} -> {relative}{suffix}")
    if result.skipped:
        lines.append("已跳过：")
        for skip in result.skipped:
            lines.append(f"  {skip.path.name}：{skip.reason}")
    return "\n".join(lines)


def main(argv: Sequence[str] | None = None) -> int:
    """命令行主入口：执行一次整理并输出摘要。"""
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        config = load_config(args.config)
    except ConfigError as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 2

    root = args.path if args.path is not None else default_download_dir()
    try:
        exists = root.exists()
        is_dir = root.is_dir() if exists else False
    except OSError as exc:
        print(f"错误：无法读取整理目录：{root}（{exc}）", file=sys.stderr)
        return 2
    if not exists:
        print(f"错误：整理目录不存在：{root}", file=sys.stderr)
        return 2
    if not is_dir:
        print(f"错误：整理路径不是目录：{root}", file=sys.stderr)
        return 2

    try:
        result = organize_directory(
            root, conflict_policy=config.conflict_policy, rules=config.effective_rules()
        )
    except (RootDirectoryError, TargetDirectoryError) as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 2
    print(format_summary(result))
    return 0
