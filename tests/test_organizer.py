"""单次整理的集成测试（真实临时目录，不依赖真实用户目录）。"""

from __future__ import annotations

import errno
import os
import shutil
import socket
import stat
import tempfile
import types
from pathlib import Path

import pytest

from pouchy.occupancy import OccupancyResult, OccupancyState, degraded_notice, limited_notice
from pouchy.organizer import (
    REASON_ARIA2,
    REASON_ARIA2_INCOMPLETE,
    REASON_ARIA2_UNCONFIRMED,
    REASON_CONFLICT_SKIPPED,
    REASON_CONFLICT_SKIPPED_DIRECTORY,
    REASON_INCOMPLETE,
    REASON_MOVE_FAILED_PREFIX,
    REASON_OCCUPIED,
    REASON_OVERWRITE_BLOCKED,
    REASON_UNKNOWN,
    RootDirectoryError,
    TargetDirectoryError,
    assess_file,
    incomplete_reason,
    organize_directory,
)
from pouchy.rules import Rule, resolve_rules


def _write(path: Path, content: str = "x") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return path


def _aria2_control(
    total_length: int,
    *,
    piece_length: int = 4,
    completed: bool = True,
    in_flight: int = 0,
    bitfield: bytes | None = None,
) -> bytes:
    piece_count = (total_length + piece_length - 1) // piece_length
    bitfield_length = (piece_count + 7) // 8
    if bitfield is None:
        data = bytearray([0xFF] * bitfield_length if completed else [0] * bitfield_length)
        remainder = piece_count % 8
        if completed and remainder:
            data[-1] = (0xFF << (8 - remainder)) & 0xFF
        bitfield = bytes(data)
    assert len(bitfield) == bitfield_length
    return b"".join(
        [
            b"\x00\x01",
            bytes(4),
            (0).to_bytes(4, "big"),
            piece_length.to_bytes(4, "big"),
            total_length.to_bytes(8, "big"),
            (0).to_bytes(8, "big"),
            bitfield_length.to_bytes(4, "big"),
            bitfield,
            in_flight.to_bytes(4, "big"),
        ]
    )


class _OccupancyStub:
    def __init__(
        self,
        state: OccupancyState,
        detail: str = "",
        *,
        only: set[str] | None = None,
        limited: bool = False,
    ) -> None:
        self.state = state
        self.detail = detail
        self.only = only
        self.limited = limited
        self.calls: list[str] = []

    def check(self, path: Path) -> OccupancyResult:
        name = Path(path).name
        self.calls.append(name)
        if self.only is not None and name not in self.only:
            return OccupancyResult(OccupancyState.FREE)
        return OccupancyResult(self.state, self.detail, self.limited)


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
    temp_names += ["movie.aria2", "UPPER.PART", "big.bin.partial", "video.mp4.OPDOWNLOAD"]
    for name in temp_names:
        _write(tmp_path / name, "temp")
    control = _write(tmp_path / "ubuntu.iso.aria2", "control")
    controlled = _write(tmp_path / "ubuntu.iso", "payload")
    ready = _write(tmp_path / "ready.mp4", "ready")

    result = organize_directory(tmp_path, occupancy=_OccupancyStub(OccupancyState.FREE))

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


def test_aria2_controlled_file_waits_until_main_size_reaches_recorded_total(
    tmp_path: Path,
) -> None:
    control = tmp_path / "movie.mkv.aria2"
    control.write_bytes(_aria2_control(10))
    movie = tmp_path / "movie.mkv"
    movie.write_bytes(b"12345")
    _write(tmp_path / "report.pdf", "report")
    detector = _OccupancyStub(OccupancyState.FREE)

    result = organize_directory(tmp_path, occupancy=detector)

    assert [record.source.name for record in result.moved] == ["report.pdf"]
    reasons = {skip.path.name: skip.reason for skip in result.skipped}
    assert reasons["movie.mkv"] == REASON_ARIA2_INCOMPLETE
    assert reasons["movie.mkv.aria2"] == REASON_INCOMPLETE
    assert movie.read_bytes() == b"12345"
    assert control.is_file()
    assert not (tmp_path / "视频").exists()

    movie.write_bytes(b"0123456789")
    second = organize_directory(tmp_path, occupancy=detector)

    assert [record.source.name for record in second.moved] == ["movie.mkv"]
    assert (tmp_path / "视频" / "movie.mkv").read_bytes() == b"0123456789"
    assert not movie.exists()
    assert control.is_file()
    reasons = {skip.path.name: skip.reason for skip in second.skipped}
    assert reasons["movie.mkv.aria2"] == REASON_INCOMPLETE


def test_aria2_main_larger_than_recorded_total_is_organized(tmp_path: Path) -> None:
    control = tmp_path / "movie.mkv.aria2"
    control.write_bytes(_aria2_control(5))
    movie = tmp_path / "movie.mkv"
    movie.write_bytes(b"more than five")

    result = organize_directory(tmp_path, occupancy=_OccupancyStub(OccupancyState.FREE))

    assert [record.source.name for record in result.moved] == ["movie.mkv"]
    assert (tmp_path / "视频" / "movie.mkv").read_bytes() == b"more than five"
    assert control.is_file()


def test_aria2_completed_bitfield_without_in_flight_is_organized_when_occupancy_confirmed(
    tmp_path: Path,
) -> None:
    control = tmp_path / "movie.mkv.aria2"
    control.write_bytes(_aria2_control(10, completed=True, in_flight=0))
    movie = tmp_path / "movie.mkv"
    movie.write_bytes(b"0123456789")

    result = organize_directory(tmp_path, occupancy=_OccupancyStub(OccupancyState.FREE))

    assert [record.source.name for record in result.moved] == ["movie.mkv"]
    assert (tmp_path / "视频" / "movie.mkv").read_bytes() == b"0123456789"
    assert control.is_file()


def test_aria2_preallocated_size_with_unfinished_bitfield_waits(tmp_path: Path) -> None:
    movie = tmp_path / "movie.mkv"
    movie.write_bytes(b"0123456789")
    control = tmp_path / "movie.mkv.aria2"
    control.write_bytes(_aria2_control(10, completed=False, in_flight=0))

    result = organize_directory(tmp_path, occupancy=_OccupancyStub(OccupancyState.FREE))

    assert result.moved == ()
    reasons = {skip.path.name: skip.reason for skip in result.skipped}
    assert reasons["movie.mkv"] == REASON_ARIA2_INCOMPLETE
    assert movie.read_bytes() == b"0123456789"
    assert control.is_file()
    assert not (tmp_path / "视频").exists()


def test_aria2_in_flight_pieces_wait_even_when_bitfield_is_complete(tmp_path: Path) -> None:
    movie = tmp_path / "movie.mkv"
    movie.write_bytes(b"0123456789")
    control = tmp_path / "movie.mkv.aria2"
    control.write_bytes(_aria2_control(10, completed=True, in_flight=1))

    result = organize_directory(tmp_path, occupancy=_OccupancyStub(OccupancyState.FREE))

    assert result.moved == ()
    assert result.skipped[0].reason == REASON_ARIA2_INCOMPLETE
    assert movie.is_file()
    assert control.is_file()


def test_aria2_partial_last_byte_bitfield_waits_until_all_pieces_set(tmp_path: Path) -> None:
    movie = tmp_path / "movie.mkv"
    movie.write_bytes(b"0123456789")
    control = tmp_path / "movie.mkv.aria2"
    # total=10、piece_length=4 时为 3 个分片，末字节最高 3 位全部置位才算完成。
    control.write_bytes(_aria2_control(10, bitfield=b"\xc0"))
    detector = _OccupancyStub(OccupancyState.FREE)

    waiting = organize_directory(tmp_path, occupancy=detector)
    assert waiting.moved == ()
    assert waiting.skipped[0].reason == REASON_ARIA2_INCOMPLETE

    control.write_bytes(_aria2_control(10, bitfield=b"\xe0"))
    done = organize_directory(tmp_path, occupancy=detector)
    assert [record.source.name for record in done.moved] == ["movie.mkv"]
    assert control.is_file()


def test_aria2_control_file_without_main_file_is_not_misoperated(tmp_path: Path) -> None:
    control = tmp_path / "ubuntu.iso.aria2"
    control.write_bytes(_aria2_control(1024))

    result = organize_directory(tmp_path)

    assert result.moved == ()
    assert [(skip.path.name, skip.reason) for skip in result.skipped] == [
        ("ubuntu.iso.aria2", REASON_INCOMPLETE)
    ]
    assert control.is_file()
    assert [item.name for item in tmp_path.iterdir()] == ["ubuntu.iso.aria2"]


def test_aria2_unreadable_control_file_is_skipped_conservatively(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    movie = _write(tmp_path / "movie.mkv", "movie")
    control = tmp_path / "movie.mkv.aria2"
    control.write_bytes(_aria2_control(10))
    _write(tmp_path / "report.pdf", "report")

    def failing_read_control(path: Path) -> object:
        if path == control:
            raise PermissionError("拒绝读取控制文件")
        raise AssertionError("只应读取 movie.mkv.aria2")

    monkeypatch.setattr("pouchy.organizer.read_aria2_control", failing_read_control)

    result = organize_directory(tmp_path, occupancy=_OccupancyStub(OccupancyState.FREE))

    assert [record.source.name for record in result.moved] == ["report.pdf"]
    reasons = {skip.path.name: skip.reason for skip in result.skipped}
    assert reasons["movie.mkv"] == REASON_ARIA2
    assert movie.read_text(encoding="utf-8") == "movie"
    assert control.is_file()


def test_occupied_file_is_skipped_while_other_files_are_organized(tmp_path: Path) -> None:
    report = _write(tmp_path / "report.pdf", "report")
    _write(tmp_path / "photo.jpg", "photo")
    detector = _OccupancyStub(OccupancyState.BUSY, only={"report.pdf"})

    result = organize_directory(tmp_path, occupancy=detector)

    assert [record.source.name for record in result.moved] == ["photo.jpg"]
    assert [(skip.path.name, skip.reason) for skip in result.skipped] == [
        ("report.pdf", REASON_OCCUPIED)
    ]
    assert report.is_file()
    assert not (tmp_path / "文档").exists()
    assert result.notices == ()
    assert sorted(detector.calls) == ["photo.jpg", "report.pdf"]


def test_occupied_file_is_organized_on_next_run_after_release(tmp_path: Path) -> None:
    report = _write(tmp_path / "report.pdf", "report")
    detector = _OccupancyStub(OccupancyState.BUSY, only={"report.pdf"})

    first = organize_directory(tmp_path, occupancy=detector)
    assert first.moved == ()
    assert first.skipped[0].reason == REASON_OCCUPIED
    assert report.is_file()

    detector.state = OccupancyState.FREE
    second = organize_directory(tmp_path, occupancy=detector)
    assert [record.source.name for record in second.moved] == ["report.pdf"]
    assert (tmp_path / "文档" / "report.pdf").read_text(encoding="utf-8") == "report"


def test_degraded_occupancy_keeps_conservative_checks_and_reports_notice(
    tmp_path: Path,
) -> None:
    _write(tmp_path / "report.pdf", "report")
    _write(tmp_path / "photo.jpg", "photo")
    waiting = tmp_path / "movie.mkv"
    waiting.write_bytes(b"12345")
    (tmp_path / "movie.mkv.aria2").write_bytes(_aria2_control(10))
    # prealloc 场景：主文件大小已等于记录的总长度、bitfield 也已置位，但占用检测降级时
    # 无法确认文件空闲，仍须按基线保守等待。
    preallocated = tmp_path / "clip.mp4"
    preallocated.write_bytes(b"0123456789")
    (tmp_path / "clip.mp4.aria2").write_bytes(_aria2_control(10))
    _write(tmp_path / "download.part", "partial")
    detector = _OccupancyStub(OccupancyState.UNKNOWN, "未找到 lsof 命令")

    result = organize_directory(tmp_path, occupancy=detector)

    assert sorted(record.source.name for record in result.moved) == [
        "photo.jpg",
        "report.pdf",
    ]
    reasons = {skip.path.name: skip.reason for skip in result.skipped}
    assert reasons["movie.mkv"] == REASON_ARIA2_UNCONFIRMED
    assert reasons["clip.mp4"] == REASON_ARIA2_UNCONFIRMED
    assert reasons["download.part"] == REASON_INCOMPLETE
    assert waiting.read_bytes() == b"12345"
    assert preallocated.read_bytes() == b"0123456789"
    assert not (tmp_path / "视频").exists()
    assert result.notices == (degraded_notice("未找到 lsof 命令"),)


def test_limited_occupancy_waits_for_aria2_file_and_reports_limited_notice(
    tmp_path: Path,
) -> None:
    _write(tmp_path / "report.pdf", "report")
    movie = tmp_path / "movie.mkv"
    movie.write_bytes(b"0123456789")
    control = tmp_path / "movie.mkv.aria2"
    control.write_bytes(_aria2_control(10, completed=True, in_flight=0))
    detector = _OccupancyStub(OccupancyState.FREE, "2 个进程的文件描述符不可读", limited=True)

    result = organize_directory(tmp_path, occupancy=detector)

    assert [record.source.name for record in result.moved] == ["report.pdf"]
    reasons = {skip.path.name: skip.reason for skip in result.skipped}
    assert reasons == {
        "movie.mkv": REASON_ARIA2_UNCONFIRMED,
        "movie.mkv.aria2": REASON_INCOMPLETE,
    }
    assert movie.read_bytes() == b"0123456789"
    assert control.is_file()
    assert not (tmp_path / "视频").exists()
    assert result.notices == (limited_notice("2 个进程的文件描述符不可读"),)


def test_assess_file_surfaces_occupancy_state_and_degradation(tmp_path: Path) -> None:
    report = _write(tmp_path / "report.pdf", "report")

    busy = assess_file(tmp_path, report, occupancy=_OccupancyStub(OccupancyState.BUSY))
    assert busy.reason == REASON_OCCUPIED
    assert busy.notices == ()
    assert incomplete_reason(tmp_path, report, occupancy=_OccupancyStub(OccupancyState.BUSY)) == (
        REASON_OCCUPIED
    )

    degraded = assess_file(
        tmp_path, report, occupancy=_OccupancyStub(OccupancyState.UNKNOWN, "lsof 缺失")
    )
    assert degraded.reason is None
    assert degraded.notices == (degraded_notice("lsof 缺失"),)
    assert (
        incomplete_reason(tmp_path, report, occupancy=_OccupancyStub(OccupancyState.FREE)) is None
    )


def test_assess_file_degrades_when_detector_raises(tmp_path: Path) -> None:
    report = _write(tmp_path / "report.pdf", "report")

    class _BrokenDetector:
        def check(self, path: Path) -> OccupancyResult:
            raise RuntimeError("平台接口不可用")

    assessment = assess_file(tmp_path, report, occupancy=_BrokenDetector())
    assert assessment.reason is None
    assert len(assessment.notices) == 1
    assert "平台接口不可用" in assessment.notices[0]
    assert "降级" in assessment.notices[0]
    result = organize_directory(tmp_path, occupancy=_BrokenDetector())
    assert [record.source.name for record in result.moved] == ["report.pdf"]
    assert len(result.notices) == 1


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


def test_target_path_blocked_by_file_raises_and_moves_nothing(tmp_path: Path) -> None:
    blocker = _write(tmp_path / "文档", "i am a file")
    source = _write(tmp_path / "report.pdf", "report")
    _write(tmp_path / "photo.jpg", "photo")

    with pytest.raises(TargetDirectoryError) as exc_info:
        organize_directory(tmp_path)

    message = str(exc_info.value)
    assert "无法创建目标目录" in message
    assert "已被同名非文件夹项占用" in message
    assert source.read_text(encoding="utf-8") == "report"
    assert (tmp_path / "photo.jpg").read_text(encoding="utf-8") == "photo"
    assert blocker.read_text(encoding="utf-8") == "i am a file"
    files = sorted(
        item.relative_to(tmp_path).as_posix() for item in tmp_path.rglob("*") if item.is_file()
    )
    assert files == ["photo.jpg", "report.pdf", "文档"]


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


def test_unreadable_root_raises_and_moves_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    downloads = tmp_path / "downloads"
    source = _write(downloads / "report.pdf", "report")
    _write(downloads / "photo.jpg", "photo")
    real_iterdir = Path.iterdir

    def failing_iterdir(self: Path) -> object:
        if self == downloads:
            raise PermissionError("拒绝访问")
        return real_iterdir(self)

    monkeypatch.setattr(Path, "iterdir", failing_iterdir)

    with pytest.raises(RootDirectoryError) as exc_info:
        organize_directory(downloads)

    message = str(exc_info.value)
    assert "无法读取整理目录" in message
    assert str(downloads) in message
    assert "拒绝访问" in message
    assert sorted(os.listdir(downloads)) == ["photo.jpg", "report.pdf"]
    assert source.read_text(encoding="utf-8") == "report"
    assert not (downloads / "文档").exists()
    assert not (downloads / "图片").exists()


def test_root_is_dir_permission_error_raises_root_directory_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    downloads = tmp_path / "downloads"
    source = _write(downloads / "report.pdf", "report")
    real_is_dir = Path.is_dir

    def failing_is_dir(self: Path, *args: object, **kwargs: object) -> bool:
        if self == downloads:
            raise PermissionError("无法访问父目录")
        return real_is_dir(self, *args, **kwargs)

    monkeypatch.setattr(Path, "is_dir", failing_is_dir)

    with pytest.raises(RootDirectoryError) as exc_info:
        organize_directory(downloads)

    message = str(exc_info.value)
    assert "无法读取整理目录" in message
    assert str(downloads) in message
    assert "无法访问父目录" in message
    assert source.read_text(encoding="utf-8") == "report"
    assert not (downloads / "文档").exists()


def test_entry_is_file_permission_error_raises_root_directory_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    downloads = tmp_path / "downloads"
    source = _write(downloads / "report.pdf", "report")
    photo = _write(downloads / "photo.jpg", "photo")
    real_is_file = Path.is_file

    def failing_is_file(self: Path, *args: object, **kwargs: object) -> bool:
        if self == source:
            raise PermissionError("无法读取条目属性")
        return real_is_file(self, *args, **kwargs)

    monkeypatch.setattr(Path, "is_file", failing_is_file)

    with pytest.raises(RootDirectoryError) as exc_info:
        organize_directory(downloads)

    message = str(exc_info.value)
    assert "无法读取整理目录" in message
    assert str(downloads) in message
    assert "无法读取条目属性" in message
    assert source.read_text(encoding="utf-8") == "report"
    assert photo.read_text(encoding="utf-8") == "photo"
    assert not (downloads / "文档").exists()
    assert not (downloads / "图片").exists()


def test_aria2_check_permission_error_raises_root_directory_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    downloads = tmp_path / "downloads"
    source = _write(downloads / "report.pdf", "report")
    photo = _write(downloads / "photo.jpg", "photo")
    aria2_path = downloads / "report.pdf.aria2"
    real_exists = Path.exists

    def failing_exists(self: Path, *args: object, **kwargs: object) -> bool:
        if self == aria2_path:
            raise PermissionError("无法检查控制文件")
        return real_exists(self, *args, **kwargs)

    monkeypatch.setattr(Path, "exists", failing_exists)

    with pytest.raises(RootDirectoryError) as exc_info:
        organize_directory(downloads)

    message = str(exc_info.value)
    assert "无法读取整理目录" in message
    assert str(downloads) in message
    assert "无法检查控制文件" in message
    assert source.read_text(encoding="utf-8") == "report"
    assert photo.read_text(encoding="utf-8") == "photo"
    assert not (downloads / "文档").exists()
    assert not (downloads / "图片").exists()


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
    assert list(folder.glob(".pouchy-overwrite-*")) == []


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


def test_skip_policy_reports_folder_when_conflict_is_directory(tmp_path: Path) -> None:
    folder = tmp_path / "图片"
    target_dir = folder / "photo.jpg"
    target_dir.mkdir(parents=True)
    keep = _write(target_dir / "keep.png", "keep")
    source = _write(tmp_path / "photo.jpg", "new")

    result = organize_directory(tmp_path, conflict_policy="skip")

    assert result.moved_count == 0
    assert result.skipped_count == 1
    assert result.skipped[0].path == source
    assert result.skipped[0].reason == REASON_CONFLICT_SKIPPED_DIRECTORY
    assert "同名文件夹" in result.skipped[0].reason
    assert source.read_text(encoding="utf-8") == "new"
    assert keep.read_text(encoding="utf-8") == "keep"
    assert target_dir.is_dir()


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
    real_rename = os.rename

    def flaky_rename(src: object, dst: object) -> None:
        if Path(src).name == "broken.pdf":
            raise PermissionError("目标不可写")
        real_rename(src, dst)

    monkeypatch.setattr("pouchy.organizer.os.rename", flaky_rename)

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
    destination = folder / "broken.pdf"
    real_rename = os.rename
    real_unlink = Path.unlink

    def cross_device_rename(src: object, dst: object) -> None:
        if Path(src) == source:
            raise OSError(errno.EXDEV, "Invalid cross-device link")
        real_rename(src, dst)

    def failing_source_unlink(self: Path, *args: object, **kwargs: object) -> None:
        if self == source:
            raise PermissionError("无法删除源文件")
        real_unlink(self, *args, **kwargs)

    monkeypatch.setattr("pouchy.organizer.os.rename", cross_device_rename)
    monkeypatch.setattr(Path, "unlink", failing_source_unlink)

    result = organize_directory(tmp_path)

    assert result.moved_count == 0
    assert result.skipped_count == 1
    assert source.read_text(encoding="utf-8") == "broken"
    assert not destination.exists()
    assert result.skipped[0].reason.startswith(REASON_MOVE_FAILED_PREFIX)
    assert "无法删除源文件" in result.skipped[0].reason
    assert sorted(item.name for item in folder.iterdir() if item.is_file()) == []


def test_failed_destination_cleanup_is_reported_in_skip_reason(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = _write(tmp_path / "broken.pdf", "broken")
    destination = tmp_path / "文档" / "broken.pdf"
    real_rename = os.rename
    real_unlink = Path.unlink

    def failing_unlink(self: Path, *args: object, **kwargs: object) -> None:
        if self == source:
            raise PermissionError("无法删除源文件")
        if self == destination:
            raise PermissionError("清理被拒绝")
        real_unlink(self, *args, **kwargs)

    def cross_device_rename(src: object, dst: object) -> None:
        if Path(src) == source:
            raise OSError(errno.EXDEV, "Invalid cross-device link")
        real_rename(src, dst)

    monkeypatch.setattr("pouchy.organizer.os.rename", cross_device_rename)
    monkeypatch.setattr(Path, "unlink", failing_unlink)

    result = organize_directory(tmp_path)

    assert result.moved_count == 0
    assert source.exists()
    assert destination.read_text(encoding="utf-8") == "broken"
    assert "清理失败" in result.skipped[0].reason
    assert "清理被拒绝" in result.skipped[0].reason


def test_failed_move_keeps_different_concurrent_destination_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = _write(tmp_path / "broken.pdf", "broken")
    folder = tmp_path / "文档"
    destination = folder / "broken.pdf"
    real_rename = os.rename
    real_unlink = Path.unlink

    def cross_device_rename(src: object, dst: object) -> None:
        if Path(src) == source:
            raise OSError(errno.EXDEV, "Invalid cross-device link")
        real_rename(src, dst)

    def racing_unlink(self: Path, *args: object, **kwargs: object) -> None:
        if self == source:
            destination.write_text("written by another process", encoding="utf-8")
            raise PermissionError("无法移动")
        real_unlink(self, *args, **kwargs)

    monkeypatch.setattr("pouchy.organizer.os.rename", cross_device_rename)
    monkeypatch.setattr(Path, "unlink", racing_unlink)

    result = organize_directory(tmp_path)

    assert result.moved_count == 0
    assert result.skipped_count == 1
    assert source.read_text(encoding="utf-8") == "broken"
    assert destination.read_text(encoding="utf-8") == "written by another process"
    assert "未清理以避免误删" in result.skipped[0].reason
    assert "无法移动" in result.skipped[0].reason


def test_cross_device_move_copies_content_and_removes_source(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = _write(tmp_path / "report.pdf", "report")
    destination = tmp_path / "文档" / "report.pdf"
    _patch_cross_device_rename(monkeypatch, source)

    result = organize_directory(tmp_path)

    assert result.moved_count == 1
    assert result.skipped_count == 0
    assert destination.read_text(encoding="utf-8") == "report"
    assert not source.exists()
    assert sorted(item.name for item in (tmp_path / "文档").iterdir()) == ["report.pdf"]


def test_cross_device_move_copy_failure_cleans_owned_placeholder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = _write(tmp_path / "report.pdf", "report")
    destination = tmp_path / "文档" / "report.pdf"
    _patch_cross_device_rename(monkeypatch, source)

    def failing_copy(src_file: object, dst_file: object, *args: object, **kwargs: object) -> None:
        dst_file.write(b"partial")  # type: ignore[attr-defined]
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr("pouchy.organizer.shutil.copyfileobj", failing_copy)

    result = organize_directory(tmp_path)

    assert result.moved_count == 0
    assert result.skipped_count == 1
    assert source.read_text(encoding="utf-8") == "report"
    assert not destination.exists()
    assert list((tmp_path / "文档").iterdir()) == []
    reason = result.skipped[0].reason
    assert reason.startswith(REASON_MOVE_FAILED_PREFIX)
    assert "No space left on device" in reason


def _patch_fake_symlink(
    monkeypatch: pytest.MonkeyPatch,
    source: Path,
    *,
    target: str = "linked-target",
    creation_error: OSError | None = None,
) -> list[tuple[str, Path]]:
    """用普通标记文件模拟符号链接，避免测试依赖平台的创建链接权限。"""
    calls: list[tuple[str, Path]] = []
    fake_stats: dict[Path, object] = {}
    real_is_symlink = Path.is_symlink
    real_lstat = os.lstat
    real_readlink = os.readlink

    def fake_is_symlink(self: Path) -> bool:
        if self == source or self in fake_stats:
            return True
        return real_is_symlink(self)

    def fake_symlink(link_target: str, dst: object, *args: object, **kwargs: object) -> None:
        path = Path(dst)
        calls.append((link_target, path))
        if creation_error is not None:
            raise creation_error
        if path.exists() or path.is_symlink():
            raise FileExistsError(errno.EEXIST, "File exists", str(path))
        path.write_text(link_target, encoding="utf-8")
        info = real_lstat(path)
        fake_stats[path] = types.SimpleNamespace(
            st_mode=stat.S_IFLNK | 0o777,
            st_dev=info.st_dev,
            st_ino=info.st_ino,
            st_size=len(link_target.encode("utf-8")),
            st_mtime_ns=info.st_mtime_ns,
        )

    def fake_lstat(path: object, *args: object, **kwargs: object) -> object:
        if isinstance(path, (str, os.PathLike)):
            fake_path = Path(path)
            if fake_path in fake_stats:
                return fake_stats[fake_path]
        return real_lstat(path, *args, **kwargs)

    def fake_readlink(path: object) -> str:
        if Path(path) == source:
            return target
        return real_readlink(path)

    monkeypatch.setattr(Path, "is_symlink", fake_is_symlink)
    monkeypatch.setattr("pouchy.organizer.os.lstat", fake_lstat)
    monkeypatch.setattr("pouchy.organizer.os.readlink", fake_readlink)
    monkeypatch.setattr("pouchy.organizer.os.symlink", fake_symlink)
    return calls


def test_cross_device_move_preserves_symlink_without_copying_target(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = _write(tmp_path / "link.pdf", "payload")
    destination = tmp_path / "文档" / "link.pdf"
    _patch_cross_device_rename(monkeypatch, source)
    calls = _patch_fake_symlink(monkeypatch, source, target="real-target.pdf")

    result = organize_directory(tmp_path)

    assert result.moved_count == 1
    assert result.skipped_count == 0
    assert calls == [("real-target.pdf", destination)]
    assert not source.exists()
    assert destination.read_text(encoding="utf-8") == "real-target.pdf"


def test_cross_device_symlink_move_does_not_overwrite_existing_destination(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = _write(tmp_path / "link.pdf", "payload")
    destination = tmp_path / "文档" / "link.pdf"
    _patch_cross_device_rename(monkeypatch, source)
    calls = _patch_fake_symlink(monkeypatch, source, target="real-target.pdf")
    fake_readlink = os.readlink

    def racing_readlink(path: object) -> str:
        if Path(path) == source:
            # 另一进程在路径选择之后、创建链接之前放下同名项。
            destination.write_text("keep", encoding="utf-8")
        return fake_readlink(path)

    monkeypatch.setattr("pouchy.organizer.os.readlink", racing_readlink)

    result = organize_directory(tmp_path)

    assert result.moved_count == 0
    assert result.skipped_count == 1
    assert calls == [("real-target.pdf", destination)]
    assert source.read_text(encoding="utf-8") == "payload"
    assert destination.read_text(encoding="utf-8") == "keep"
    assert result.skipped[0].reason.startswith(REASON_MOVE_FAILED_PREFIX)
    assert "未覆盖" in result.skipped[0].reason


def test_cross_device_symlink_creation_failure_keeps_source(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = _write(tmp_path / "link.pdf", "payload")
    destination = tmp_path / "文档" / "link.pdf"
    _patch_cross_device_rename(monkeypatch, source)
    calls = _patch_fake_symlink(
        monkeypatch,
        source,
        target="real-target.pdf",
        creation_error=PermissionError("无法创建符号链接"),
    )

    result = organize_directory(tmp_path)

    assert result.moved_count == 0
    assert result.skipped_count == 1
    assert calls == [("real-target.pdf", destination)]
    assert source.read_text(encoding="utf-8") == "payload"
    assert not destination.exists()
    assert "无法创建符号链接" in result.skipped[0].reason


def test_cross_device_symlink_move_cleans_up_owned_link_after_source_unlink_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = _write(tmp_path / "link.pdf", "payload")
    destination = tmp_path / "文档" / "link.pdf"
    _patch_cross_device_rename(monkeypatch, source)
    _patch_fake_symlink(monkeypatch, source, target="real-target.pdf")
    real_unlink = Path.unlink

    def failing_source_unlink(self: Path, *args: object, **kwargs: object) -> None:
        if self == source:
            raise PermissionError("无法删除源链接")
        real_unlink(self, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", failing_source_unlink)

    result = organize_directory(tmp_path)

    assert result.moved_count == 0
    assert result.skipped_count == 1
    assert source.read_text(encoding="utf-8") == "payload"
    assert not destination.exists()
    assert "无法删除源链接" in result.skipped[0].reason


def test_cross_device_symlink_cleanup_failure_reports_both_and_continues_other_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = _write(tmp_path / "link.pdf", "payload")
    _write(tmp_path / "good.pdf", "good")
    destination = tmp_path / "文档" / "link.pdf"
    _patch_cross_device_rename(monkeypatch, source)
    _patch_fake_symlink(monkeypatch, source, target="real-target.pdf")
    real_unlink = Path.unlink

    def failing_unlink(self: Path, *args: object, **kwargs: object) -> None:
        if self == source:
            raise PermissionError("无法删除源链接")
        if self == destination:
            raise PermissionError("清理被拒绝")
        real_unlink(self, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", failing_unlink)

    result = organize_directory(tmp_path)

    assert result.moved_count == 1
    assert result.skipped_count == 1
    assert (tmp_path / "文档" / "good.pdf").read_text(encoding="utf-8") == "good"
    assert source.read_text(encoding="utf-8") == "payload"
    assert destination.read_text(encoding="utf-8") == "real-target.pdf"
    reason = result.skipped[0].reason
    assert reason.startswith(REASON_MOVE_FAILED_PREFIX)
    assert "无法删除源链接" in reason
    assert "目标处残留文件清理失败" in reason
    assert "清理被拒绝" in reason


def test_failed_move_keeps_identical_concurrent_destination_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = _write(tmp_path / "broken.pdf", "same content")
    destination = tmp_path / "文档" / "broken.pdf"
    _patch_cross_device_rename(monkeypatch, source)
    real_unlink = Path.unlink

    def racing_unlink(self: Path, *args: object, **kwargs: object) -> None:
        if self == source:
            # 另一进程在本次副本与清理之间替换目标，内容与源文件完全相同。
            destination.unlink()
            destination.write_text("same content", encoding="utf-8")
            raise PermissionError("无法删除源文件")
        real_unlink(self, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", racing_unlink)

    result = organize_directory(tmp_path)

    assert result.moved_count == 0
    assert result.skipped_count == 1
    assert source.read_text(encoding="utf-8") == "same content"
    assert destination.read_text(encoding="utf-8") == "same content"
    assert "未清理以避免误删" in result.skipped[0].reason
    assert "无法删除源文件" in result.skipped[0].reason


def test_failed_move_keeps_identical_in_place_rewritten_destination(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = _write(tmp_path / "broken.pdf", "same content")
    destination = tmp_path / "文档" / "broken.pdf"
    _patch_cross_device_rename(monkeypatch, source)
    real_unlink = Path.unlink

    def racing_unlink(self: Path, *args: object, **kwargs: object) -> None:
        if self == source:
            destination.write_text("same content", encoding="utf-8")
            written_ns = destination.stat().st_mtime_ns + 1_000_000_000
            os.utime(destination, ns=(written_ns, written_ns))
            raise PermissionError("无法删除源文件")
        real_unlink(self, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", racing_unlink)

    result = organize_directory(tmp_path)

    assert result.moved_count == 0
    assert result.skipped_count == 1
    assert source.read_text(encoding="utf-8") == "same content"
    assert destination.read_text(encoding="utf-8") == "same content"
    assert "未清理以避免误删" in result.skipped[0].reason


def test_move_failure_keeps_same_content_destination_created_by_other_process(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = _write(tmp_path / "report.pdf", "same")
    destination = tmp_path / "文档" / "report.pdf"
    real_open = os.open
    _patch_cross_device_rename(monkeypatch, source)

    def racing_open(path: object, flags: int, *args: object, **kwargs: object) -> int:
        if Path(path) == destination and flags & os.O_EXCL:
            # 另一进程在本次独占创建目标之前，先放下了内容相同的同名文件。
            descriptor = real_open(
                destination,
                os.O_WRONLY | os.O_CREAT | getattr(os, "O_BINARY", 0),
                0o666,
            )
            os.write(descriptor, b"same")
            os.close(descriptor)
        return real_open(path, flags, *args, **kwargs)

    monkeypatch.setattr("pouchy.organizer.os.open", racing_open)

    result = organize_directory(tmp_path)

    assert result.moved_count == 0
    assert result.skipped_count == 1
    assert source.read_text(encoding="utf-8") == "same"
    assert destination.read_text(encoding="utf-8") == "same"
    assert result.skipped[0].reason.startswith(REASON_MOVE_FAILED_PREFIX)
    assert "未覆盖" in result.skipped[0].reason
    assert sorted(item.name for item in (tmp_path / "文档").iterdir()) == ["report.pdf"]


def test_cleanup_failure_does_not_abort_other_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    broken = _write(tmp_path / "broken.pdf", "broken")
    _write(tmp_path / "good.pdf", "good")
    _write(tmp_path / "photo.png", "photo")
    destination = tmp_path / "文档" / "broken.pdf"
    _patch_cross_device_rename(monkeypatch, broken)
    real_unlink = Path.unlink

    def failing_unlink(self: Path, *args: object, **kwargs: object) -> None:
        if self == broken:
            raise PermissionError("无法删除源文件")
        if self == destination:
            raise PermissionError("清理被拒绝")
        real_unlink(self, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", failing_unlink)

    result = organize_directory(tmp_path)

    assert result.moved_count == 2
    assert result.skipped_count == 1
    assert (tmp_path / "文档" / "good.pdf").read_text(encoding="utf-8") == "good"
    assert (tmp_path / "图片" / "photo.png").read_text(encoding="utf-8") == "photo"
    assert broken.read_text(encoding="utf-8") == "broken"
    assert destination.read_text(encoding="utf-8") == "broken"
    reason = result.skipped[0].reason
    assert reason.startswith(REASON_MOVE_FAILED_PREFIX)
    assert "移动失败：" in reason
    assert "清理失败" in reason
    assert "清理被拒绝" in reason


def test_copy_and_cleanup_failure_reports_both_and_continues_other_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    broken = _write(tmp_path / "broken.pdf", "broken")
    _write(tmp_path / "good.pdf", "good")
    destination = tmp_path / "文档" / "broken.pdf"
    _patch_cross_device_rename(monkeypatch, broken)
    real_unlink = Path.unlink

    def failing_copy(src_file: object, dst_file: object, *args: object, **kwargs: object) -> None:
        raise OSError(errno.ENOSPC, "No space left on device")

    def failing_unlink(self: Path, *args: object, **kwargs: object) -> None:
        if self == destination:
            raise PermissionError("清理被拒绝")
        real_unlink(self, *args, **kwargs)

    monkeypatch.setattr("pouchy.organizer.shutil.copyfileobj", failing_copy)
    monkeypatch.setattr(Path, "unlink", failing_unlink)

    result = organize_directory(tmp_path)

    assert result.moved_count == 1
    assert result.skipped_count == 1
    assert (tmp_path / "文档" / "good.pdf").read_text(encoding="utf-8") == "good"
    assert broken.read_text(encoding="utf-8") == "broken"
    assert destination.exists()
    reason = result.skipped[0].reason
    assert reason.startswith(REASON_MOVE_FAILED_PREFIX)
    assert "No space left on device" in reason
    assert "目标处残留文件清理失败" in reason
    assert "清理被拒绝" in reason


def test_cleanup_reports_no_cleanup_failure_when_target_already_gone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = _write(tmp_path / "broken.pdf", "same")
    destination = tmp_path / "文档" / "broken.pdf"
    _patch_cross_device_rename(monkeypatch, source)
    real_unlink = Path.unlink

    def racing_unlink(self: Path, *args: object, **kwargs: object) -> None:
        if self == source:
            destination.unlink()
            raise PermissionError("无法删除源文件")
        real_unlink(self, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", racing_unlink)

    result = organize_directory(tmp_path)

    assert result.moved_count == 0
    assert result.skipped_count == 1
    assert source.read_text(encoding="utf-8") == "same"
    assert not destination.exists()
    reason = result.skipped[0].reason
    assert reason.startswith(REASON_MOVE_FAILED_PREFIX)
    assert "无法删除源文件" in reason
    assert "清理失败" not in reason
    assert "未清理以避免误删" not in reason


def test_failed_move_keeps_concurrent_directory_with_same_content(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = _write(tmp_path / "broken.pdf", "same content")
    destination = tmp_path / "文档" / "broken.pdf"
    _patch_cross_device_rename(monkeypatch, source)
    real_unlink = Path.unlink

    def racing_unlink(self: Path, *args: object, **kwargs: object) -> None:
        if self == source:
            destination.unlink()
            destination.mkdir()
            (destination / "inner.txt").write_text("same content", encoding="utf-8")
            raise PermissionError("无法删除源文件")
        real_unlink(self, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", racing_unlink)

    result = organize_directory(tmp_path)

    assert result.moved_count == 0
    assert result.skipped_count == 1
    assert source.read_text(encoding="utf-8") == "same content"
    assert destination.is_dir()
    assert (destination / "inner.txt").read_text(encoding="utf-8") == "same content"
    reason = result.skipped[0].reason
    assert "未清理以避免误删" in reason
    assert "清理失败" not in reason
    assert "无法删除源文件" in reason


def test_failed_move_keeps_concurrent_symlink_with_same_content(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = _write(tmp_path / "broken.pdf", "same content")
    linked_target = _write(tmp_path / "linked" / "linked.pdf", "same content")
    destination = tmp_path / "文档" / "broken.pdf"
    _patch_cross_device_rename(monkeypatch, source)
    real_unlink = Path.unlink
    real_lstat = os.lstat
    replacement_stats: dict[Path, object] = {}

    def racing_unlink(self: Path, *args: object, **kwargs: object) -> None:
        if self == source:
            # 用标记文件加伪造的 lstat 模拟另一进程把目标替换成指向同内容文件的链接。
            destination.unlink()
            destination.write_text("same content", encoding="utf-8")
            info = real_lstat(destination)
            replacement_stats[destination] = types.SimpleNamespace(
                st_mode=stat.S_IFLNK | 0o777,
                st_dev=info.st_dev,
                st_ino=info.st_ino,
                st_size=len(b"same content"),
                st_mtime_ns=info.st_mtime_ns,
            )
            raise PermissionError("无法删除源文件")
        real_unlink(self, *args, **kwargs)

    def fake_lstat(path: object, *args: object, **kwargs: object) -> object:
        if isinstance(path, (str, os.PathLike)):
            fake_path = Path(path)
            if fake_path in replacement_stats:
                return replacement_stats[fake_path]
        return real_lstat(path, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", racing_unlink)
    monkeypatch.setattr("pouchy.organizer.os.lstat", fake_lstat)

    result = organize_directory(tmp_path)

    assert result.moved_count == 0
    assert result.skipped_count == 1
    assert source.read_text(encoding="utf-8") == "same content"
    assert destination.read_text(encoding="utf-8") == "same content"
    assert linked_target.read_text(encoding="utf-8") == "same content"
    reason = result.skipped[0].reason
    assert "未清理以避免误删" in reason
    assert "清理失败" not in reason
    assert "无法删除源文件" in reason


def test_cleanup_lstat_permission_error_is_reported_and_target_preserved(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = _write(tmp_path / "broken.pdf", "broken")
    destination = tmp_path / "文档" / "broken.pdf"
    _patch_cross_device_rename(monkeypatch, source)
    real_unlink = Path.unlink
    real_lstat = os.lstat

    def failing_source_unlink(self: Path, *args: object, **kwargs: object) -> None:
        if self == source:
            raise PermissionError("无法删除源文件")
        real_unlink(self, *args, **kwargs)

    def failing_lstat(path: object, *args: object, **kwargs: object) -> object:
        if isinstance(path, (str, os.PathLike)) and Path(path) == destination:
            raise PermissionError("无法检查残留")
        return real_lstat(path, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", failing_source_unlink)
    monkeypatch.setattr("pouchy.organizer.os.lstat", failing_lstat)

    result = organize_directory(tmp_path)

    assert result.moved_count == 0
    assert result.skipped_count == 1
    assert source.read_text(encoding="utf-8") == "broken"
    assert destination.read_text(encoding="utf-8") == "broken"
    reason = result.skipped[0].reason
    assert reason.startswith(REASON_MOVE_FAILED_PREFIX)
    assert "无法删除源文件" in reason
    assert "目标处残留文件清理失败" in reason
    assert "无法检查残留" in reason


def test_target_directory_creation_failure_aborts_before_moving_any_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write(tmp_path / "report.pdf", "report")
    _write(tmp_path / "photo.png", "photo")
    real_mkdir = Path.mkdir

    def flaky_mkdir(self: Path, *args: object, **kwargs: object) -> None:
        if self.parent == tmp_path and self.name == "文档":
            raise PermissionError("无法创建目录")
        real_mkdir(self, *args, **kwargs)

    monkeypatch.setattr(Path, "mkdir", flaky_mkdir)

    with pytest.raises(TargetDirectoryError) as exc_info:
        organize_directory(tmp_path)

    message = str(exc_info.value)
    assert "无法创建目标目录" in message
    assert "无法创建目录" in message
    files = sorted(
        item.relative_to(tmp_path).as_posix() for item in tmp_path.rglob("*") if item.is_file()
    )
    assert files == ["photo.png", "report.pdf"]
    assert not any((tmp_path / "图片").glob("*"))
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


def test_unwritable_target_directory_aborts_before_moving_any_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    downloads = tmp_path / "downloads"
    downloads.mkdir()
    external = tmp_path / "external"
    external.mkdir()
    _write(downloads / "report.pdf", "report")
    _write(downloads / "photo.jpg", "photo")
    rules = resolve_rules((Rule(category="外部PDF", extensions=(".pdf",), target=str(external)),))
    real_mkstemp = tempfile.mkstemp

    def flaky_mkstemp(*args: object, **kwargs: object) -> tuple[int, str]:
        directory = kwargs.get("dir")
        if directory is not None and Path(directory) == external:
            raise PermissionError("目标目录不可写")
        return real_mkstemp(*args, **kwargs)

    monkeypatch.setattr("pouchy.organizer.tempfile.mkstemp", flaky_mkstemp)

    with pytest.raises(TargetDirectoryError) as exc_info:
        organize_directory(downloads, rules=rules)

    assert "目标目录不可写" in str(exc_info.value)
    files = sorted(
        item.relative_to(downloads).as_posix() for item in downloads.rglob("*") if item.is_file()
    )
    assert files == ["photo.jpg", "report.pdf"]
    assert not any(external.iterdir())


def test_runtime_target_equal_to_download_root_is_rejected(tmp_path: Path) -> None:
    _write(tmp_path / "report.pdf", "report")
    rules = (Rule(category="根目录", extensions=(".pdf",), target=str(tmp_path)),)

    with pytest.raises(TargetDirectoryError, match="目标目录不能是下载目录本身"):
        organize_directory(tmp_path, rules=rules)

    assert (tmp_path / "report.pdf").read_text(encoding="utf-8") == "report"


def test_custom_extension_rule_overrides_default_and_adds_category(tmp_path: Path) -> None:
    rules = resolve_rules(
        (
            Rule(category="PDF文档", extensions=(".pdf",)),
            Rule(category="电子书", extensions=(".epub",)),
        )
    )
    report = _write(tmp_path / "report.pdf", "pdf")
    book = _write(tmp_path / "book.epub", "epub")
    photo = _write(tmp_path / "photo.jpg", "photo")

    result = organize_directory(tmp_path, rules=rules)

    assert result.moved_count == 3
    assert (tmp_path / "PDF文档" / "report.pdf").read_text(encoding="utf-8") == "pdf"
    assert not (tmp_path / "文档").exists()
    assert (tmp_path / "电子书" / "book.epub").read_text(encoding="utf-8") == "epub"
    assert (tmp_path / "图片" / "photo.jpg").read_text(encoding="utf-8") == "photo"
    assert not report.exists() and not book.exists() and not photo.exists()


def test_custom_regex_rule_matches_filename_and_defaults_are_fallback(tmp_path: Path) -> None:
    rules = resolve_rules(
        (
            Rule(category="发票", name_regex=r"^发票.*\.pdf$"),
            Rule(category="说明", name_regex=r"^README"),
        )
    )
    invoice = _write(tmp_path / "发票-2026-01.pdf", "invoice")
    other_invoice = _write(tmp_path / "我的发票.pdf", "other invoice")
    readme = _write(tmp_path / "README-download", "readme")

    result = organize_directory(tmp_path, rules=rules)

    assert result.moved_count == 3
    assert (tmp_path / "发票" / "发票-2026-01.pdf").read_text(encoding="utf-8") == "invoice"
    assert (tmp_path / "文档" / "我的发票.pdf").read_text(encoding="utf-8") == "other invoice"
    assert (tmp_path / "说明" / "README-download").read_text(encoding="utf-8") == "readme"
    assert not invoice.exists() and not other_invoice.exists() and not readme.exists()


def test_rule_order_first_match_wins(tmp_path: Path) -> None:
    invoice_rule = Rule(category="发票", name_regex=r"发票")
    pdf_rule = Rule(category="PDF文档", extensions=(".pdf",))
    _write(tmp_path / "发票.pdf", "invoice")

    first = organize_directory(
        tmp_path, rules=resolve_rules((invoice_rule, pdf_rule), use_default_rules=False)
    )

    assert first.moved[0].destination == tmp_path / "发票" / "发票.pdf"
    assert not (tmp_path / "PDF文档").exists()

    shutil.move(str(tmp_path / "发票" / "发票.pdf"), str(tmp_path / "发票.pdf"))
    shutil.rmtree(tmp_path / "发票")
    second = organize_directory(
        tmp_path, rules=resolve_rules((pdf_rule, invoice_rule), use_default_rules=False)
    )

    assert second.moved[0].destination == tmp_path / "PDF文档" / "发票.pdf"
    assert not (tmp_path / "发票").exists()


def test_use_default_rules_false_only_custom_rules_apply(tmp_path: Path) -> None:
    rules = resolve_rules(
        (Rule(category="电子书", extensions=(".epub",)),), use_default_rules=False
    )
    _write(tmp_path / "book.epub", "epub")
    photo = _write(tmp_path / "photo.jpg", "photo")

    result = organize_directory(tmp_path, rules=rules)

    assert result.moved_count == 1
    assert (tmp_path / "电子书" / "book.epub").is_file()
    assert result.skipped_count == 1
    assert result.skipped[0].path == photo
    assert result.skipped[0].reason == REASON_UNKNOWN
    assert photo.read_text(encoding="utf-8") == "photo"
    assert not (tmp_path / "图片").exists()


def test_custom_relative_target_nested_under_download_dir(tmp_path: Path) -> None:
    rules = (Rule(category="项目资料", extensions=(".zip",), target="项目/资料"),)
    _write(tmp_path / "archive.zip", "zip")

    result = organize_directory(tmp_path, rules=rules)

    assert result.moved_count == 1
    assert (tmp_path / "项目" / "资料" / "archive.zip").read_text(encoding="utf-8") == "zip"
    assert not (tmp_path / "archive.zip").exists()
    assert not (tmp_path / "项目资料").exists()


def test_custom_absolute_target_outside_is_created_when_missing(tmp_path: Path) -> None:
    downloads = tmp_path / "downloads"
    downloads.mkdir()
    external = tmp_path / "new-external" / "drop"
    rules = (Rule(category="电子书", extensions=(".epub",), target=str(external)),)
    _write(downloads / "book.epub", "epub")

    result = organize_directory(downloads, rules=rules)

    assert result.moved_count == 1
    assert (external / "book.epub").read_text(encoding="utf-8") == "epub"
    assert external.is_dir()
    assert not (downloads / "book.epub").exists()


def test_custom_target_outside_takes_over_existing_folder_without_scanning_it(
    tmp_path: Path,
) -> None:
    downloads = tmp_path / "downloads"
    downloads.mkdir()
    external = tmp_path / "external" / "archive"
    existing = _write(external / "keep.txt", "keep")
    nested = _write(external / "nested" / "inside.pdf", "inside")
    rules = (Rule(category="项目资料", extensions=(".zip",), target=str(external)),)
    _write(downloads / "archive.zip", "zip")

    result = organize_directory(downloads, rules=rules)

    assert result.moved_count == 1
    assert (external / "archive.zip").read_text(encoding="utf-8") == "zip"
    assert not (downloads / "archive.zip").exists()
    assert existing.read_text(encoding="utf-8") == "keep"
    assert nested.read_text(encoding="utf-8") == "inside"
    assert sorted(
        item.relative_to(external).as_posix() for item in external.rglob("*") if item.is_file()
    ) == ["archive.zip", "keep.txt", "nested/inside.pdf"]


def test_custom_target_conflict_uses_configured_conflict_policy(tmp_path: Path) -> None:
    downloads = tmp_path / "downloads"
    downloads.mkdir()
    external = tmp_path / "external"
    external.mkdir()
    old = _write(external / "archive.zip", "old")
    _write(downloads / "archive.zip", "new")
    rules = (Rule(category="项目资料", extensions=(".zip",), target=str(external)),)

    result = organize_directory(downloads, rules=rules)

    assert result.moved_count == 1
    assert result.moved[0].destination == external / "archive (1).zip"
    assert old.read_text(encoding="utf-8") == "old"
    assert (external / "archive (1).zip").read_text(encoding="utf-8") == "new"


def _patch_cross_device_rename(monkeypatch: pytest.MonkeyPatch, source: Path) -> None:
    """模拟源文件在另一文件系统：源 -> 目标的 os.rename 报 EXDEV。"""
    real_rename = os.rename

    def fake_rename(src: object, dst: object) -> None:
        if Path(src) == source:
            raise OSError(errno.EXDEV, "Invalid cross-device link")
        real_rename(src, dst)

    monkeypatch.setattr("pouchy.organizer.os.rename", fake_rename)


def _patch_cross_device_replace(
    monkeypatch: pytest.MonkeyPatch,
    source: Path,
    *,
    replacement_error: OSError | None = None,
    initial_error: OSError | None = None,
) -> list[tuple[Path, Path]]:
    """模拟源文件在另一文件系统：源 -> 目标的第一次 os.replace 报 EXDEV。"""
    real_replace = os.replace
    calls: list[tuple[Path, Path]] = []

    def fake_replace(src: object, dst: object) -> None:
        src_path = Path(src)
        dst_path = Path(dst)
        calls.append((src_path, dst_path))
        if src_path == source:
            if initial_error is not None:
                raise initial_error
            raise OSError(errno.EXDEV, "Invalid cross-device link")
        if replacement_error is not None:
            raise replacement_error
        real_replace(src, dst)

    monkeypatch.setattr("pouchy.organizer.os.replace", fake_replace)
    return calls


def test_same_device_overwrite_uses_original_atomic_replace_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = tmp_path / "文档"
    target = _write(folder / "report.pdf", "old")
    source = _write(tmp_path / "report.pdf", "new")
    real_replace = os.replace
    calls: list[tuple[Path, Path]] = []

    def spy_replace(src: object, dst: object) -> None:
        calls.append((Path(src), Path(dst)))
        real_replace(src, dst)

    monkeypatch.setattr("pouchy.organizer.os.replace", spy_replace)

    result = organize_directory(tmp_path, conflict_policy="overwrite")

    assert result.moved_count == 1
    assert result.moved[0].overwritten is True
    assert calls == [(source, target)]
    assert target.read_text(encoding="utf-8") == "new"
    assert not source.exists()
    assert list(folder.glob(".pouchy-overwrite-*")) == []


def test_cross_device_overwrite_succeeds_via_target_temp_and_atomic_replace(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    downloads = tmp_path / "downloads"
    downloads.mkdir()
    external = tmp_path / "external"
    external.mkdir()
    target = _write(external / "report.pdf", "old")
    source = _write(downloads / "report.pdf", "new content")
    calls = _patch_cross_device_replace(monkeypatch, source)
    rules = (Rule(category="外部文档", extensions=(".pdf",), target=str(external)),)

    result = organize_directory(downloads, conflict_policy="overwrite", rules=rules)

    assert result.moved_count == 1
    assert result.skipped_count == 0
    assert result.moved[0].source == source
    assert result.moved[0].destination == target
    assert result.moved[0].overwritten is True
    assert target.read_text(encoding="utf-8") == "new content"
    assert not source.exists()
    assert len(calls) == 2
    assert calls[0] == (source, target)
    assert calls[1][1] == target
    assert calls[1][0].parent == external
    assert calls[1][0].name.startswith(".pouchy-overwrite-")
    assert calls[1][0].name.endswith(".tmp")
    assert not calls[1][0].exists()
    assert list(external.glob(".pouchy-overwrite-*")) == []
    assert sorted(item.name for item in external.iterdir()) == ["report.pdf"]
    assert list(downloads.iterdir()) == []


def test_cross_device_overwrite_copy_failure_preserves_target_and_source(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    downloads = tmp_path / "downloads"
    downloads.mkdir()
    external = tmp_path / "external"
    external.mkdir()
    target = _write(external / "report.pdf", "old")
    source = _write(downloads / "report.pdf", "new")
    calls = _patch_cross_device_replace(monkeypatch, source)

    def failing_copy(src_file: object, dst_file: object, *args: object, **kwargs: object) -> None:
        dst_file.write(b"partial")  # type: ignore[attr-defined]
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr("pouchy.organizer.shutil.copyfileobj", failing_copy)
    rules = (Rule(category="外部文档", extensions=(".pdf",), target=str(external)),)

    result = organize_directory(downloads, conflict_policy="overwrite", rules=rules)

    assert result.moved_count == 0
    assert result.skipped_count == 1
    assert result.skipped[0].path == source
    reason = result.skipped[0].reason
    assert reason.startswith(REASON_MOVE_FAILED_PREFIX)
    assert "跨文件系统覆盖失败" in reason
    assert "复制源文件到临时文件失败" in reason
    assert "No space left on device" in reason
    assert target.read_text(encoding="utf-8") == "old"
    assert source.read_text(encoding="utf-8") == "new"
    assert len(calls) == 1
    assert list(external.glob(".pouchy-overwrite-*")) == []
    assert sorted(item.name for item in external.iterdir()) == ["report.pdf"]


def test_cross_device_overwrite_temp_creation_failure_preserves_target_and_source(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    downloads = tmp_path / "downloads"
    downloads.mkdir()
    external = tmp_path / "external"
    external.mkdir()
    target = _write(external / "report.pdf", "old")
    source = _write(downloads / "report.pdf", "new")
    _patch_cross_device_replace(monkeypatch, source)
    real_mkstemp = tempfile.mkstemp

    def flaky_mkstemp(*args: object, **kwargs: object) -> tuple[int, str]:
        prefix = kwargs.get("prefix")
        if isinstance(prefix, str) and prefix.startswith(".pouchy-overwrite-"):
            raise PermissionError("无法创建临时文件")
        return real_mkstemp(*args, **kwargs)

    monkeypatch.setattr("pouchy.organizer.tempfile.mkstemp", flaky_mkstemp)
    rules = (Rule(category="外部文档", extensions=(".pdf",), target=str(external)),)

    result = organize_directory(downloads, conflict_policy="overwrite", rules=rules)

    assert result.moved_count == 0
    assert result.skipped_count == 1
    reason = result.skipped[0].reason
    assert reason.startswith(REASON_MOVE_FAILED_PREFIX)
    assert "跨文件系统覆盖失败：无法在目标目录创建临时文件" in reason
    assert "无法创建临时文件" in reason
    assert target.read_text(encoding="utf-8") == "old"
    assert source.read_text(encoding="utf-8") == "new"
    assert list(external.glob(".pouchy-overwrite-*")) == []
    assert sorted(item.name for item in external.iterdir()) == ["report.pdf"]


def test_cross_device_overwrite_replace_failure_preserves_target_and_source(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    downloads = tmp_path / "downloads"
    downloads.mkdir()
    external = tmp_path / "external"
    external.mkdir()
    target = _write(external / "report.pdf", "old")
    source = _write(downloads / "report.pdf", "new")
    calls = _patch_cross_device_replace(
        monkeypatch, source, replacement_error=PermissionError("替换被拒绝")
    )
    rules = (Rule(category="外部文档", extensions=(".pdf",), target=str(external)),)

    result = organize_directory(downloads, conflict_policy="overwrite", rules=rules)

    assert result.moved_count == 0
    assert result.skipped_count == 1
    reason = result.skipped[0].reason
    assert reason.startswith(REASON_MOVE_FAILED_PREFIX)
    assert "跨文件系统覆盖失败" in reason
    assert "无法替换目标" in reason
    assert "替换被拒绝" in reason
    assert target.read_text(encoding="utf-8") == "old"
    assert source.read_text(encoding="utf-8") == "new"
    assert len(calls) == 2
    assert calls[1][0].parent == external
    assert not calls[1][0].exists()
    assert list(external.glob(".pouchy-overwrite-*")) == []
    assert sorted(item.name for item in external.iterdir()) == ["report.pdf"]


def test_cross_device_overwrite_source_unlink_failure_reports_partial_state(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    downloads = tmp_path / "downloads"
    downloads.mkdir()
    external = tmp_path / "external"
    external.mkdir()
    target = _write(external / "report.pdf", "old")
    source = _write(downloads / "report.pdf", "new")
    calls = _patch_cross_device_replace(monkeypatch, source)
    real_unlink = Path.unlink

    def failing_unlink(self: Path, *args: object, **kwargs: object) -> None:
        if self == source:
            raise PermissionError("源文件被占用")
        real_unlink(self, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", failing_unlink)
    rules = (Rule(category="外部文档", extensions=(".pdf",), target=str(external)),)

    result = organize_directory(downloads, conflict_policy="overwrite", rules=rules)

    assert result.moved_count == 0
    assert result.skipped_count == 1
    reason = result.skipped[0].reason
    assert reason.startswith(REASON_MOVE_FAILED_PREFIX)
    assert "已更新为新内容" in reason
    assert "删除源文件" in reason
    assert "源文件仍在原处" in reason
    assert "源文件被占用" in reason
    assert target.read_text(encoding="utf-8") == "new"
    assert source.read_text(encoding="utf-8") == "new"
    assert len(calls) == 2
    assert list(external.glob(".pouchy-overwrite-*")) == []
    assert sorted(item.name for item in external.iterdir()) == ["report.pdf"]


def test_cross_device_overwrite_temp_cleanup_failure_is_reported(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    downloads = tmp_path / "downloads"
    downloads.mkdir()
    external = tmp_path / "external"
    external.mkdir()
    target = _write(external / "report.pdf", "old")
    source = _write(downloads / "report.pdf", "new")
    _patch_cross_device_replace(
        monkeypatch, source, replacement_error=PermissionError("替换被拒绝")
    )
    real_unlink = Path.unlink

    def failing_unlink(self: Path, *args: object, **kwargs: object) -> None:
        if self.name.startswith(".pouchy-overwrite-"):
            raise PermissionError("临时文件被占用")
        real_unlink(self, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", failing_unlink)
    rules = (Rule(category="外部文档", extensions=(".pdf",), target=str(external)),)

    result = organize_directory(downloads, conflict_policy="overwrite", rules=rules)

    assert result.moved_count == 0
    assert result.skipped_count == 1
    reason = result.skipped[0].reason
    assert "无法替换目标" in reason
    assert "临时文件清理失败" in reason
    assert "临时文件被占用" in reason
    assert target.read_text(encoding="utf-8") == "old"
    assert source.read_text(encoding="utf-8") == "new"
    temp_files = list(external.glob(".pouchy-overwrite-*"))
    assert len(temp_files) == 1
    assert temp_files[0].name in reason


def _make_readonly(path: Path) -> None:
    os.chmod(path, stat.S_IREAD)


def _is_readonly(path: Path) -> bool:
    return not (path.stat().st_mode & stat.S_IWRITE)


def test_cross_device_overwrite_detects_winerror_17_with_errno_zero(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    downloads = tmp_path / "downloads"
    downloads.mkdir()
    external = tmp_path / "external"
    external.mkdir()
    target = _write(external / "report.pdf", "old")
    source = _write(downloads / "report.pdf", "new")
    winerror_only = OSError(0, "cross device")
    winerror_only.winerror = 17  # type: ignore[attr-defined]
    calls = _patch_cross_device_replace(monkeypatch, source, initial_error=winerror_only)
    rules = (Rule(category="外部文档", extensions=(".pdf",), target=str(external)),)

    result = organize_directory(downloads, conflict_policy="overwrite", rules=rules)

    assert winerror_only.errno == 0
    assert result.moved_count == 1
    assert result.skipped_count == 0
    assert target.read_text(encoding="utf-8") == "new"
    assert not source.exists()
    assert len(calls) == 2
    assert list(external.glob(".pouchy-overwrite-*")) == []


def test_cross_device_overwrite_flushes_fsyncs_and_copies_metadata(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    downloads = tmp_path / "downloads"
    downloads.mkdir()
    external = tmp_path / "external"
    external.mkdir()
    _write(external / "report.pdf", "old")
    source = _write(downloads / "report.pdf", "new")
    calls = _patch_cross_device_replace(monkeypatch, source)
    rules = (Rule(category="外部文档", extensions=(".pdf",), target=str(external)),)
    flush_calls: list[bool] = []
    fsync_calls: list[int] = []
    copystat_calls: list[tuple[Path, Path]] = []
    real_fdopen = os.fdopen
    real_fsync = os.fsync
    real_copystat = shutil.copystat

    class FlushSpy:
        def __init__(self, wrapped: object) -> None:
            self._wrapped = wrapped

        def __getattr__(self, name: str) -> object:
            return getattr(self._wrapped, name)

        def __enter__(self) -> FlushSpy:
            return self

        def __exit__(self, exc_type: object, exc: object, tb: object) -> object:
            return self._wrapped.__exit__(exc_type, exc, tb)  # type: ignore[attr-defined]

        def flush(self) -> object:
            flush_calls.append(True)
            return self._wrapped.flush()  # type: ignore[attr-defined]

    def spy_fdopen(fd: int, *args: object, **kwargs: object) -> FlushSpy:
        return FlushSpy(real_fdopen(fd, *args, **kwargs))

    def spy_fsync(fd: int) -> None:
        fsync_calls.append(fd)
        real_fsync(fd)

    def spy_copystat(src: object, dst: object, *args: object, **kwargs: object) -> object:
        copystat_calls.append((Path(src), Path(dst)))
        return real_copystat(src, dst, *args, **kwargs)

    monkeypatch.setattr("pouchy.organizer.os.fdopen", spy_fdopen)
    monkeypatch.setattr("pouchy.organizer.os.fsync", spy_fsync)
    monkeypatch.setattr("pouchy.organizer.shutil.copystat", spy_copystat)

    result = organize_directory(downloads, conflict_policy="overwrite", rules=rules)

    temp_path = calls[1][0]
    assert result.moved_count == 1
    assert flush_calls == [True]
    assert len(fsync_calls) == 1
    assert copystat_calls == [(source, temp_path)]
    assert (external / "report.pdf").read_text(encoding="utf-8") == "new"
    assert not source.exists()


def test_same_device_overwrite_handles_readonly_source_and_target(tmp_path: Path) -> None:
    folder = tmp_path / "文档"
    target = _write(folder / "report.pdf", "old")
    source = _write(tmp_path / "report.pdf", "new")
    _make_readonly(target)
    _make_readonly(source)

    result = organize_directory(tmp_path, conflict_policy="overwrite")

    assert result.moved_count == 1
    assert result.skipped_count == 0
    assert target.read_text(encoding="utf-8") == "new"
    assert not source.exists()
    assert _is_readonly(target)
    assert list(folder.glob(".pouchy-overwrite-*")) == []


def test_same_device_overwrite_failure_restores_readonly_target(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = tmp_path / "文档"
    target = _write(folder / "report.pdf", "old")
    source = _write(tmp_path / "report.pdf", "new")
    _make_readonly(target)
    _make_readonly(source)

    def failing_replace(src: object, dst: object) -> None:
        raise PermissionError("替换被拒绝")

    monkeypatch.setattr("pouchy.organizer.os.replace", failing_replace)

    result = organize_directory(tmp_path, conflict_policy="overwrite")

    assert result.moved_count == 0
    assert result.skipped_count == 1
    assert "替换被拒绝" in result.skipped[0].reason
    assert target.read_text(encoding="utf-8") == "old"
    assert _is_readonly(target)
    assert source.read_text(encoding="utf-8") == "new"
    assert _is_readonly(source)
    assert list(folder.glob(".pouchy-overwrite-*")) == []


def test_cross_device_overwrite_succeeds_with_readonly_source_and_target(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    downloads = tmp_path / "downloads"
    downloads.mkdir()
    external = tmp_path / "external"
    external.mkdir()
    target = _write(external / "report.pdf", "old")
    source = _write(downloads / "report.pdf", "new")
    _make_readonly(target)
    _make_readonly(source)
    calls = _patch_cross_device_replace(monkeypatch, source)
    rules = (Rule(category="外部文档", extensions=(".pdf",), target=str(external)),)

    result = organize_directory(downloads, conflict_policy="overwrite", rules=rules)

    assert result.moved_count == 1
    assert result.skipped_count == 0
    assert target.read_text(encoding="utf-8") == "new"
    assert _is_readonly(target)
    assert not source.exists()
    assert len(calls) == 2
    assert list(external.glob(".pouchy-overwrite-*")) == []


def test_cross_device_overwrite_retry_with_readonly_files_does_not_accumulate_temp(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    downloads = tmp_path / "downloads"
    downloads.mkdir()
    external = tmp_path / "external"
    external.mkdir()
    target = _write(external / "report.pdf", "old")
    source = _write(downloads / "report.pdf", "new")
    _make_readonly(target)
    _make_readonly(source)
    _patch_cross_device_replace(monkeypatch, source)
    rules = (Rule(category="外部文档", extensions=(".pdf",), target=str(external)),)
    fail_source_unlink = True
    real_unlink = Path.unlink

    def flaky_unlink(self: Path, *args: object, **kwargs: object) -> None:
        if self == source and fail_source_unlink:
            raise PermissionError("源文件被占用")
        real_unlink(self, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", flaky_unlink)

    first = organize_directory(downloads, conflict_policy="overwrite", rules=rules)

    assert first.moved_count == 0
    assert first.skipped_count == 1
    assert "已更新为新内容" in first.skipped[0].reason
    assert target.read_text(encoding="utf-8") == "new"
    assert _is_readonly(target)
    assert source.read_text(encoding="utf-8") == "new"
    assert _is_readonly(source)
    assert list(external.glob(".pouchy-overwrite-*")) == []

    fail_source_unlink = False
    second = organize_directory(downloads, conflict_policy="overwrite", rules=rules)

    assert second.moved_count == 1
    assert second.skipped_count == 0
    assert target.read_text(encoding="utf-8") == "new"
    assert not source.exists()
    assert list(external.glob(".pouchy-overwrite-*")) == []
    assert sorted(item.name for item in external.iterdir()) == ["report.pdf"]


def test_cross_device_overwrite_readonly_replace_failure_cleans_temp_and_restores_target(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    downloads = tmp_path / "downloads"
    downloads.mkdir()
    external = tmp_path / "external"
    external.mkdir()
    target = _write(external / "report.pdf", "old")
    source = _write(downloads / "report.pdf", "new")
    _make_readonly(target)
    _make_readonly(source)
    calls = _patch_cross_device_replace(
        monkeypatch, source, replacement_error=PermissionError("替换被拒绝")
    )
    rules = (Rule(category="外部文档", extensions=(".pdf",), target=str(external)),)

    result = organize_directory(downloads, conflict_policy="overwrite", rules=rules)

    assert result.moved_count == 0
    assert result.skipped_count == 1
    reason = result.skipped[0].reason
    assert "无法替换目标" in reason
    assert "替换被拒绝" in reason
    assert target.read_text(encoding="utf-8") == "old"
    assert _is_readonly(target)
    assert source.read_text(encoding="utf-8") == "new"
    assert _is_readonly(source)
    assert calls[1][0].parent == external
    assert not calls[1][0].exists()
    assert list(external.glob(".pouchy-overwrite-*")) == []


def test_cross_device_overwrite_fdopen_failure_cleans_temp_and_reports(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    downloads = tmp_path / "downloads"
    downloads.mkdir()
    external = tmp_path / "external"
    external.mkdir()
    target = _write(external / "report.pdf", "old")
    source = _write(downloads / "report.pdf", "new")
    _patch_cross_device_replace(monkeypatch, source)

    def failing_fdopen(fd: int, *args: object, **kwargs: object) -> object:
        raise OSError(errno.EBADF, "bad file descriptor")

    monkeypatch.setattr("pouchy.organizer.os.fdopen", failing_fdopen)
    rules = (Rule(category="外部文档", extensions=(".pdf",), target=str(external)),)

    result = organize_directory(downloads, conflict_policy="overwrite", rules=rules)

    assert result.moved_count == 0
    assert result.skipped_count == 1
    reason = result.skipped[0].reason
    assert "无法打开临时文件写入" in reason
    assert "bad file descriptor" in reason
    assert target.read_text(encoding="utf-8") == "old"
    assert source.read_text(encoding="utf-8") == "new"
    assert list(external.glob(".pouchy-overwrite-*")) == []


def test_only_filter_organizes_selected_root_files_and_ignores_others(tmp_path: Path) -> None:
    selected = _write(tmp_path / "report.pdf", "report")
    selected_image = _write(tmp_path / "photo.jpg", "photo")
    unselected = _write(tmp_path / "other.png", "other")
    subfolder = tmp_path / "sub"
    subfolder.mkdir()

    result = organize_directory(tmp_path, only=["report.pdf", "photo.jpg", "missing.pdf", "sub"])

    assert sorted(record.source.name for record in result.moved) == ["photo.jpg", "report.pdf"]
    assert result.skipped == ()
    assert not selected.exists()
    assert not selected_image.exists()
    assert (tmp_path / "文档" / "report.pdf").read_text(encoding="utf-8") == "report"
    assert (tmp_path / "图片" / "photo.jpg").read_text(encoding="utf-8") == "photo"
    assert unselected.read_text(encoding="utf-8") == "other"
    assert subfolder.is_dir()


def test_only_filter_keeps_incomplete_skip_and_avoids_unused_target_dirs(tmp_path: Path) -> None:
    part = _write(tmp_path / "movie.mp4.part", "part")
    image = _write(tmp_path / "photo.png", "photo")

    result = organize_directory(tmp_path, only=["movie.mp4.part"])

    assert result.moved == ()
    assert [skip.path.name for skip in result.skipped] == ["movie.mp4.part"]
    assert result.skipped[0].reason == REASON_INCOMPLETE
    assert part.is_file()
    assert image.is_file()
    assert not (tmp_path / "图片").exists()


def test_only_filter_empty_collection_does_nothing(tmp_path: Path) -> None:
    report = _write(tmp_path / "report.pdf", "report")

    result = organize_directory(tmp_path, only=[])

    assert result.moved == ()
    assert result.skipped == ()
    assert report.is_file()
    assert list(tmp_path.iterdir()) == [report]


def test_incomplete_reason_is_shared_completion_check(tmp_path: Path) -> None:
    complete = _write(tmp_path / "report.pdf", "report")
    partial = _write(tmp_path / "download.crdownload", "partial")
    movie = _write(tmp_path / "movie.mkv", "movie")
    _write(tmp_path / "movie.mkv.aria2", "control")
    waiting = _write(tmp_path / "archive.zip", "short")
    (tmp_path / "archive.zip.aria2").write_bytes(_aria2_control(10))
    reached = _write(tmp_path / "song.mp3", "long enough")
    (tmp_path / "song.mp3.aria2").write_bytes(_aria2_control(5))
    detector = _OccupancyStub(OccupancyState.FREE)

    assert incomplete_reason(tmp_path, complete, occupancy=detector) is None
    assert incomplete_reason(tmp_path, partial, occupancy=detector) == REASON_INCOMPLETE
    assert incomplete_reason(tmp_path, movie, occupancy=detector) == REASON_ARIA2
    assert incomplete_reason(tmp_path, waiting, occupancy=detector) == REASON_ARIA2_INCOMPLETE
    assert incomplete_reason(tmp_path, reached, occupancy=detector) is None
    assert (
        incomplete_reason(tmp_path, tmp_path / "UPPER.PART", occupancy=detector)
        == REASON_INCOMPLETE
    )
