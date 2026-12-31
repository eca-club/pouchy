"""默认下载目录识别的单元测试（三平台都用模拟数据）。"""

from __future__ import annotations

from pathlib import Path

import pytest

from pouchy.locations import default_download_dir


def test_macos_uses_downloads_in_home(tmp_path: Path) -> None:
    result = default_download_dir(system="darwin", home=tmp_path, env={})

    assert result == tmp_path / "Downloads"


def test_linux_uses_downloads_in_home_without_xdg_config(tmp_path: Path) -> None:
    result = default_download_dir(system="linux", home=tmp_path, env={})

    assert result == tmp_path / "Downloads"


def test_linux_ignores_relative_xdg_config_home(tmp_path: Path) -> None:
    result = default_download_dir(
        system="linux",
        home=tmp_path / "home",
        env={"XDG_CONFIG_HOME": "relative/config"},
    )

    assert result == tmp_path / "home" / "Downloads"


def test_linux_reads_xdg_download_dir_from_user_dirs(tmp_path: Path) -> None:
    home = tmp_path / "home"
    config = home / ".config"
    config.mkdir(parents=True)
    (config / "user-dirs.dirs").write_text(
        '# 注释\nXDG_DESKTOP_DIR="$HOME/Desktop"\nXDG_DOWNLOAD_DIR="$HOME/MyDownloads"\n',
        encoding="utf-8",
    )

    result = default_download_dir(system="linux", home=home, env={})

    assert result == home / "MyDownloads"


def test_linux_supports_custom_xdg_download_dir_and_config_home(tmp_path: Path) -> None:
    config = tmp_path / "xdg-config"
    config.mkdir()
    custom = tmp_path / "custom-downloads"
    (config / "user-dirs.dirs").write_text(
        f'XDG_DOWNLOAD_DIR="{custom.as_posix()}"\n',
        encoding="utf-8",
    )

    result = default_download_dir(
        system="linux",
        home=tmp_path / "home",
        env={"XDG_CONFIG_HOME": str(config)},
    )

    assert result == custom


@pytest.mark.parametrize("value", ["Downloads", "./Downloads", "../Downloads", "sub/Downloads"])
def test_linux_relative_xdg_download_dir_falls_back_to_downloads(
    tmp_path: Path, value: str
) -> None:
    config = tmp_path / "xdg-config"
    config.mkdir()
    (config / "user-dirs.dirs").write_text(
        f'XDG_DOWNLOAD_DIR="{value}"\n',
        encoding="utf-8",
    )

    result = default_download_dir(
        system="linux",
        home=tmp_path / "home",
        env={"XDG_CONFIG_HOME": str(config)},
    )

    assert result == tmp_path / "home" / "Downloads"


def test_linux_accepts_posix_absolute_xdg_download_dir(tmp_path: Path) -> None:
    config = tmp_path / "xdg-config"
    config.mkdir()
    (config / "user-dirs.dirs").write_text(
        'XDG_DOWNLOAD_DIR="/srv/downloads"\n',
        encoding="utf-8",
    )

    result = default_download_dir(
        system="linux",
        home=tmp_path / "home",
        env={"XDG_CONFIG_HOME": str(config)},
    )

    assert result == Path("/srv/downloads")


def test_linux_ignores_user_dirs_without_download_entry(tmp_path: Path) -> None:
    config = tmp_path / "xdg-config"
    config.mkdir()
    (config / "user-dirs.dirs").write_text('XDG_DESKTOP_DIR="$HOME/Desktop"\n', encoding="utf-8")

    result = default_download_dir(
        system="linux",
        home=tmp_path / "home",
        env={"XDG_CONFIG_HOME": str(config)},
    )

    assert result == tmp_path / "home" / "Downloads"


@pytest.mark.parametrize("value", ["$HOME/", "$HOME", "$HOME/."])
def test_linux_home_as_xdg_download_dir_falls_back_to_downloads(tmp_path: Path, value: str) -> None:
    config = tmp_path / "xdg-config"
    config.mkdir()
    (config / "user-dirs.dirs").write_text(f'XDG_DOWNLOAD_DIR="{value}"\n', encoding="utf-8")

    result = default_download_dir(
        system="linux",
        home=tmp_path / "home",
        env={"XDG_CONFIG_HOME": str(config)},
    )

    assert result == tmp_path / "home" / "Downloads"


def test_linux_non_utf8_user_dirs_falls_back_to_downloads(tmp_path: Path) -> None:
    config = tmp_path / "xdg-config"
    config.mkdir()
    (config / "user-dirs.dirs").write_bytes(
        b'# \xff\xfe non-utf8 comment\nXDG_DOWNLOAD_DIR="$HOME/CustomDownloads"\n'
    )

    result = default_download_dir(
        system="linux",
        home=tmp_path / "home",
        env={"XDG_CONFIG_HOME": str(config)},
    )

    assert result == tmp_path / "home" / "Downloads"


def test_windows_reads_registry_value_and_expands_environment_variables(tmp_path: Path) -> None:
    result = default_download_dir(
        system="win32",
        home=tmp_path,
        env={"UserProfile": r"C:\Users\alice"},
        read_windows_registry=lambda: r"%USERPROFILE%\Downloads",
    )

    assert str(result).lower() == r"c:\users\alice\downloads"


def test_windows_accepts_absolute_registry_path(tmp_path: Path) -> None:
    result = default_download_dir(
        system="win32",
        home=tmp_path,
        env={},
        read_windows_registry=lambda: r"D:\下载",
    )

    assert str(result) == r"D:\下载"


@pytest.mark.parametrize("raw", ["Downloads", r".\Downloads", r"Downloads\Sub"])
def test_windows_relative_registry_path_falls_back_to_home_downloads(
    tmp_path: Path, raw: str
) -> None:
    result = default_download_dir(
        system="win32",
        home=tmp_path,
        env={},
        read_windows_registry=lambda: raw,
    )

    assert result == tmp_path / "Downloads"


def test_windows_relative_path_after_env_expansion_falls_back(tmp_path: Path) -> None:
    result = default_download_dir(
        system="win32",
        home=tmp_path,
        env={"USERPROFILE": r"relative\user"},
        read_windows_registry=lambda: r"%USERPROFILE%\Downloads",
    )

    assert result == tmp_path / "Downloads"


def test_windows_falls_back_to_home_downloads_when_registry_missing(tmp_path: Path) -> None:
    result = default_download_dir(
        system="win32",
        home=tmp_path,
        env={},
        read_windows_registry=lambda: None,
    )

    assert result == tmp_path / "Downloads"


def test_windows_falls_back_when_registry_value_still_has_unknown_variables(tmp_path: Path) -> None:
    result = default_download_dir(
        system="win32",
        home=tmp_path,
        env={},
        read_windows_registry=lambda: r"%UNKNOWN%\Downloads",
    )

    assert result == tmp_path / "Downloads"


def test_non_windows_platforms_do_not_read_windows_registry(tmp_path: Path) -> None:
    def unexpected_read() -> str | None:
        raise AssertionError("非 Windows 平台不应读取注册表")

    for system in ("darwin", "linux"):
        result = default_download_dir(
            system=system,
            home=tmp_path,
            env={},
            read_windows_registry=unexpected_read,
        )
        assert result == tmp_path / "Downloads"
