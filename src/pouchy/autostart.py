"""开机自启：登记、查询与移除登录系统后自动运行的常驻监控。

各平台分别使用其原生的用户级登录自启机制：

- Windows：当前用户注册表 ``HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\Run``
- Linux：XDG Autostart 桌面项 ``$XDG_CONFIG_HOME/autostart/pouchy.desktop``
- macOS：用户 LaunchAgent ``~/Library/LaunchAgents/com.pouchy.autostart.plist``

登记的命令都是 ``<当前解释器> -m pouchy watch``，登录后自动进入常驻模式并开始监控。
默认不登记任何自启项；重复开启会覆盖同一登记项，不会产生重复条目。
"""

from __future__ import annotations

import os
import plistlib
import shlex
import subprocess
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

WINDOWS_RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
WINDOWS_VALUE_NAME = "Pouchy"
LINUX_DESKTOP_FILENAME = "pouchy.desktop"
MACOS_LAUNCH_AGENT_LABEL = "com.pouchy.autostart"
MACOS_LAUNCH_AGENT_FILENAME = f"{MACOS_LAUNCH_AGENT_LABEL}.plist"
WATCH_ARGUMENTS = ("-m", "pouchy", "watch")

_DESKTOP_EXEC_RESERVED = frozenset(" \t\n\r\"'\\><~|&;$*?#()`")
_DESKTOP_EXEC_ESCAPES = {
    '"': '\\"',
    "`": "\\`",
    "$": "\\$",
    "\\": "\\\\",
}
_KEY_FILE_ESCAPES = {
    "\\": "\\\\",
    "\n": "\\n",
    "\r": "\\r",
    "\t": "\\t",
}


class AutostartError(Exception):
    """开机自启项无法读取、写入或移除。"""


@dataclass(frozen=True)
class AutostartState:
    """开机自启项的当前状态；``command`` 是登记或读到的启动命令（若有）。"""

    enabled: bool
    location: str
    command: str | None = None


class AutostartBackend(Protocol):
    """一个平台的开机自启实现。"""

    def status(self) -> AutostartState: ...

    def enable(self) -> AutostartState: ...

    def disable(self) -> AutostartState: ...


class _Registry(Protocol):
    """Windows Run 注册表项的读写接口；测试可注入替身。"""

    def get(self, name: str) -> str | None: ...

    def set(self, name: str, value: str) -> None: ...

    def delete(self, name: str) -> None: ...


class _WinregRegistry:
    """当前用户 Run 注册表项的薄封装；只在真正访问 Windows 注册表时才导入 winreg。"""

    def __init__(self, key_path: str = WINDOWS_RUN_KEY) -> None:
        self._key_path = key_path

    def get(self, name: str) -> str | None:
        import winreg

        try:
            with winreg.OpenKey(
                winreg.HKEY_CURRENT_USER, self._key_path, 0, winreg.KEY_QUERY_VALUE
            ) as key:
                value, _ = winreg.QueryValueEx(key, name)
        except FileNotFoundError:
            return None
        return value if isinstance(value, str) else None

    def set(self, name: str, value: str) -> None:
        import winreg

        with winreg.CreateKeyEx(
            winreg.HKEY_CURRENT_USER, self._key_path, 0, winreg.KEY_SET_VALUE
        ) as key:
            winreg.SetValueEx(key, name, 0, winreg.REG_SZ, value)

    def delete(self, name: str) -> None:
        import winreg

        try:
            with winreg.OpenKey(
                winreg.HKEY_CURRENT_USER, self._key_path, 0, winreg.KEY_SET_VALUE
            ) as key:
                winreg.DeleteValue(key, name)
        except FileNotFoundError:
            return


class WindowsAutostart:
    """Windows：在当前用户 Run 注册表项下维护名为 ``Pouchy`` 的字符串值。"""

    def __init__(
        self,
        command: str,
        *,
        registry: _Registry | None = None,
        key_path: str = WINDOWS_RUN_KEY,
        value_name: str = WINDOWS_VALUE_NAME,
    ) -> None:
        self._command = command
        self._registry = registry if registry is not None else _WinregRegistry(key_path)
        self._value_name = value_name
        self.location = f"HKCU\\{key_path}\\{value_name}"

    def status(self) -> AutostartState:
        try:
            value = self._registry.get(self._value_name)
        except OSError as exc:
            raise AutostartError(
                f"无法读取开机自启项 {self.location}：{exc}；请确认当前用户有权限读取该注册表项"
            ) from exc
        return AutostartState(enabled=value is not None, location=self.location, command=value)

    def enable(self) -> AutostartState:
        try:
            self._registry.set(self._value_name, self._command)
        except OSError as exc:
            raise AutostartError(
                f"无法写入开机自启项 {self.location}：{exc}；请确认当前用户有权限修改该注册表项"
            ) from exc
        return AutostartState(enabled=True, location=self.location, command=self._command)

    def disable(self) -> AutostartState:
        try:
            self._registry.delete(self._value_name)
        except OSError as exc:
            raise AutostartError(
                f"无法移除开机自启项 {self.location}：{exc}；请确认当前用户有权限修改该注册表项"
            ) from exc
        return AutostartState(enabled=False, location=self.location)


def windows_launcher(executable: Path | str) -> Path:
    """Windows 启动解释器：存在同目录 ``pythonw.exe`` 时优先使用，避免登录时弹出控制台。"""
    path = Path(executable)
    if path.name.lower() != "python.exe":
        return path
    windowless = path.with_name("pythonw.exe")
    try:
        if windowless.is_file():
            return windowless
    except OSError:
        return path
    return path


def watch_command(executable: Path | str, *, system: str) -> tuple[str, ...]:
    """返回要登记到自启项的常驻监控命令；Windows 上自动选用无控制台解释器。"""
    path = Path(executable)
    if system.startswith("win"):
        path = windows_launcher(path)
    return (os.fspath(path), *WATCH_ARGUMENTS)


def linux_autostart_path(*, home: Path | None = None, env: Mapping[str, str] | None = None) -> Path:
    """返回 Linux XDG Autostart 桌面项的路径；相对或缺失的 XDG_CONFIG_HOME 按规范忽略。"""
    home = Path.home() if home is None else Path(home)
    env = os.environ if env is None else env
    raw = env.get("XDG_CONFIG_HOME")
    config_home = Path(raw) if raw else None
    if config_home is None or not config_home.is_absolute():
        config_home = home / ".config"
    return config_home / "autostart" / LINUX_DESKTOP_FILENAME


def macos_autostart_path(*, home: Path | None = None) -> Path:
    """返回 macOS 用户 LaunchAgent 的路径。"""
    home = Path.home() if home is None else Path(home)
    return home / "Library" / "LaunchAgents" / MACOS_LAUNCH_AGENT_FILENAME


def _path_exists(path: Path) -> bool:
    """查询文件是否存在；除“不存在”外的读取失败作为自启错误上报。"""
    try:
        path.stat()
    except FileNotFoundError:
        return False
    except OSError as exc:
        raise AutostartError(
            f"无法读取开机自启项 {path}：{exc}；请确认当前用户有权限读取该文件"
        ) from exc
    return True


def _quote_desktop_exec_arg(argument: str) -> str:
    """Exec 引号层：转义字段码，并按需给单个参数加双引号、转义引号内的特殊字符。"""
    value = argument.replace("%", "%%")
    if not value or any(char in _DESKTOP_EXEC_RESERVED for char in value):
        escaped = "".join(_DESKTOP_EXEC_ESCAPES.get(char, char) for char in value)
        return f'"{escaped}"'
    return value


def _escape_key_file_string(value: str) -> str:
    """key-file 字符串层：反斜杠写成双反斜杠，换行 / 回车 / 制表符写成转义序列。"""
    return "".join(_KEY_FILE_ESCAPES.get(char, char) for char in value)


def _desktop_entry(command: Sequence[str]) -> str:
    exec_value = " ".join(_quote_desktop_exec_arg(part) for part in command)
    exec_line = _escape_key_file_string(exec_value)
    return "\n".join(
        (
            "[Desktop Entry]",
            "Type=Application",
            "Version=1.0",
            "Name=Pouchy",
            "Comment=登录后自动在后台常驻监控下载目录并归档新文件",
            f"Exec={exec_line}",
            "Terminal=false",
            "X-GNOME-Autostart-enabled=true",
            "",
        )
    )


def _write_entry(path: Path, data: bytes) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    except OSError as exc:
        raise AutostartError(
            f"无法写入开机自启项 {path}：{exc}；请确认当前用户有权限写入该文件及其所在目录"
        ) from exc


def _remove_entry(path: Path) -> None:
    try:
        path.unlink(missing_ok=True)
    except OSError as exc:
        raise AutostartError(
            f"无法移除开机自启项 {path}：{exc}；请确认当前用户有权限删除该文件"
        ) from exc


class LinuxAutostart:
    """Linux：在 XDG Autostart 目录写入单个 ``pouchy.desktop`` 桌面项。"""

    def __init__(self, command: Sequence[str], *, path: Path) -> None:
        self._command = tuple(command)
        self._path = Path(path)
        self.location = os.fspath(self._path)

    def status(self) -> AutostartState:
        return AutostartState(enabled=_path_exists(self._path), location=self.location)

    def enable(self) -> AutostartState:
        _write_entry(self._path, _desktop_entry(self._command).encode("utf-8"))
        return AutostartState(
            enabled=True, location=self.location, command=shlex.join(self._command)
        )

    def disable(self) -> AutostartState:
        _remove_entry(self._path)
        return AutostartState(enabled=False, location=self.location)


class MacOSAutostart:
    """macOS：在用户 LaunchAgents 目录写入单个 ``com.pouchy.autostart.plist``。"""

    def __init__(self, command: Sequence[str], *, path: Path) -> None:
        self._command = tuple(command)
        self._path = Path(path)
        self.location = os.fspath(self._path)

    def _payload(self) -> dict[str, object]:
        return {
            "Label": MACOS_LAUNCH_AGENT_LABEL,
            "ProgramArguments": list(self._command),
            "RunAtLoad": True,
            "ProcessType": "Background",
        }

    def status(self) -> AutostartState:
        return AutostartState(enabled=_path_exists(self._path), location=self.location)

    def enable(self) -> AutostartState:
        data = plistlib.dumps(self._payload(), fmt=plistlib.FMT_XML, sort_keys=False)
        _write_entry(self._path, data)
        return AutostartState(
            enabled=True, location=self.location, command=shlex.join(self._command)
        )

    def disable(self) -> AutostartState:
        _remove_entry(self._path)
        return AutostartState(enabled=False, location=self.location)


def create_autostart(
    *,
    system: str | None = None,
    executable: Path | None = None,
    home: Path | None = None,
    env: Mapping[str, str] | None = None,
    registry: _Registry | None = None,
) -> AutostartBackend:
    """按当前系统构造开机自启后端；平台、解释器与路径均可注入，便于测试。"""
    system = sys.platform if system is None else system
    executable = Path(sys.executable) if executable is None else Path(executable)
    command = watch_command(executable, system=system)
    if system.startswith("win"):
        return WindowsAutostart(subprocess.list2cmdline(list(command)), registry=registry)
    if system == "darwin":
        return MacOSAutostart(command, path=macos_autostart_path(home=home))
    if system.startswith("linux"):
        return LinuxAutostart(command, path=linux_autostart_path(home=home, env=env))
    raise AutostartError(f"当前系统不支持开机自启：{system}")
