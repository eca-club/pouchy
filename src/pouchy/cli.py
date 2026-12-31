"""Pouchy 命令行入口。"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path

from pouchy import __version__, logs
from pouchy.autostart import AutostartError, create_autostart
from pouchy.config import ConfigError, load_config
from pouchy.locations import default_download_dir
from pouchy.notify import NotificationDispatcher, notify_result
from pouchy.occupancy import logger as occupancy_logger
from pouchy.organizer import (
    OrganizeResult,
    RootDirectoryError,
    TargetDirectoryError,
    organize_directory,
)
from pouchy.watch import WatchError, watch_directory

DESCRIPTION = "Pouchy 仓鼠管家：把下载目录根目录的文件按规则归档到目标文件夹。"
COMMANDS_HELP = (
    "子命令：\n"
    "  watch      常驻监控下载目录，新文件完成后自动归档\n"
    "             用法：pouchy watch [目录] [--config 文件]\n"
    "  autostart  管理登录后的开机自启（默认关闭）\n"
    "             用法：pouchy autostart status|enable|disable\n"
    "  logs       查看最近的整理日志与日志文件位置\n"
    "             用法：pouchy logs [-n 条数] [--path]\n"
    "  gui        打开图形化配置编辑器（需要桌面环境与 tkinter）\n"
    "             用法：pouchy gui [--config 文件]"
)
CONFIG_HELP = "配置文件路径；省略时读取用户配置目录下的 pouchy/config.toml（不存在则用默认值）"
_OPTIONS_WITH_VALUE = ("--config",)


def build_parser() -> argparse.ArgumentParser:
    """构造单次整理的命令行参数解析器。"""
    parser = argparse.ArgumentParser(
        prog="pouchy",
        description=DESCRIPTION,
        epilog=COMMANDS_HELP,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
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
        help=CONFIG_HELP,
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    return parser


def build_watch_parser() -> argparse.ArgumentParser:
    """构造常驻监控子命令的参数解析器。"""
    parser = argparse.ArgumentParser(
        prog="pouchy watch",
        description=(
            "常驻监控下载目录：先整理根目录已有的已完成文件，之后新文件完成后自动归档。"
            "按 Ctrl+C 停止。"
        ),
    )
    parser.add_argument(
        "path",
        nargs="?",
        type=Path,
        help="要监控的目录；省略时使用当前系统的默认下载目录",
    )
    parser.add_argument(
        "--config",
        type=Path,
        metavar="文件",
        help=CONFIG_HELP,
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    return parser


def build_autostart_parser() -> argparse.ArgumentParser:
    """构造开机自启子命令的参数解析器。"""
    parser = argparse.ArgumentParser(
        prog="pouchy autostart",
        description="管理开机自启：登录系统后自动在后台启动常驻监控（pouchy watch）。默认关闭。",
    )
    parser.add_argument(
        "action",
        choices=("status", "enable", "disable"),
        help="status 查看状态；enable 开启；disable 关闭",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    return parser


def _positive_int(value: str) -> int:
    try:
        number = int(value)
    except ValueError:
        number = 0
    if number <= 0:
        raise argparse.ArgumentTypeError(f"必须是正整数：{value!r}")
    return number


def build_logs_parser() -> argparse.ArgumentParser:
    """构造 ``pouchy logs`` 的参数解析器。"""
    parser = argparse.ArgumentParser(
        prog="pouchy logs",
        description="查看最近的整理日志；日志只保存在本机，记录每次移动、跳过、失败与降级提示。",
    )
    parser.add_argument(
        "-n",
        "--lines",
        type=_positive_int,
        default=logs.DEFAULT_RECENT_LINES,
        metavar="条数",
        help=f"显示最近多少条日志（默认 {logs.DEFAULT_RECENT_LINES}）",
    )
    parser.add_argument("--path", action="store_true", help="只输出日志文件位置")
    return parser


def _run_logs(argv: Sequence[str]) -> int:
    args = build_logs_parser().parse_args(argv)
    log_path = logs.default_log_path()
    if args.path:
        print(log_path)
        return 0
    print(f"日志文件：{log_path}")
    entries = logs.read_recent(args.lines, path=log_path)
    if not entries:
        print("暂无日志。")
        return 0
    for entry in entries:
        print(logs.format_entry(entry))
    return 0


def build_gui_parser() -> argparse.ArgumentParser:
    """构造图形化配置编辑器子命令的参数解析器。"""
    parser = argparse.ArgumentParser(
        prog="pouchy gui",
        description=(
            "打开图形化配置编辑器：查看并修改分类规则、冲突策略等设置，保存前校验输入。"
            "需要桌面环境与 tkinter；配置文件不存在时从默认值开始，保存时创建。"
        ),
    )
    parser.add_argument(
        "--config",
        type=Path,
        metavar="文件",
        help=CONFIG_HELP,
    )
    return parser


def _run_gui(args: argparse.Namespace) -> int:
    from pouchy.gui import run_gui

    return run_gui(args.config)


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


def _record_result(result: OrganizeResult) -> None:
    """单次整理：把整理结果写入日志并同步发送通知。

    日志与通知都是附加能力：任何失败都静默跳过，不能中断整理。
    """
    try:
        logs.log_result(result)
    except Exception:
        pass  # 日志写入的意外失败不应影响整理与监控
    try:
        notify_result(result)
    except Exception:
        pass  # 通知的意外失败不应影响整理与监控
    for notice in result.notices:
        try:
            logs.log_notice(result.root, notice)
        except Exception:
            pass  # 降级提示日志写入失败不影响整理结果与退出码


def _first_positional_index(arguments: Sequence[str]) -> int | None:
    """返回第一个位置参数的下标；跳过选项与 ``--config`` 的取值。

    遇到 ``--`` 时返回 None：其后的词按路径处理，可用来传入名字恰好是子命令的目录。
    """
    index = 0
    while index < len(arguments):
        token = arguments[index]
        if token == "--":
            return None
        if token in _OPTIONS_WITH_VALUE:
            index += 2
            continue
        if token.startswith("-") and token != "-":
            index += 1
            continue
        return index
    return None


def _checked_directory_error(root: Path, *, label: str) -> str | None:
    """检查目录是否存在且为目录；返回中文错误信息，正常时返回 None。"""
    try:
        exists = root.exists()
        is_dir = root.is_dir() if exists else False
    except OSError as exc:
        return f"错误：无法读取{label}目录：{root}（{exc}）"
    if not exists:
        return f"错误：{label}目录不存在：{root}"
    if not is_dir:
        return f"错误：{label}路径不是目录：{root}"
    return None


def _run_watch(args: argparse.Namespace) -> int:
    try:
        config = load_config(args.config)
    except ConfigError as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 2

    root = args.path if args.path is not None else default_download_dir()
    error = _checked_directory_error(root, label="监控")
    if error is not None:
        print(error, file=sys.stderr)
        return 2

    def show_start() -> None:
        print(f"正在监控：{root}（按 Ctrl+C 停止）", flush=True)

    dispatcher = NotificationDispatcher()

    def show_result(result: OrganizeResult) -> None:
        print(format_summary(result), flush=True)
        try:
            logs.log_result(result)
        except Exception:
            pass  # 日志写入失败不中断监控
        try:
            dispatcher.submit(result)
        except Exception:
            pass  # 通知入队失败不中断监控

    def show_error(exc: Exception) -> None:
        print(f"错误：{exc}（将继续监控）", file=sys.stderr, flush=True)
        try:
            logs.log_failure(root, str(exc))
        except Exception:
            pass  # 错误日志写入失败不改变原有输出，也不中断监控

    def show_notice(notice: str) -> None:
        print(f"提示：{notice}", file=sys.stderr, flush=True)
        try:
            logs.log_notice(root, notice)
        except Exception:
            pass  # 降级提示日志写入失败不中断监控

    try:
        watch_directory(
            root,
            conflict_policy=config.conflict_policy,
            rules=config.effective_rules(),
            on_start=show_start,
            on_result=show_result,
            on_error=show_error,
            on_notice=show_notice,
        )
    except WatchError as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("已停止常驻监控。")
        return 0
    finally:
        dispatcher.close()
    return 0


def _run_autostart(args: argparse.Namespace) -> int:
    try:
        backend = create_autostart()
        if args.action == "status":
            state = backend.status()
            if state.enabled:
                print(f"开机自启：已开启（{state.location}）")
                if state.command is not None:
                    print(f"启动命令：{state.command}")
            else:
                print(f"开机自启：已关闭（{state.location}）")
            return 0
        if args.action == "enable":
            state = backend.enable()
            print(f"已开启开机自启（{state.location}）")
            if state.command is not None:
                print(f"启动命令：{state.command}")
            print("下次登录系统后将自动在后台运行 pouchy watch。")
            return 0
        state = backend.disable()
        print(f"已关闭开机自启（{state.location}）。")
        return 0
    except AutostartError as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 1


def main(argv: Sequence[str] | None = None) -> int:
    """命令行主入口：第一个位置参数是子命令名时分派子命令，否则执行一次整理。"""
    arguments = list(sys.argv[1:] if argv is None else argv)
    position = _first_positional_index(arguments)
    if position is not None and arguments[position] in ("watch", "autostart", "logs", "gui"):
        name = arguments[position]
        rest = arguments[:position] + arguments[position + 1 :]
        if name == "watch":
            return _run_watch(build_watch_parser().parse_args(rest))
        if name == "logs":
            return _run_logs(rest)
        if name == "gui":
            return _run_gui(build_gui_parser().parse_args(rest))
        return _run_autostart(build_autostart_parser().parse_args(rest))

    args = build_parser().parse_args(arguments)
    try:
        config = load_config(args.config)
    except ConfigError as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 2

    root = args.path if args.path is not None else default_download_dir()
    error = _checked_directory_error(root, label="整理")
    if error is not None:
        print(error, file=sys.stderr)
        return 2

    try:
        result = organize_directory(
            root, conflict_policy=config.conflict_policy, rules=config.effective_rules()
        )
    except (RootDirectoryError, TargetDirectoryError) as exc:
        print(f"错误：{exc}", file=sys.stderr)
        try:
            logs.log_failure(root, str(exc))
        except Exception:
            pass  # 错误日志写入失败不改变原有错误输出与退出码
        return 2
    print(format_summary(result))
    _record_result(result)
    for notice in result.notices:
        occupancy_logger.warning(notice)
        print(f"提示：{notice}", file=sys.stderr)
    return 0
