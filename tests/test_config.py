"""配置读取与校验的单元测试。"""

from __future__ import annotations

from pathlib import Path

import pytest

from pouchy.config import (
    DEFAULT_CONFLICT_POLICY,
    Config,
    ConfigError,
    default_config_path,
    load_config,
    parse_config,
)


def _write_config(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "config.toml"
    path.write_text(text, encoding="utf-8")
    return path


def test_default_config_path_follows_platform_conventions(tmp_path: Path) -> None:
    home = tmp_path / "home"
    appdata = tmp_path / "appdata"
    xdg = tmp_path / "xdg"

    assert default_config_path(system="win32", home=home, env={"APPDATA": str(appdata)}) == (
        appdata / "pouchy" / "config.toml"
    )
    assert default_config_path(system="win32", home=home, env={}) == (
        home / "AppData" / "Roaming" / "pouchy" / "config.toml"
    )
    assert default_config_path(system="darwin", home=home, env={}) == (
        home / "Library" / "Application Support" / "pouchy" / "config.toml"
    )
    assert default_config_path(system="linux", home=home, env={}) == (
        home / ".config" / "pouchy" / "config.toml"
    )
    assert default_config_path(system="linux", home=home, env={"XDG_CONFIG_HOME": str(xdg)}) == (
        xdg / "pouchy" / "config.toml"
    )


def test_load_config_returns_defaults_when_default_file_is_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        "pouchy.config.default_config_path", lambda: tmp_path / "missing-user-config.toml"
    )

    config = load_config()

    assert config == Config()
    assert config.conflict_policy == DEFAULT_CONFLICT_POLICY == "rename"


def test_load_config_returns_defaults_when_file_is_empty_or_has_no_policy(tmp_path: Path) -> None:
    empty = _write_config(tmp_path, "")
    assert load_config(empty) == Config()

    comment_only = _write_config(tmp_path, "# 还没有配置\n")
    assert load_config(comment_only) == Config()


@pytest.mark.parametrize("policy", ["rename", "overwrite", "skip"])
def test_load_config_reads_valid_conflict_policy(tmp_path: Path, policy: str) -> None:
    path = _write_config(tmp_path, f'conflict_policy = "{policy}"\n')

    assert load_config(path) == Config(conflict_policy=policy)


def test_load_config_rejects_missing_explicit_file(tmp_path: Path) -> None:
    missing = tmp_path / "missing.toml"

    with pytest.raises(ConfigError, match="配置文件不存在"):
        load_config(missing)


def test_load_config_rejects_unreadable_path(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="无法读取配置文件"):
        load_config(tmp_path)


def test_load_config_rejects_non_utf8_file(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    path.write_bytes(b'conflict_policy = "\xff"\n')

    with pytest.raises(ConfigError, match="UTF-8"):
        load_config(path)


def test_load_config_rejects_malformed_toml(tmp_path: Path) -> None:
    path = _write_config(tmp_path, "conflict_policy = \n")

    with pytest.raises(ConfigError, match="TOML"):
        load_config(path)


def test_load_config_rejects_unknown_key(tmp_path: Path) -> None:
    path = _write_config(tmp_path, 'conflict_policy = "overwrite"\nconflict_strategy = "skip"\n')

    with pytest.raises(ConfigError) as exc_info:
        load_config(path)

    message = str(exc_info.value)
    assert "未知配置项" in message
    assert "conflict_strategy" in message


@pytest.mark.parametrize("value", ["replace", "Overwrite", "", "rename "])
def test_load_config_rejects_invalid_policy_string(tmp_path: Path, value: str) -> None:
    path = _write_config(tmp_path, f'conflict_policy = "{value}"\n')

    with pytest.raises(ConfigError) as exc_info:
        load_config(path)

    message = str(exc_info.value)
    assert "conflict_policy" in message
    assert "可选值" in message
    assert repr(value) in message


def test_parse_config_rejects_non_string_policy_and_unknown_keys() -> None:
    with pytest.raises(ConfigError, match="conflict_policy"):
        parse_config({"conflict_policy": 1})

    with pytest.raises(ConfigError, match="未知配置项"):
        parse_config({"conflict_policy": "rename", "future_option": True})


def test_parse_config_defaults_and_error_includes_source() -> None:
    assert parse_config({}) == Config()

    source = Path("config.toml")
    with pytest.raises(ConfigError, match=r"config\.toml.*可选值"):
        parse_config({"conflict_policy": "nope"}, source=source)
