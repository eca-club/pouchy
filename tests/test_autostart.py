"""开机自启的单元测试：三平台登记、移除、幂等与失败路径。"""

from __future__ import annotations

import plistlib
import shlex
import subprocess
from pathlib import Path

import pytest

from pouchy.autostart import (
    LINUX_DESKTOP_FILENAME,
    MACOS_LAUNCH_AGENT_FILENAME,
    MACOS_LAUNCH_AGENT_LABEL,
    WINDOWS_RUN_KEY,
    WINDOWS_VALUE_NAME,
    AutostartError,
    AutostartState,
    LinuxAutostart,
    MacOSAutostart,
    WindowsAutostart,
    create_autostart,
    linux_autostart_path,
    macos_autostart_path,
    watch_command,
    windows_launcher,
)


class FakeRegistry:
    """内存中的 Run 注册表项，可按键注入 OSError。"""

    def __init__(self, initial: dict[str, str] | None = None) -> None:
        self.values = dict(initial or {})
        self.failures: dict[str, OSError] = {}
        self.calls: list[tuple[str, str]] = []

    def _maybe_fail(self, operation: str) -> None:
        error = self.failures.get(operation)
        if error is not None:
            raise error

    def get(self, name: str) -> str | None:
        self._maybe_fail("get")
        self.calls.append(("get", name))
        return self.values.get(name)

    def set(self, name: str, value: str) -> None:
        self._maybe_fail("set")
        self.calls.append(("set", name))
        self.values[name] = value

    def delete(self, name: str) -> None:
        self._maybe_fail("delete")
        self.calls.append(("delete", name))
        self.values.pop(name, None)


def _windows_backend(
    registry: FakeRegistry,
    command: str = '"C:\\Program Files\\中文 路径\\pythonw.exe" -m pouchy watch',
) -> WindowsAutostart:
    return WindowsAutostart(command, registry=registry)


# ---------------------------------------------------------------- Windows


def test_windows_status_is_disabled_by_default() -> None:
    registry = FakeRegistry()

    state = _windows_backend(registry).status()

    assert state == AutostartState(
        enabled=False,
        location=f"HKCU\\{WINDOWS_RUN_KEY}\\{WINDOWS_VALUE_NAME}",
        command=None,
    )
    assert registry.calls == [("get", WINDOWS_VALUE_NAME)]


def test_windows_enable_writes_one_entry_and_repeated_enable_is_idempotent() -> None:
    registry = FakeRegistry({"Other": "keep.exe"})
    backend = _windows_backend(registry)

    first = backend.enable()
    second = backend.enable()

    expected = AutostartState(
        enabled=True,
        location=f"HKCU\\{WINDOWS_RUN_KEY}\\{WINDOWS_VALUE_NAME}",
        command='"C:\\Program Files\\中文 路径\\pythonw.exe" -m pouchy watch',
    )
    assert first == second == expected
    assert first.enabled is True
    assert first.location == f"HKCU\\{WINDOWS_RUN_KEY}\\{WINDOWS_VALUE_NAME}"
    assert first.command == '"C:\\Program Files\\中文 路径\\pythonw.exe" -m pouchy watch'
    assert registry.values == {"Other": "keep.exe", WINDOWS_VALUE_NAME: first.command}
    assert [call for call in registry.calls if call[0] == "set"] == [
        ("set", WINDOWS_VALUE_NAME),
        ("set", WINDOWS_VALUE_NAME),
    ]
    status = backend.status()
    assert status.enabled is True
    assert status.command == first.command


def test_windows_disable_removes_only_own_entry_and_repeated_disable_is_idempotent() -> None:
    registry = FakeRegistry({"Other": "keep.exe", WINDOWS_VALUE_NAME: "old-command"})
    backend = _windows_backend(registry)

    state = backend.disable()

    assert state.enabled is False
    assert state.location == f"HKCU\\{WINDOWS_RUN_KEY}\\{WINDOWS_VALUE_NAME}"
    assert registry.values == {"Other": "keep.exe"}
    assert backend.status().enabled is False
    assert backend.disable().enabled is False
    assert registry.values == {"Other": "keep.exe"}


@pytest.mark.parametrize(
    ("operation", "method", "message"),
    [
        ("get", "status", "无法读取开机自启项"),
        ("set", "enable", "无法写入开机自启项"),
        ("delete", "disable", "无法移除开机自启项"),
    ],
)
def test_windows_operation_failure_reports_clear_error_and_preserves_other_entries(
    operation: str, method: str, message: str
) -> None:
    initial = {"Other": "keep.exe"}
    if operation in ("get", "delete"):
        initial[WINDOWS_VALUE_NAME] = "old-command"
    registry = FakeRegistry(initial)
    registry.failures[operation] = PermissionError("拒绝访问")
    backend = _windows_backend(registry)

    with pytest.raises(AutostartError) as exc_info:
        getattr(backend, method)()

    error = str(exc_info.value)
    assert message in error
    assert backend.location in error
    assert "拒绝访问" in error
    assert "权限" in error
    assert registry.values["Other"] == "keep.exe"
    if operation == "get":
        assert registry.values[WINDOWS_VALUE_NAME] == "old-command"
    elif operation == "delete":
        assert registry.values[WINDOWS_VALUE_NAME] == "old-command"
    else:
        assert WINDOWS_VALUE_NAME not in registry.values


def test_windows_launcher_prefers_pythonw_next_to_python(tmp_path: Path) -> None:
    bin_dir = tmp_path / "程序 目录"
    bin_dir.mkdir()
    python = bin_dir / "python.exe"
    python.write_text("", encoding="utf-8")

    assert windows_launcher(python) == python

    pythonw = bin_dir / "pythonw.exe"
    pythonw.write_text("", encoding="utf-8")
    assert windows_launcher(python) == pythonw
    assert windows_launcher(bin_dir / "custom.exe") == bin_dir / "custom.exe"


def test_watch_command_on_windows_quotes_space_and_chinese_path(tmp_path: Path) -> None:
    bin_dir = tmp_path / "Program Files" / "中文 目录"
    bin_dir.mkdir(parents=True)
    python = bin_dir / "python.exe"
    python.write_text("", encoding="utf-8")

    command = watch_command(python, system="win32")

    assert command == (str(python), "-m", "pouchy", "watch")
    assert subprocess.list2cmdline(list(command)) == f'"{python}" -m pouchy watch'
    windows_path = r"C:\Program Files\中文 目录\pythonw.exe"
    assert (
        subprocess.list2cmdline([windows_path, "-m", "pouchy", "watch"])
        == '"C:\\Program Files\\中文 目录\\pythonw.exe" -m pouchy watch'
    )


def test_watch_command_on_linux_and_macos_keeps_interpreter(tmp_path: Path) -> None:
    executable = tmp_path / "中文 解释器"

    assert watch_command(executable, system="linux") == (
        str(executable),
        "-m",
        "pouchy",
        "watch",
    )
    assert watch_command(executable, system="darwin") == (
        str(executable),
        "-m",
        "pouchy",
        "watch",
    )


# ---------------------------------------------------------------- Linux


def test_linux_autostart_path_uses_absolute_xdg_config_home_or_home_default(
    tmp_path: Path,
) -> None:
    home = tmp_path / "home"
    xdg = tmp_path / "配置 目录"

    assert linux_autostart_path(home=home, env={"XDG_CONFIG_HOME": str(xdg)}) == (
        xdg / "autostart" / LINUX_DESKTOP_FILENAME
    )
    assert linux_autostart_path(home=home, env={}) == (
        home / ".config" / "autostart" / LINUX_DESKTOP_FILENAME
    )
    assert linux_autostart_path(home=home, env={"XDG_CONFIG_HOME": "relative/path"}) == (
        home / ".config" / "autostart" / LINUX_DESKTOP_FILENAME
    )


def test_linux_autostart_path_reads_process_env_when_not_injected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)

    assert linux_autostart_path(home=tmp_path) == (
        tmp_path / ".config" / "autostart" / LINUX_DESKTOP_FILENAME
    )


def test_linux_enable_writes_desktop_entry_and_repeated_enable_is_idempotent(
    tmp_path: Path,
) -> None:
    path = tmp_path / "配置 目录" / "autostart" / LINUX_DESKTOP_FILENAME
    command = ("/opt/中文 应用/python3", "-m", "pouchy", "watch")
    backend = LinuxAutostart(command, path=path)

    assert backend.status().enabled is False

    first = backend.enable()
    content = path.read_text(encoding="utf-8")
    second = backend.enable()

    assert first == second
    assert first.enabled is True
    assert first.location == str(path)
    assert first.command == shlex.join(command)
    lines = content.splitlines()
    assert lines[0] == "[Desktop Entry]"
    assert "Type=Application" in lines
    assert "Name=Pouchy" in lines
    assert "Terminal=false" in lines
    assert "X-GNOME-Autostart-enabled=true" in lines
    assert 'Exec="/opt/中文 应用/python3" -m pouchy watch' in lines
    assert path.read_text(encoding="utf-8") == content
    assert list(path.parent.iterdir()) == [path]
    assert backend.status().enabled is True


def test_linux_desktop_exec_escapes_field_codes_quotes_backticks_and_backslashes(
    tmp_path: Path,
) -> None:
    raw = '/opt/用户 目录/100% $HOME "x" `id` \\bin'
    path = tmp_path / "pouchy.desktop"
    backend = LinuxAutostart((raw, "-m", "pouchy", "watch"), path=path)

    backend.enable()

    lines = path.read_text(encoding="utf-8").splitlines()
    assert r'Exec="/opt/用户 目录/100%% \\$HOME \\"x\\" \\`id\\` \\\\bin" -m pouchy watch' in lines


def test_linux_disable_removes_entry_and_repeated_disable_is_idempotent(tmp_path: Path) -> None:
    path = tmp_path / "autostart" / LINUX_DESKTOP_FILENAME
    backend = LinuxAutostart(("/usr/bin/python3", "-m", "pouchy", "watch"), path=path)

    state = backend.disable()
    assert state == AutostartState(enabled=False, location=str(path))
    assert backend.disable().enabled is False
    assert not path.exists()

    backend.enable()
    state = backend.disable()

    assert state.enabled is False
    assert not path.exists()
    assert backend.status().enabled is False


def test_linux_enable_failure_reports_clear_error(tmp_path: Path) -> None:
    blocked = tmp_path / "blocked"
    blocked.write_text("not a directory", encoding="utf-8")
    path = blocked / "autostart" / LINUX_DESKTOP_FILENAME
    backend = LinuxAutostart(("/usr/bin/python3", "-m", "pouchy", "watch"), path=path)

    with pytest.raises(AutostartError) as exc_info:
        backend.enable()

    error = str(exc_info.value)
    assert "无法写入开机自启项" in error
    assert str(path) in error
    assert "权限" in error


def test_linux_disable_failure_reports_clear_error(tmp_path: Path) -> None:
    path = tmp_path / "autostart" / LINUX_DESKTOP_FILENAME
    path.mkdir(parents=True)
    backend = LinuxAutostart(("/usr/bin/python3", "-m", "pouchy", "watch"), path=path)

    with pytest.raises(AutostartError) as exc_info:
        backend.disable()

    error = str(exc_info.value)
    assert "无法移除开机自启项" in error
    assert str(path) in error
    assert "权限" in error
    assert backend.status().enabled is True


# ---------------------------------------------------------------- macOS


def test_macos_autostart_path_is_user_launch_agents(tmp_path: Path) -> None:
    assert macos_autostart_path(home=tmp_path) == (
        tmp_path / "Library" / "LaunchAgents" / MACOS_LAUNCH_AGENT_FILENAME
    )


def test_macos_enable_writes_launch_agent_plist_and_repeated_enable_is_idempotent(
    tmp_path: Path,
) -> None:
    path = (
        tmp_path / "Users" / "用户 目录" / "Library" / "LaunchAgents" / MACOS_LAUNCH_AGENT_FILENAME
    )
    command = ("/Applications/中文 应用/Python.app/Contents/MacOS/python3", "-m", "pouchy", "watch")
    backend = MacOSAutostart(command, path=path)

    assert backend.status().enabled is False

    first = backend.enable()
    data = plistlib.loads(path.read_bytes())
    second = backend.enable()

    assert first == second
    assert first.enabled is True
    assert first.location == str(path)
    assert first.command == shlex.join(command)
    assert data["Label"] == MACOS_LAUNCH_AGENT_LABEL
    assert data["ProgramArguments"] == list(command)
    assert data["RunAtLoad"] is True
    assert data["ProcessType"] == "Background"
    assert path.read_bytes() == plistlib.dumps(data, fmt=plistlib.FMT_XML, sort_keys=False)
    assert list(path.parent.iterdir()) == [path]
    assert backend.status().enabled is True


def test_macos_disable_removes_plist_and_repeated_disable_is_idempotent(tmp_path: Path) -> None:
    path = tmp_path / "Library" / "LaunchAgents" / MACOS_LAUNCH_AGENT_FILENAME
    backend = MacOSAutostart(("/usr/bin/python3", "-m", "pouchy", "watch"), path=path)

    assert backend.disable() == AutostartState(enabled=False, location=str(path))
    assert backend.disable().enabled is False
    assert not path.exists()

    backend.enable()
    state = backend.disable()

    assert state.enabled is False
    assert not path.exists()
    assert backend.status().enabled is False


def test_macos_enable_failure_reports_clear_error(tmp_path: Path) -> None:
    blocked = tmp_path / "blocked"
    blocked.write_text("not a directory", encoding="utf-8")
    path = blocked / "LaunchAgents" / MACOS_LAUNCH_AGENT_FILENAME
    backend = MacOSAutostart(("/usr/bin/python3", "-m", "pouchy", "watch"), path=path)

    with pytest.raises(AutostartError) as exc_info:
        backend.enable()

    error = str(exc_info.value)
    assert "无法写入开机自启项" in error
    assert str(path) in error
    assert "权限" in error


def test_macos_disable_failure_reports_clear_error(tmp_path: Path) -> None:
    path = tmp_path / "LaunchAgents" / MACOS_LAUNCH_AGENT_FILENAME
    path.mkdir(parents=True)
    backend = MacOSAutostart(("/usr/bin/python3", "-m", "pouchy", "watch"), path=path)

    with pytest.raises(AutostartError) as exc_info:
        backend.disable()

    error = str(exc_info.value)
    assert "无法移除开机自启项" in error
    assert str(path) in error
    assert "权限" in error
    assert backend.status().enabled is True


@pytest.mark.parametrize(
    ("backend_class", "relative_path"),
    [
        (LinuxAutostart, Path("autostart") / LINUX_DESKTOP_FILENAME),
        (MacOSAutostart, Path("LaunchAgents") / MACOS_LAUNCH_AGENT_FILENAME),
    ],
)
@pytest.mark.parametrize("error", [PermissionError("拒绝访问"), OSError("读取失败")])
def test_linux_and_macos_status_read_failure_reports_clear_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    backend_class: type[LinuxAutostart] | type[MacOSAutostart],
    relative_path: Path,
    error: OSError,
) -> None:
    path = tmp_path / relative_path
    backend = backend_class(("/usr/bin/python3", "-m", "pouchy", "watch"), path=path)
    real_stat = Path.stat

    def failing_stat(self: Path, *args: object, **kwargs: object) -> object:
        if self == path:
            raise error
        return real_stat(self, *args, **kwargs)

    monkeypatch.setattr(Path, "stat", failing_stat)

    with pytest.raises(AutostartError) as exc_info:
        backend.status()

    message = str(exc_info.value)
    assert "无法读取开机自启项" in message
    assert str(path) in message
    assert str(error) in message
    assert "权限" in message


# ---------------------------------------------------------------- factory


def test_create_autostart_selects_backend_for_each_platform(tmp_path: Path) -> None:
    home = tmp_path / "home"
    xdg = tmp_path / "xdg"
    executable = Path("python3")

    linux_backend = create_autostart(
        system="linux", executable=executable, home=home, env={"XDG_CONFIG_HOME": str(xdg)}
    )
    assert isinstance(linux_backend, LinuxAutostart)
    linux_state = linux_backend.enable()
    assert linux_state.location == str(xdg / "autostart" / LINUX_DESKTOP_FILENAME)
    assert "Exec=python3 -m pouchy watch" in Path(linux_state.location).read_text(encoding="utf-8")

    macos_backend = create_autostart(system="darwin", executable=executable, home=home)
    assert isinstance(macos_backend, MacOSAutostart)
    macos_state = macos_backend.enable()
    assert macos_state.location == str(
        home / "Library" / "LaunchAgents" / MACOS_LAUNCH_AGENT_FILENAME
    )

    registry = FakeRegistry()
    windows_executable = tmp_path / "Program Files" / "中文 目录" / "python.exe"
    windows_backend = create_autostart(
        system="win32", executable=windows_executable, registry=registry
    )
    assert isinstance(windows_backend, WindowsAutostart)
    windows_state = windows_backend.enable()
    expected_command = f'"{windows_executable}" -m pouchy watch'
    assert windows_state.command == expected_command
    assert registry.values == {WINDOWS_VALUE_NAME: expected_command}


def test_create_autostart_defaults_to_current_interpreter(tmp_path: Path) -> None:
    backend = create_autostart(
        system="linux", home=tmp_path, env={"XDG_CONFIG_HOME": str(tmp_path)}
    )

    state = backend.enable()

    content = Path(state.location).read_text(encoding="utf-8")
    assert "-m pouchy watch" in content
    assert "python" in content.lower()


def test_create_autostart_rejects_unsupported_platform() -> None:
    with pytest.raises(AutostartError) as exc_info:
        create_autostart(system="plan9", executable=Path("/usr/bin/python3"))

    error = str(exc_info.value)
    assert "当前系统不支持开机自启" in error
    assert "plan9" in error
