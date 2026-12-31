"""配置序列化、校验失败保护与原子保存的测试。"""

from __future__ import annotations

import tomllib
from pathlib import Path

import pytest

from pouchy.config import (
    Config,
    ConfigError,
    format_config,
    load_config,
    parse_config,
    save_config,
)
from pouchy.rules import Rule


def _sample_config() -> Config:
    return Config(
        conflict_policy="skip",
        use_default_rules=False,
        rules=(
            Rule(category="发票", name_regex=r"^发票.*\.pdf$", target="财务/发票"),
            Rule(category="电子书", extensions=(".epub", ".mobi")),
            Rule(category="外部归档", extensions=(".zip",), target="/data/archive"),
        ),
    )


def test_format_config_round_trips_all_fields() -> None:
    config = _sample_config()

    text = format_config(config)

    assert parse_config(tomllib.loads(text)) == config


def test_format_config_escapes_regex_and_target_special_characters() -> None:
    config = Config(
        rules=(
            Rule(category="特殊", name_regex='a"b\\\\c\nd\te\x7f'),
            Rule(category="路径", extensions=(".pdf",), target='D:\\归档 "资料"\\tab\tend'),
        )
    )

    text = format_config(config)

    assert parse_config(tomllib.loads(text)) == config


def test_format_config_without_rules_round_trips_defaults() -> None:
    text = format_config(Config())

    assert parse_config(tomllib.loads(text)) == Config()


def test_save_config_creates_parent_directories_and_utf8_file(tmp_path: Path) -> None:
    path = tmp_path / "nested" / "config.toml"
    config = _sample_config()

    save_config(config, path)

    assert path.read_text(encoding="utf-8") == format_config(config)
    assert load_config(path) == config
    assert [item.name for item in path.parent.iterdir()] == ["config.toml"]


def test_save_config_replaces_existing_file_without_leftover_temp(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    path.write_text('conflict_policy = "rename"\n', encoding="utf-8")
    config = Config(conflict_policy="overwrite")

    save_config(config, path)

    assert load_config(path) == config
    assert [item.name for item in tmp_path.iterdir()] == ["config.toml"]


@pytest.mark.parametrize(
    ("invalid", "expected_error"),
    [
        (Config(conflict_policy="replace"), "可选值"),
        (Config(rules=(Rule(category="空规则"),)), "必须设置 extensions 或 name_regex 之一"),
    ],
)
def test_save_config_rejects_invalid_config_and_keeps_existing_file(
    tmp_path: Path, invalid: Config, expected_error: str
) -> None:
    path = tmp_path / "config.toml"
    original = 'conflict_policy = "skip"\n'
    path.write_text(original, encoding="utf-8")

    with pytest.raises(ConfigError, match=expected_error):
        save_config(invalid, path)

    assert path.read_text(encoding="utf-8") == original
    assert [item.name for item in tmp_path.iterdir()] == ["config.toml"]


def test_save_config_replace_failure_keeps_original_and_cleans_temp(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "config.toml"
    original = 'conflict_policy = "skip"\n'
    path.write_text(original, encoding="utf-8")

    def failing_replace(src: object, dst: object) -> None:
        raise PermissionError("目标被占用")

    monkeypatch.setattr("pouchy.config.os.replace", failing_replace)

    with pytest.raises(ConfigError, match="无法保存配置文件"):
        save_config(Config(conflict_policy="overwrite"), path)

    assert path.read_text(encoding="utf-8") == original
    assert [item.name for item in tmp_path.iterdir()] == ["config.toml"]


def test_save_config_creation_failure_raises_config_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "blocked" / "config.toml"

    def failing_mkdir(self: Path, *args: object, **kwargs: object) -> None:
        raise PermissionError("拒绝访问")

    monkeypatch.setattr(Path, "mkdir", failing_mkdir)

    with pytest.raises(ConfigError, match="无法保存配置文件"):
        save_config(Config(), path)

    assert not path.parent.exists()
