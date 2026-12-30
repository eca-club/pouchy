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
from pouchy.rules import Rule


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


def test_default_config_path_ignores_relative_env_paths(tmp_path: Path) -> None:
    home = tmp_path / "home"

    assert default_config_path(system="win32", home=home, env={"APPDATA": "relative/appdata"}) == (
        home / "AppData" / "Roaming" / "pouchy" / "config.toml"
    )
    assert default_config_path(
        system="linux", home=home, env={"XDG_CONFIG_HOME": "relative/config"}
    ) == (home / ".config" / "pouchy" / "config.toml")


def test_load_config_rejects_unreadable_default_config(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config_dir = tmp_path / "config.toml"
    config_dir.mkdir()
    monkeypatch.setattr("pouchy.config.default_config_path", lambda: config_dir)

    with pytest.raises(ConfigError, match="无法读取配置文件"):
        load_config()


def test_load_config_parses_rules_example_from_docs(tmp_path: Path) -> None:
    path = _write_config(
        tmp_path,
        "\n".join(
            [
                'conflict_policy = "skip"',
                "use_default_rules = false",
                "",
                "[[rules]]",
                'category = "发票"',
                "name_regex = '^发票.*\\.pdf$'",
                "",
                "[[rules]]",
                'category = "电子书"',
                'extensions = [".EPUB", "mobi"]',
                "",
                "[[rules]]",
                'category = "项目资料"',
                'extensions = [".zip"]',
                "target = '归档/项目'",
                "",
            ]
        ),
    )

    config = load_config(path)

    assert config.conflict_policy == "skip"
    assert config.use_default_rules is False
    assert config.rules == (
        Rule(category="发票", name_regex=r"^发票.*\.pdf$"),
        Rule(category="电子书", extensions=(".epub", ".mobi")),
        Rule(category="项目资料", extensions=(".zip",), target="归档/项目"),
    )


def test_parse_config_rules_keep_order_and_effective_defaults() -> None:
    config = parse_config(
        {
            "rules": [
                {"category": "PDF文档", "extensions": [".pdf"]},
                {"category": "发票", "name_regex": "发票"},
            ]
        }
    )

    assert config.conflict_policy == "rename"
    assert config.use_default_rules is True
    assert [rule.category for rule in config.rules] == ["PDF文档", "发票"]
    effective = config.effective_rules()
    assert effective[0] == config.rules[0]
    assert effective[1] == config.rules[1]
    assert any(rule.category == "图片" for rule in effective)
    assert parse_config({"use_default_rules": False}).effective_rules() == ()


def test_parse_config_normalizes_and_deduplicates_extensions() -> None:
    config = parse_config(
        {
            "rules": [
                {"category": "PDF", "extensions": ["PDF", ".pdf", " .Doc "]},
            ]
        }
    )

    assert config.rules[0].extensions == (".pdf", ".doc")


@pytest.mark.parametrize(
    ("data", "expected"),
    [
        ({"rules": "not-a-list"}, "rules 必须是 [[rules]] 表数组"),
        ({"rules": ["not-a-table"]}, "第 1 条规则必须是表"),
        ({"rules": [{"extensions": [".pdf"]}]}, "缺少必填项 category"),
        ({"rules": [{"category": "", "extensions": [".pdf"]}]}, "category 必须是非空字符串"),
        ({"rules": [{"category": "  ", "extensions": [".pdf"]}]}, "category 必须是非空字符串"),
        ({"rules": [{"category": "a/b", "extensions": [".pdf"]}]}, "category 必须是单个文件夹名"),
        (
            {"rules": [{"category": "a\\b", "extensions": [".pdf"]}]},
            "category 必须是单个文件夹名",
        ),
        ({"rules": [{"category": "..", "extensions": [".pdf"]}]}, "category 必须是单个文件夹名"),
        ({"rules": [{"category": "a:b", "extensions": [".pdf"]}]}, "category 必须是单个文件夹名"),
        ({"rules": [{"category": "PDF"}]}, "必须设置 extensions 或 name_regex 之一"),
        (
            {"rules": [{"category": "PDF", "extensions": [".pdf"], "name_regex": "x"}]},
            "不能同时设置 extensions 与 name_regex",
        ),
        (
            {"rules": [{"category": "PDF", "extensions": "pdf"}]},
            "extensions 必须是非空字符串数组",
        ),
        ({"rules": [{"category": "PDF", "extensions": []}]}, "extensions 必须是非空字符串数组"),
        (
            {"rules": [{"category": "PDF", "extensions": [".pdf", 1]}]},
            "extensions 只能包含字符串",
        ),
        ({"rules": [{"category": "PDF", "extensions": [".tar.gz"]}]}, "扩展名非法"),
        ({"rules": [{"category": "PDF", "extensions": [" "]}]}, "扩展名非法"),
        ({"rules": [{"category": "PDF", "extensions": [".pd f"]}]}, "扩展名非法"),
        ({"rules": [{"category": "PDF", "extensions": [".pd*"]}]}, "扩展名非法"),
        (
            {"rules": [{"category": "PDF", "name_regex": ""}]},
            "name_regex 必须是非空字符串正则表达式",
        ),
        (
            {"rules": [{"category": "PDF", "name_regex": 123}]},
            "name_regex 必须是非空字符串正则表达式",
        ),
        (
            {"rules": [{"category": "PDF", "name_regex": "("}]},
            "name_regex 正则非法",
        ),
        (
            {"rules": [{"category": "PDF", "extensions": [".pdf"], "target": ""}]},
            "target 必须是非空路径字符串",
        ),
        (
            {"rules": [{"category": "PDF", "extensions": [".pdf"], "target": 1}]},
            "target 必须是非空路径字符串",
        ),
        (
            {"rules": [{"category": "PDF", "extensions": [".pdf"], "target": " 归档 "}]},
            "target 不能有首尾空白或空字符",
        ),
        (
            {"rules": [{"category": "PDF", "extensions": [".pdf"], "target": "."}]},
            "target 不能指向下载目录本身",
        ),
        (
            {"rules": [{"category": "PDF", "extensions": [".pdf"], "target": "docs/.."}]},
            "target 不能指向下载目录本身",
        ),
        (
            {
                "rules": [
                    {"category": "PDF", "extensions": [".pdf"], "unknown": True},
                ]
            },
            "未知配置项",
        ),
        ({"use_default_rules": "yes"}, "use_default_rules 必须是 true 或 false"),
        ({"rules": [{"category": "PDF", "extensions": [".pdf"]}], "extra": 1}, "未知配置项"),
    ],
)
def test_parse_config_rejects_invalid_rules(data: dict[str, object], expected: str) -> None:
    with pytest.raises(ConfigError) as exc_info:
        parse_config(data)

    assert expected in str(exc_info.value)


def test_load_config_invalid_regex_error_names_rule_index(tmp_path: Path) -> None:
    path = _write_config(
        tmp_path,
        "\n".join(
            [
                "[[rules]]",
                'category = "发票"',
                'name_regex = "(unclosed"',
                "",
            ]
        ),
    )

    with pytest.raises(ConfigError) as exc_info:
        load_config(path)

    message = str(exc_info.value)
    assert "第 1 条规则" in message
    assert "name_regex 正则非法" in message
    assert "unclosed" in message
