"""Pouchy 用户配置：读取冲突策略等设置。"""

from __future__ import annotations

import os
import re
import sys
import tempfile
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from pouchy.rules import Rule, resolve_rules

DEFAULT_CONFLICT_POLICY = "rename"
CONFLICT_POLICIES = ("rename", "overwrite", "skip")

_TOP_LEVEL_KEYS = frozenset({"conflict_policy", "use_default_rules", "rules"})
_RULE_KEYS = frozenset({"category", "extensions", "name_regex", "target"})
_FORBIDDEN_CATEGORY_CHARS = frozenset('<>:"/\\|?*\x00')
_FORBIDDEN_EXTENSION_CHARS = frozenset('<>:"/\\|?*\x00')
_TOML_ESCAPES = {
    "\\": "\\\\",
    '"': '\\"',
    "\b": "\\b",
    "\t": "\\t",
    "\n": "\\n",
    "\f": "\\f",
    "\r": "\\r",
}


class ConfigError(Exception):
    """配置文件无法读取或内容非法。"""


@dataclass(frozen=True)
class Config:
    """用户配置；缺失的项使用默认值。"""

    conflict_policy: str = DEFAULT_CONFLICT_POLICY
    rules: tuple[Rule, ...] = ()
    use_default_rules: bool = True

    def effective_rules(self) -> tuple[Rule, ...]:
        """返回实际用于整理的有序规则：用户规则在前，默认规则在后兜底。"""
        return resolve_rules(self.rules, use_default_rules=self.use_default_rules)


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
        base = _absolute_env_path(appdata) or home / "AppData" / "Roaming"
        return base / "pouchy" / "config.toml"
    if system == "darwin":
        return home / "Library" / "Application Support" / "pouchy" / "config.toml"
    config_home = env.get("XDG_CONFIG_HOME")
    base = _absolute_env_path(config_home) or home / ".config"
    return base / "pouchy" / "config.toml"


def _absolute_env_path(value: str | None) -> Path | None:
    """环境变量里只有绝对路径才有效（XDG 规范与 Windows 配置目录约定）。"""
    if not value:
        return None
    path = Path(value)
    if path.is_absolute():
        return path
    return None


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

    unknown = sorted(set(data) - _TOP_LEVEL_KEYS)
    if unknown:
        supported = "、".join(sorted(_TOP_LEVEL_KEYS))
        raise ConfigError(f"{prefix}未知配置项：{', '.join(unknown)}；当前支持：{supported}")

    raw_policy = data.get("conflict_policy", DEFAULT_CONFLICT_POLICY)
    if not isinstance(raw_policy, str) or raw_policy not in CONFLICT_POLICIES:
        allowed = "、".join(CONFLICT_POLICIES)
        raise ConfigError(
            f"{prefix}conflict_policy 配置非法：{raw_policy!r}；"
            f"可选值为 {allowed}（默认 {DEFAULT_CONFLICT_POLICY}）"
        )

    use_default_rules = data.get("use_default_rules", True)
    if not isinstance(use_default_rules, bool):
        raise ConfigError(
            f"{prefix}use_default_rules 必须是 true 或 false，当前为 {use_default_rules!r}"
        )

    raw_rules = data.get("rules", [])
    if not isinstance(raw_rules, list):
        raise ConfigError(f"{prefix}rules 必须是 [[rules]] 表数组，例如：[[rules]]")
    rules = tuple(
        _parse_rule(item, index, prefix=prefix) for index, item in enumerate(raw_rules, start=1)
    )
    return Config(
        conflict_policy=raw_policy,
        rules=rules,
        use_default_rules=use_default_rules,
    )


def _parse_rule(raw: object, index: int, *, prefix: str) -> Rule:
    rule_prefix = f"{prefix}第 {index} 条规则："
    if not isinstance(raw, Mapping):
        raise ConfigError(f"{prefix}第 {index} 条规则必须是表（[[rules]]），当前为 {raw!r}")

    unknown = sorted(set(raw) - _RULE_KEYS)
    if unknown:
        supported = "、".join(sorted(_RULE_KEYS))
        raise ConfigError(f"{rule_prefix}未知配置项：{', '.join(unknown)}；当前支持：{supported}")

    if "category" not in raw:
        raise ConfigError(f"{rule_prefix}缺少必填项 category（分类名/默认目标子文件夹名）")
    category = _parse_category(raw["category"], rule_prefix)

    has_extensions = "extensions" in raw
    has_regex = "name_regex" in raw
    if not has_extensions and not has_regex:
        raise ConfigError(f"{rule_prefix}必须设置 extensions 或 name_regex 之一")
    if has_extensions and has_regex:
        raise ConfigError(
            f"{rule_prefix}不能同时设置 extensions 与 name_regex，每条规则只能按其中一种方式匹配"
        )

    target = None
    if "target" in raw:
        target = _parse_target(raw["target"], rule_prefix)

    if has_extensions:
        extensions = _parse_extensions(raw["extensions"], rule_prefix)
        return Rule(category=category, extensions=extensions, target=target)

    name_regex = _parse_name_regex(raw["name_regex"], rule_prefix)
    try:
        return Rule(category=category, name_regex=name_regex, target=target)
    except re.error as exc:
        raise ConfigError(
            f"{rule_prefix}name_regex 正则非法：{exc}；当前值：{name_regex!r}"
        ) from exc


def _parse_category(value: object, rule_prefix: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ConfigError(f"{rule_prefix}category 必须是非空字符串")
    if (
        value != value.strip()
        or value in {".", ".."}
        or value.endswith(".")
        or any(char in _FORBIDDEN_CATEGORY_CHARS or ord(char) < 32 for char in value)
    ):
        raise ConfigError(
            f"{rule_prefix}category 必须是单个文件夹名，不能含路径分隔符、"
            f'首尾空白、末尾点号或 <>:"|?* 等字符：{value!r}'
        )
    return value


def _parse_extensions(value: object, rule_prefix: str) -> tuple[str, ...]:
    if not isinstance(value, list) or not value:
        raise ConfigError(f"{rule_prefix}extensions 必须是非空字符串数组，例如 ['.pdf', '.doc']")
    extensions: list[str] = []
    for item in value:
        if not isinstance(item, str):
            raise ConfigError(f"{rule_prefix}extensions 只能包含字符串，当前有 {item!r}")
        text = item.strip().lower()
        if text.startswith("."):
            text = text[1:]
        if (
            not text
            or "." in text
            or any(
                char in _FORBIDDEN_EXTENSION_CHARS or char.isspace() or ord(char) < 32
                for char in text
            )
        ):
            raise ConfigError(
                f"{rule_prefix}扩展名非法：{item!r}；请写单个扩展名（如 '.pdf' 或 'pdf'）；"
                "按最后一个扩展名匹配（如 .tar.gz 请写 .gz）"
            )
        normalized = f".{text}"
        if normalized not in extensions:
            extensions.append(normalized)
    return tuple(extensions)


def _parse_name_regex(value: object, rule_prefix: str) -> str:
    if not isinstance(value, str) or value == "":
        raise ConfigError(f"{rule_prefix}name_regex 必须是非空字符串正则表达式")
    return value


def _parse_target(value: object, rule_prefix: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ConfigError(f"{rule_prefix}target 必须是非空路径字符串")
    if value != value.strip() or "\x00" in value:
        raise ConfigError(f"{rule_prefix}target 不能有首尾空白或空字符：{value!r}")
    if os.path.normpath(value) == ".":
        raise ConfigError(
            f"{rule_prefix}target 不能指向下载目录本身：{value!r}；"
            "省略 target 可使用下载目录下的分类子文件夹"
        )
    return value


def format_config(config: Config) -> str:
    """把配置序列化为 TOML 文本；输出可被 :func:`parse_config` 原样读回。"""
    lines = [
        f"conflict_policy = {_toml_string(config.conflict_policy)}",
        f"use_default_rules = {'true' if config.use_default_rules else 'false'}",
    ]
    for rule in config.rules:
        lines.extend(["", "[[rules]]", f"category = {_toml_string(rule.category)}"])
        if rule.extensions is not None:
            items = ", ".join(_toml_string(item) for item in rule.extensions)
            lines.append(f"extensions = [{items}]")
        if rule.name_regex is not None:
            lines.append(f"name_regex = {_toml_string(rule.name_regex)}")
        if rule.target is not None:
            lines.append(f"target = {_toml_string(rule.target)}")
    return "\n".join(lines) + "\n"


def _toml_string(value: str) -> str:
    """把字符串写成 TOML 基本字符串，转义反斜杠、引号与控制字符。"""
    parts = ['"']
    for char in value:
        escape = _TOML_ESCAPES.get(char)
        if escape is not None:
            parts.append(escape)
        elif ord(char) < 0x20 or ord(char) == 0x7F:
            parts.append(f"\\u{ord(char):04x}")
        else:
            parts.append(char)
    parts.append('"')
    return "".join(parts)


def save_config(config: Config, path: Path) -> None:
    """校验并把配置原子写入 ``path``。

    先按读取路径重新解析一遍，非法配置不会写盘；写入使用同目录临时文件加
    替换，失败时原有配置文件保持不变，并抛出 :class:`ConfigError`。
    """
    path = Path(path)
    text = format_config(config)
    try:
        parse_config(tomllib.loads(text))
    except tomllib.TOMLDecodeError as exc:  # pragma: no cover - format_config 生成合法 TOML
        raise ConfigError(f"配置内容无法保存：{exc}") from exc

    temp_name: str | None = None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, temp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
        try:
            handle = os.fdopen(fd, "w", encoding="utf-8", newline="\n")
        except OSError:
            os.close(fd)
            raise
        with handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_name, path)
        temp_name = None
    except OSError as exc:
        raise ConfigError(f"无法保存配置文件 {path}：{exc}") from exc
    finally:
        if temp_name is not None:
            try:
                os.unlink(temp_name)
            except OSError:
                pass
