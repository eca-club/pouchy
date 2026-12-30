"""Pouchy 用户配置：读取冲突策略等设置。"""

from __future__ import annotations

import os
import sys
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

DEFAULT_CONFLICT_POLICY = "rename"
CONFLICT_POLICIES = ("rename", "overwrite", "skip")

_KNOWN_KEYS = frozenset({"conflict_policy"})


class ConfigError(Exception):
    """配置文件无法读取或内容非法。"""


@dataclass(frozen=True)
class Config:
    """用户配置；缺失的项使用默认值。"""

    conflict_policy: str = DEFAULT_CONFLICT_POLICY


def default_config_path(
    *,
    system: str | None = None,
    home: Path | None = None,
    env: Mapping[str, str] | None = None,
) -> Path:
    """返回当前系统的用户配置文件默认路径。"""
    system = sys.platform if system is None else system
    home = Path.home() if home is None else Path(home)
    env = os.environ if env is None else env

    if system.startswith("win"):
        appdata = env.get("APPDATA")
        base = Path(appdata) if appdata else home / "AppData" / "Roaming"
        return base / "pouchy" / "config.toml"
    if system == "darwin":
        return home / "Library" / "Application Support" / "pouchy" / "config.toml"
    config_home = env.get("XDG_CONFIG_HOME")
    base = Path(config_home) if config_home else home / ".config"
    return base / "pouchy" / "config.toml"


def load_config(path: Path | None = None) -> Config:
    """读取配置文件。

    ``path`` 为 ``None`` 时读取默认位置的配置文件；默认配置文件不存在则使用默认值。
    显式指定的配置文件不存在、无法读取或内容非法时抛出 :class:`ConfigError`。
    """
    explicit = path is not None
    config_path = Path(path) if path is not None else default_config_path()

    try:
        raw = config_path.read_bytes()
    except FileNotFoundError:
        if explicit:
            raise ConfigError(f"配置文件不存在：{config_path}") from None
        return Config()
    except OSError as exc:
        raise ConfigError(f"无法读取配置文件 {config_path}：{exc}") from exc

    try:
        data = tomllib.loads(raw.decode("utf-8"))
    except UnicodeDecodeError as exc:
        raise ConfigError(f"配置文件不是有效的 UTF-8：{config_path}") from exc
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"配置文件不是有效的 TOML：{config_path}：{exc}") from exc

    return parse_config(data, source=config_path)


def parse_config(data: Mapping[str, object], *, source: Path | None = None) -> Config:
    """校验配置内容并返回配置；单测可直接传入映射。"""
    prefix = f"{source}：" if source is not None else ""

    unknown = sorted(set(data) - _KNOWN_KEYS)
    if unknown:
        raise ConfigError(f"{prefix}未知配置项：{', '.join(unknown)}；当前仅支持 conflict_policy")

    raw_policy = data.get("conflict_policy", DEFAULT_CONFLICT_POLICY)
    if not isinstance(raw_policy, str) or raw_policy not in CONFLICT_POLICIES:
        allowed = "、".join(CONFLICT_POLICIES)
        raise ConfigError(
            f"{prefix}conflict_policy 配置非法：{raw_policy!r}；"
            f"可选值为 {allowed}（默认 {DEFAULT_CONFLICT_POLICY}）"
        )
    return Config(conflict_policy=raw_policy)
