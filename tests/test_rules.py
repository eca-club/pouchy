"""分类规则匹配与目标目录解析的单元测试。"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from pouchy.rules import Rule, default_rules, find_rule, resolve_rules


def test_default_rules_cover_builtin_categories_in_order() -> None:
    rules = default_rules()

    assert [rule.category for rule in rules] == ["文档", "图片", "视频", "音频", "压缩包"]
    assert all(rule.target is None for rule in rules)
    assert find_rule("report.pdf", rules).category == "文档"
    assert find_rule("photo.JPG", rules).category == "图片"
    assert find_rule("archive.tar.gz", rules).category == "压缩包"
    assert find_rule("data.unknown", rules) is None
    assert find_rule("README", rules) is None


def test_resolve_rules_puts_user_rules_before_defaults_or_disables_defaults() -> None:
    user = Rule(category="PDF文档", extensions=(".pdf",))

    resolved = resolve_rules((user,))

    assert resolved[0] == user
    assert len(resolved) == len(default_rules()) + 1
    assert resolve_rules((user,), use_default_rules=False) == (user,)
    assert resolve_rules((), use_default_rules=False) == ()


def test_extension_rule_normalizes_and_matches_last_suffix_case_insensitively() -> None:
    rule = Rule(category="PDF文档", extensions=("PDF", ".pdf", ".Doc"))

    assert rule.extensions == (".pdf", ".doc")
    assert rule.matches("report.pdf")
    assert rule.matches("REPORT.PDF")
    assert rule.matches("backup.tar.pdf")
    assert not rule.matches("report.pdf.bak")
    assert not rule.matches("pdf")


def test_regex_rule_uses_re_search_on_filename() -> None:
    rule = Rule(category="发票", name_regex=r"发票.*\.pdf$")
    anchored = Rule(category="说明", name_regex=r"^README")

    assert rule.matches("2026-发票-01.pdf")
    assert not rule.matches("2026-发票-01.pdf.bak")
    assert anchored.matches("README")
    assert anchored.matches("README.md")
    assert not anchored.matches("my-README.md")


def test_invalid_regex_raises_re_error() -> None:
    with pytest.raises(re.error):
        Rule(category="发票", name_regex="(unclosed")


def test_rule_target_directory_resolution(tmp_path: Path) -> None:
    downloads = tmp_path / "downloads"
    external = tmp_path / "external" / "pdf"

    default_target = Rule(category="文档", extensions=(".pdf",))
    relative_target = Rule(category="电子书", extensions=(".epub",), target="资料/电子书")
    parent_target = Rule(category="归档", extensions=(".zip",), target="../archive")
    absolute_target = Rule(category="外部", extensions=(".xlsx",), target=str(external))

    assert default_target.target_directory(downloads) == downloads / "文档"
    assert relative_target.target_directory(downloads) == downloads / "资料" / "电子书"
    assert parent_target.target_directory(downloads) == tmp_path / "archive"
    assert absolute_target.target_directory(downloads) == external


def test_find_rule_returns_first_match() -> None:
    rules = (
        Rule(category="发票", name_regex="发票"),
        Rule(category="PDF文档", extensions=(".pdf",)),
    )

    assert find_rule("发票.pdf", rules).category == "发票"
    assert find_rule("report.pdf", rules).category == "PDF文档"
    assert find_rule("photo.jpg", rules) is None
