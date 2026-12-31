"""识别 Windows、Linux、macOS 的默认下载目录。"""

from __future__ import annotations

import os
import re
import sys
from collections.abc import Callable, Mapping
from pathlib import Path, PurePosixPath, PureWindowsPath

_WINDOWS_USER_SHELL_FOLDERS = (
    r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders"
)
_WINDOWS_DOWNLOADS_GUID = "{374DE290-123F-4565-9164-39C4925E467B}"


def default_download_dir(
    *,
    system: str | None = None,
    home: Path | None = None,
    env: Mapping[str, str] | None = None,
    read_windows_registry: Callable[[], str | None] | None = None,
) -> Path:
    """返回当前系统的默认下载目录。

    参数可注入，便于在三平台测试中用模拟路径验证；默认使用当前进程的平台、主目录与环境变量。
    """
    system = sys.platform if system is None else system
    home = Path.home() if home is None else Path(home)
    env = os.environ if env is None else env

    if system.startswith("win"):
        return _windows_download_dir(home, env, read_windows_registry)
    if system == "darwin":
        return home / "Downloads"
    return _xdg_download_dir(home, env)


def _windows_download_dir(
    home: Path,
    env: Mapping[str, str],
    read_registry: Callable[[], str | None] | None,
) -> Path:
    reader = read_registry or _read_windows_download_folder
    raw = reader()
    if raw:
        expanded = _expand_windows_percent_vars(raw.strip(), env)
        if expanded and "%" not in expanded and _is_windows_absolute_path(expanded):
            return Path(expanded)
    return home / "Downloads"


def _is_windows_absolute_path(value: str) -> bool:
    """按 Windows 语义判断绝对路径，不受测试所在主机平台影响。"""
    return PureWindowsPath(value).is_absolute()


def _expand_windows_percent_vars(value: str, env: Mapping[str, str]) -> str:
    """按不区分大小写的方式展开 Windows 注册表值里的 ``%VAR%``。"""
    folded = {key.upper(): item for key, item in env.items()}

    def replace(match: re.Match[str]) -> str:
        name = match.group(1)
        return folded.get(name.upper(), match.group(0))

    return re.sub(r"%([^%]+)%", replace, value)


def _read_windows_download_folder() -> str | None:
    try:
        import winreg
    except ImportError:
        return None

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _WINDOWS_USER_SHELL_FOLDERS) as key:
            value, _ = winreg.QueryValueEx(key, _WINDOWS_DOWNLOADS_GUID)
    except OSError:
        return None
    return value if isinstance(value, str) else None


def _xdg_download_dir(home: Path, env: Mapping[str, str]) -> Path:
    config_home = env.get("XDG_CONFIG_HOME")
    config_dir = _absolute_env_path(config_home) or home / ".config"
    value = _read_xdg_download_value(config_dir / "user-dirs.dirs")
    if value:
        expanded = value.replace("$HOME", str(home))
        candidate = Path(expanded)
        # 相对路径会跟随进程工作目录解析，只接受展开后的绝对路径（含 POSIX 语义）；
        # XDG 约定 XDG_DOWNLOAD_DIR="$HOME/" 表示不启用下载目录；不能把家目录当下载目录整理。
        is_absolute = candidate.is_absolute() or PurePosixPath(expanded).is_absolute()
        if expanded and is_absolute and not _same_path(candidate, home):
            return candidate
    return home / "Downloads"


def _absolute_env_path(value: str | None) -> Path | None:
    """XDG 规范要求 XDG_CONFIG_HOME 是绝对路径；相对路径视为无效。"""
    if not value:
        return None
    path = Path(value)
    if path.is_absolute():
        return path
    return None


def _same_path(left: Path, right: Path) -> bool:
    left_key = os.path.normcase(os.path.normpath(str(left)))
    right_key = os.path.normcase(os.path.normpath(str(right)))
    return left_key == right_key


def _read_xdg_download_value(path: Path) -> str | None:
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError):
        return None

    for line in lines:
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        key, separator, value = stripped.partition("=")
        if not separator or key.strip() != "XDG_DOWNLOAD_DIR":
            continue
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        return value or None
    return None
