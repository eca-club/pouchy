"""单次整理的集成测试（真实临时目录，不依赖真实用户目录）。"""

from __future__ import annotations

import shutil
import socket
from pathlib import Path

import pytest

from pouchy.organizer import (
    REASON_ARIA2,
    REASON_CATEGORY_BLOCKED,
    REASON_CONFLICT_SKIPPED,
    REASON_INCOMPLETE,
    REASON_MKDIR_FAILED_PREFIX,
    REASON_MOVE_FAILED_PREFIX,
    REASON_OVERWRITE_BLOCKED,
    REASON_UNKNOWN,
    organize_directory,
)


def _write(path: Path, content: str = "x") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return path


def test_organizes_common_categories_from_root(tmp_path: Path) -> None:
    files = {
        "report.pdf": "文档",
        "notes.txt": "文档",
        "photo.jpg": "图片",
        "clip.mp4": "视频",
        "song.mp3": "音频",
        "archive.zip": "压缩包",
        "backup.tar.gz": "压缩包",
    }
    for name in files:
        _write(tmp_path / name, f"content of {name}")

    result = organize_directory(tmp_path)

    assert result.moved_count == len(files)
    assert result.skipped_count == 0
    for name, category in files.items():
        assert not (tmp_path / name).exists()
        target = tmp_path / category / name
        assert target.is_file()
        assert target.read_text(encoding="utf-8") == f"content of {name}"
    assert not (tmp_path / "其他").exists()


def test_existing_category_folder_is_reused_and_existing_files_untouched(tmp_path: Path) -> None:
    existing = _write(tmp_path / "图片" / "photo.jpg", "old photo")
    new_photo = _write(tmp_path / "photo.jpg", "new photo")
    new_png = _write(tmp_path / "new.png", "new png")

    result = organize_directory(tmp_path)

    assert result.moved_count == 2
    assert result.skipped_count == 0
    assert existing.read_text(encoding="utf-8") == "old photo"
    assert (tmp_path / "图片" / "photo (1).jpg").read_text(encoding="utf-8") == "new photo"
    assert (tmp_path / "图片" / "new.png").read_text(encoding="utf-8") == "new png"
    assert not new_photo.exists()
    assert not new_png.exists()


def test_subfolders_are_never_scanned(tmp_path: Path) -> None:
    archived = _write(tmp_path / "文档" / "already.pdf", "archived")
    nested = _write(tmp_path / "文档" / "deep" / "deep.pdf", "deep")
    user_file = _write(tmp_path / "自定义文件夹" / "inside.pdf", "inside")
    user_temp = _write(tmp_path / "自定义文件夹" / "unfinished.part", "part")
    root_file = _write(tmp_path / "root.pdf", "root")

    result = organize_directory(tmp_path)

    assert result.moved_count == 1
    assert result.skipped_count == 0
    assert not root_file.exists()
    assert (tmp_path / "文档" / "root.pdf").read_text(encoding="utf-8") == "root"
    assert archived.read_text(encoding="utf-8") == "archived"
    assert nested.read_text(encoding="utf-8") == "deep"
    assert user_file.read_text(encoding="utf-8") == "inside"
    assert user_temp.read_text(encoding="utf-8") == "part"


def test_unknown_and_no_extension_files_stay_in_place(tmp_path: Path) -> None:
    unknown = _write(tmp_path / "data.unknownext", "data")
    no_extension = _write(tmp_path / "README", "readme")
    hidden = _write(tmp_path / ".gitignore", "secret")

    result = organize_directory(tmp_path)

    assert result.moved_count == 0
    assert result.skipped_count == 3
    assert {skip.path.name for skip in result.skipped} == {
        "data.unknownext",
        "README",
        ".gitignore",
    }
    assert all(skip.reason == REASON_UNKNOWN for skip in result.skipped)
    for path in (unknown, no_extension, hidden):
        assert path.is_file()
    assert not any(item.name == "其他" for item in tmp_path.iterdir())


def test_incomplete_temp_files_and_aria2_controlled_files_are_skipped(tmp_path: Path) -> None:
    temp_names = ["download.part", "movie.mp4.crdownload", "file.zip.download", "work.tmp"]
    temp_names += ["movie.aria2", "UPPER.PART"]
    for name in temp_names:
        _write(tmp_path / name, "temp")
    control = _write(tmp_path / "ubuntu.iso.aria2", "control")
    controlled = _write(tmp_path / "ubuntu.iso", "payload")
    ready = _write(tmp_path / "ready.mp4", "ready")

    result = organize_directory(tmp_path)

    assert result.moved_count == 1
    assert (tmp_path / "视频" / "ready.mp4").read_text(encoding="utf-8") == "ready"
    assert not ready.exists()
    for name in temp_names:
        assert (tmp_path / name).is_file()
    assert control.is_file()
    assert controlled.is_file()
    assert result.skipped_count == len(temp_names) + 2
    reasons = {skip.path.name: skip.reason for skip in result.skipped}
    for name in temp_names:
        assert reasons[name] == REASON_INCOMPLETE
    assert reasons["ubuntu.iso"] == REASON_ARIA2


def test_conflicts_are_renamed_without_overwriting(tmp_path: Path) -> None:
    folder = tmp_path / "文档"
    existing = _write(folder / "report.pdf", "existing")
    existing_alt = _write(folder / "report (1).pdf", "existing 1")
    source = _write(tmp_path / "report.pdf", "new")

    result = organize_directory(tmp_path)

    assert result.moved_count == 1
    assert existing.read_text(encoding="utf-8") == "existing"
    assert existing_alt.read_text(encoding="utf-8") == "existing 1"
    assert (folder / "report (2).pdf").read_text(encoding="utf-8") == "new"
    assert not source.exists()


def test_conflict_keeps_original_extension_case(tmp_path: Path) -> None:
    folder = tmp_path / "图片"
    existing = _write(folder / "Photo.JPG", "existing")
    _write(tmp_path / "Photo.JPG", "new")

    result = organize_directory(tmp_path)

    assert result.moved_count == 1
    assert existing.read_text(encoding="utf-8") == "existing"
    assert (folder / "Photo (1).JPG").read_text(encoding="utf-8") == "new"


def test_category_name_blocked_by_file_is_reported_without_moving(tmp_path: Path) -> None:
    blocker = _write(tmp_path / "文档", "i am a file")
    source = _write(tmp_path / "report.pdf", "report")

    result = organize_directory(tmp_path)

    assert result.moved_count == 0
    assert source.exists()
    reasons = {skip.path.name: skip.reason for skip in result.skipped}
    assert reasons["report.pdf"] == REASON_CATEGORY_BLOCKED
    assert reasons["文档"] == REASON_UNKNOWN
    assert blocker.is_file()


def test_repeated_run_is_idempotent_and_returning_file_is_organized_again(tmp_path: Path) -> None:
    source = _write(tmp_path / "report.pdf", "report")
    first = organize_directory(tmp_path)

    assert first.moved_count == 1
    archived = tmp_path / "文档" / "report.pdf"
    assert archived.read_text(encoding="utf-8") == "report"
    assert not source.exists()
    snapshot = sorted(item.relative_to(tmp_path).as_posix() for item in tmp_path.rglob("*"))

    second = organize_directory(tmp_path)

    assert second.moved_count == 0
    assert second.skipped_count == 0
    assert sorted(item.relative_to(tmp_path).as_posix() for item in tmp_path.rglob("*")) == snapshot

    shutil.move(str(archived), str(source))
    third = organize_directory(tmp_path)

    assert third.moved_count == 1
    assert third.skipped_count == 0
    assert archived.read_text(encoding="utf-8") == "report"
    assert not source.exists()


def test_organize_is_local_and_never_opens_a_socket(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write(tmp_path / "report.pdf", "report")

    def fail_socket(*args: object, **kwargs: object) -> None:
        raise AssertionError("整理过程不应发起网络连接")

    monkeypatch.setattr(socket, "socket", fail_socket)

    result = organize_directory(tmp_path)

    assert result.moved_count == 1


def test_non_directory_root_is_rejected(tmp_path: Path) -> None:
    file_path = _write(tmp_path / "report.pdf", "report")

    with pytest.raises(NotADirectoryError):
        organize_directory(file_path)


def test_default_conflict_policy_is_rename(tmp_path: Path) -> None:
    folder = tmp_path / "文档"
    existing = _write(folder / "report.pdf", "existing")
    _write(tmp_path / "report.pdf", "new")

    result = organize_directory(tmp_path)

    assert result.moved_count == 1
    assert result.moved[0].destination == folder / "report (1).pdf"
    assert result.moved[0].overwritten is False
    assert existing.read_text(encoding="utf-8") == "existing"
    assert (folder / "report (1).pdf").read_text(encoding="utf-8") == "new"


def test_overwrite_policy_replaces_only_the_same_name_target(tmp_path: Path) -> None:
    folder = tmp_path / "文档"
    target = _write(folder / "report.pdf", "old")
    untouched = _write(folder / "other.pdf", "other old")
    source = _write(tmp_path / "report.pdf", "new")

    result = organize_directory(tmp_path, conflict_policy="overwrite")

    assert result.moved_count == 1
    assert result.skipped_count == 0
    assert result.moved[0].destination == target
    assert result.moved[0].overwritten is True
    assert target.read_text(encoding="utf-8") == "new"
    assert untouched.read_text(encoding="utf-8") == "other old"
    assert not source.exists()


def test_overwrite_policy_moves_non_conflicting_files_normally(tmp_path: Path) -> None:
    source = _write(tmp_path / "notes.txt", "notes")

    result = organize_directory(tmp_path, conflict_policy="overwrite")

    assert result.moved_count == 1
    assert result.moved[0].overwritten is False
    assert (tmp_path / "文档" / "notes.txt").read_text(encoding="utf-8") == "notes"
    assert not source.exists()


def test_overwrite_policy_does_not_replace_a_directory(tmp_path: Path) -> None:
    folder = tmp_path / "文档"
    blocker = folder / "report.pdf"
    blocker.mkdir(parents=True)
    inner = _write(blocker / "keep.txt", "keep")
    source = _write(tmp_path / "report.pdf", "new")

    result = organize_directory(tmp_path, conflict_policy="overwrite")

    assert result.moved_count == 0
    assert result.skipped_count == 1
    assert result.skipped[0].path == source
    assert result.skipped[0].reason == REASON_OVERWRITE_BLOCKED
    assert source.read_text(encoding="utf-8") == "new"
    assert inner.read_text(encoding="utf-8") == "keep"
    assert blocker.is_dir()


def test_skip_policy_keeps_conflicting_file_in_place(tmp_path: Path) -> None:
    folder = tmp_path / "图片"
    existing = _write(folder / "photo.jpg", "old")
    source = _write(tmp_path / "photo.jpg", "new")
    other = _write(tmp_path / "new.png", "png")

    result = organize_directory(tmp_path, conflict_policy="skip")

    assert result.moved_count == 1
    assert result.moved[0].source == other
    assert (folder / "new.png").read_text(encoding="utf-8") == "png"
    assert not other.exists()
    assert source.read_text(encoding="utf-8") == "new"
    assert existing.read_text(encoding="utf-8") == "old"
    assert result.skipped_count == 1
    assert result.skipped[0].path == source
    assert result.skipped[0].reason == REASON_CONFLICT_SKIPPED
    assert not (folder / "photo (1).jpg").exists()


@pytest.mark.parametrize("policy", ["rename", "overwrite", "skip"])
def test_repeated_run_is_idempotent_for_each_policy(tmp_path: Path, policy: str) -> None:
    source = _write(tmp_path / "report.pdf", "report")
    first = organize_directory(tmp_path, conflict_policy=policy)

    assert first.moved_count == 1
    archived = tmp_path / "文档" / "report.pdf"
    assert archived.read_text(encoding="utf-8") == "report"

    second = organize_directory(tmp_path, conflict_policy=policy)

    assert second.moved_count == 0
    assert second.skipped_count == 0

    shutil.move(str(archived), str(source))
    third = organize_directory(tmp_path, conflict_policy=policy)

    assert third.moved_count == 1
    assert archived.read_text(encoding="utf-8") == "report"
    assert not source.exists()


@pytest.mark.parametrize("policy", ["rename", "overwrite", "skip"])
def test_organize_writes_no_state_or_record_files(tmp_path: Path, policy: str) -> None:
    _write(tmp_path / "图片" / "photo.jpg", "old")
    _write(tmp_path / "photo.jpg", "new")
    _write(tmp_path / "report.pdf", "report")

    organize_directory(tmp_path, conflict_policy=policy)

    expected_files = {
        "rename": {"图片/photo.jpg", "图片/photo (1).jpg", "文档/report.pdf"},
        "overwrite": {"图片/photo.jpg", "文档/report.pdf"},
        "skip": {"图片/photo.jpg", "photo.jpg", "文档/report.pdf"},
    }[policy]
    files = {
        item.relative_to(tmp_path).as_posix() for item in tmp_path.rglob("*") if item.is_file()
    }
    dirs = {item.relative_to(tmp_path).as_posix() for item in tmp_path.rglob("*") if item.is_dir()}
    assert files == expected_files
    assert dirs == {"图片", "文档"}


def test_invalid_conflict_policy_is_rejected_before_moving(tmp_path: Path) -> None:
    source = _write(tmp_path / "report.pdf", "report")

    with pytest.raises(ValueError, match="冲突策略"):
        organize_directory(tmp_path, conflict_policy="bogus")

    assert list(tmp_path.iterdir()) == [source]


def test_move_failure_does_not_abort_other_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    broken = _write(tmp_path / "broken.pdf", "broken")
    _write(tmp_path / "good.pdf", "good")
    _write(tmp_path / "photo.png", "photo")
    real_move = shutil.move

    def flaky_move(src: str, dst: str, *args: object, **kwargs: object) -> object:
        if Path(src).name == "broken.pdf":
            raise PermissionError("目标不可写")
        return real_move(src, dst, *args, **kwargs)

    monkeypatch.setattr("pouchy.organizer.shutil.move", flaky_move)

    result = organize_directory(tmp_path)

    assert result.moved_count == 2
    assert (tmp_path / "文档" / "good.pdf").read_text(encoding="utf-8") == "good"
    assert (tmp_path / "图片" / "photo.png").read_text(encoding="utf-8") == "photo"
    assert broken.read_text(encoding="utf-8") == "broken"
    assert not (tmp_path / "文档" / "broken.pdf").exists()
    assert result.skipped_count == 1
    assert result.skipped[0].path == broken
    assert result.skipped[0].reason.startswith(REASON_MOVE_FAILED_PREFIX)
    assert "目标不可写" in result.skipped[0].reason


def test_failed_move_cleans_up_destination_copy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = _write(tmp_path / "broken.pdf", "broken")
    folder = tmp_path / "文档"

    def copy_then_fail(src: str, dst: str, *args: object, **kwargs: object) -> None:
        Path(dst).write_text(Path(src).read_text(encoding="utf-8"), encoding="utf-8")
        raise PermissionError("无法删除源文件")

    monkeypatch.setattr("pouchy.organizer.shutil.move", copy_then_fail)

    result = organize_directory(tmp_path)

    assert result.moved_count == 0
    assert result.skipped_count == 1
    assert source.read_text(encoding="utf-8") == "broken"
    assert not (folder / "broken.pdf").exists()
    assert result.skipped[0].reason.startswith(REASON_MOVE_FAILED_PREFIX)


def test_failed_destination_cleanup_is_reported_in_skip_reason(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = _write(tmp_path / "broken.pdf", "broken")
    real_unlink = Path.unlink

    def failing_unlink(self: Path, *args: object, **kwargs: object) -> None:
        if self.name == "broken.pdf" and self.parent.name == "文档":
            raise PermissionError("清理被拒绝")
        real_unlink(self, *args, **kwargs)

    def copy_then_fail(src: str, dst: str, *args: object, **kwargs: object) -> None:
        Path(dst).write_text("stale", encoding="utf-8")
        raise PermissionError("无法删除源文件")

    monkeypatch.setattr("pouchy.organizer.shutil.move", copy_then_fail)
    monkeypatch.setattr(Path, "unlink", failing_unlink)

    result = organize_directory(tmp_path)

    assert result.moved_count == 0
    assert source.exists()
    assert (tmp_path / "文档" / "broken.pdf").read_text(encoding="utf-8") == "stale"
    assert "清理失败" in result.skipped[0].reason


def test_mkdir_failure_does_not_abort_other_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _write(tmp_path / "report.pdf", "report")
    _write(tmp_path / "photo.png", "photo")
    real_mkdir = Path.mkdir

    def flaky_mkdir(self: Path, *args: object, **kwargs: object) -> None:
        if self.parent == tmp_path and self.name == "文档":
            raise PermissionError("无法创建目录")
        real_mkdir(self, *args, **kwargs)

    monkeypatch.setattr(Path, "mkdir", flaky_mkdir)

    result = organize_directory(tmp_path)

    assert result.moved_count == 1
    assert (tmp_path / "图片" / "photo.png").read_text(encoding="utf-8") == "photo"
    assert doc.read_text(encoding="utf-8") == "report"
    assert result.skipped_count == 1
    assert result.skipped[0].path == doc
    assert result.skipped[0].reason.startswith(REASON_MKDIR_FAILED_PREFIX)
    assert "无法创建目录" in result.skipped[0].reason
    assert not (tmp_path / "文档").exists()


def test_overwrite_failure_keeps_existing_target_and_source(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = tmp_path / "文档"
    existing = _write(folder / "report.pdf", "old")
    source = _write(tmp_path / "report.pdf", "new")

    def failing_replace(src: object, dst: object) -> None:
        raise PermissionError("替换被拒绝")

    monkeypatch.setattr("pouchy.organizer.os.replace", failing_replace)

    result = organize_directory(tmp_path, conflict_policy="overwrite")

    assert result.moved_count == 0
    assert result.skipped_count == 1
    assert existing.read_text(encoding="utf-8") == "old"
    assert source.read_text(encoding="utf-8") == "new"
    assert result.skipped[0].path == source
    assert result.skipped[0].reason.startswith(REASON_MOVE_FAILED_PREFIX)
    assert "替换被拒绝" in result.skipped[0].reason
