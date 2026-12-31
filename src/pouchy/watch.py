"""常驻监控：下载目录根目录里的文件完成后自动归档。

按固定间隔扫描根目录第一层；文件状态（设备、inode、大小、修改时间）连续稳定
达到静默期后，才交给与单次整理相同的 :func:`pouchy.organizer.organize_directory`
移动。等待一个文件不会挡住其他文件；移动在后台线程中执行，不同目标文件夹可并行，
同一目标文件夹内的移动串行以保证冲突判定安全。
"""

from __future__ import annotations

import errno
import json
import os
import queue
import stat
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

from pouchy import config
from pouchy import occupancy as occupancy_support
from pouchy.config import CONFLICT_POLICIES, DEFAULT_CONFLICT_POLICY
from pouchy.organizer import (
    REASON_MOVE_FAILED_PREFIX,
    RETRY_REASONS,
    FileAssessment,
    OrganizeResult,
    assess_file,
    organize_directory,
)
from pouchy.rules import Rule, default_rules, find_rule

DEFAULT_POLL_INTERVAL = 0.5
DEFAULT_SETTLE_SECONDS = 1.0
DEFAULT_MAX_WORKERS = 4

# 文件状态指纹：设备、inode、大小、修改时间（纳秒）。
Fingerprint = tuple[int, int, int, int]

# 锁文件的元数据占前 4096 字节，文件锁加在其后的第 4096 字节上，
# 这样拿不到锁的实例仍能读取持有者信息用于提示。
_LOCK_OFFSET = 4096
_LOCK_METADATA_SIZE = 4096


class WatchError(Exception):
    """常驻监控无法启动或无法继续。"""


class AlreadyRunningError(WatchError):
    """已有常驻实例在运行。"""


def default_watch_lock_path() -> Path:
    """返回单实例锁文件的默认位置：用户配置目录下的 ``watch.lock``。"""
    return config.default_config_path().parent / "watch.lock"


def _write_all(descriptor: int, data: bytes) -> None:
    view = memoryview(data)
    while view:
        written = os.write(descriptor, view)
        view = view[written:]


def _try_lock_descriptor(descriptor: int) -> bool:
    """非阻塞锁定描述符；锁被其他实例占用时返回 False。"""
    if os.name == "nt":
        import msvcrt

        try:
            os.lseek(descriptor, _LOCK_OFFSET, os.SEEK_SET)
            msvcrt.locking(descriptor, msvcrt.LK_NBLCK, 1)
        except OSError as exc:
            if exc.errno in (errno.EACCES, errno.EAGAIN, errno.EDEADLK):
                return False
            raise WatchError(f"无法锁定单实例锁文件：{exc}") from exc
        return True
    import fcntl

    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as exc:
        if exc.errno in (errno.EACCES, errno.EAGAIN, errno.EDEADLK):
            return False
        raise WatchError(f"无法锁定单实例锁文件：{exc}") from exc
    return True


def _unlock_descriptor(descriptor: int) -> None:
    if os.name == "nt":
        import msvcrt

        try:
            os.lseek(descriptor, _LOCK_OFFSET, os.SEEK_SET)
            msvcrt.locking(descriptor, msvcrt.LK_UNLCK, 1)
        except OSError:
            pass
        return
    import fcntl

    try:
        fcntl.flock(descriptor, fcntl.LOCK_UN)
    except OSError:
        pass


def read_lock_owner(path: Path) -> tuple[int, str] | None:
    """读取锁文件记录的持有者（进程号、监控目录）；读不到或内容不可识别时返回 None。"""
    try:
        descriptor = os.open(path, os.O_RDONLY)
    except OSError:
        return None
    try:
        raw = os.read(descriptor, _LOCK_METADATA_SIZE)
    except OSError:
        return None
    finally:
        os.close(descriptor)
    try:
        data = json.loads(raw.decode("utf-8").strip())
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None
    if not isinstance(data, dict):
        return None
    pid = data.get("pid")
    root = data.get("root", "")
    if not isinstance(pid, int) or isinstance(pid, bool) or not isinstance(root, str):
        return None
    return pid, root


class InstanceLock:
    """跨进程单实例锁：由操作系统文件锁实现，进程退出或崩溃后自动释放。

    锁加在锁文件第 4096 字节之后，元数据写在文件开头，拿不到锁的实例仍可读取
    （提示里带持有者进程号与监控目录）。锁文件残留不影响下次启动。
    """

    def __init__(self, path: Path, *, root: Path | None = None) -> None:
        self.path = Path(path)
        self._root = root
        self._descriptor: int | None = None

    @property
    def held(self) -> bool:
        return self._descriptor is not None

    def try_acquire(self) -> bool:
        """非阻塞地获取锁；已被其他实例持有时返回 False。"""
        if self._descriptor is not None:
            return True
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            descriptor = os.open(self.path, os.O_RDWR | os.O_CREAT, 0o600)
        except OSError as exc:
            raise WatchError(f"无法创建或打开单实例锁文件 {self.path}：{exc}") from exc
        try:
            acquired = _try_lock_descriptor(descriptor)
        except WatchError:
            os.close(descriptor)
            raise
        if not acquired:
            os.close(descriptor)
            return False
        payload: dict[str, object] = {"pid": os.getpid()}
        if self._root is not None:
            payload["root"] = str(self._root)
        block = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        if len(block) > _LOCK_METADATA_SIZE:
            # 超长监控目录不写入元数据，避免截断后提示读到不可识别的内容。
            block = json.dumps({"pid": os.getpid()}).encode("utf-8")
        try:
            os.lseek(descriptor, 0, os.SEEK_SET)
            _write_all(descriptor, block.ljust(_LOCK_METADATA_SIZE, b" "))
        except OSError:
            pass  # 元数据只用于友好提示；写失败不影响锁本身
        self._descriptor = descriptor
        return True

    def release(self) -> None:
        descriptor = self._descriptor
        if descriptor is None:
            return
        self._descriptor = None
        try:
            _unlock_descriptor(descriptor)
        finally:
            os.close(descriptor)


def _already_running_message(owner: tuple[int, str] | None) -> str:
    if owner is None:
        status = "已有常驻实例正在运行"
    else:
        pid, root = owner
        where = f"，监控目录：{root}" if root else ""
        status = f"已有常驻实例正在运行（进程 {pid}{where}）"
    return f"{status}；同一时间只允许一个常驻实例，请先停止它（在其窗口按 Ctrl+C）后再启动"


@dataclass
class _EntryState:
    fingerprint: Fingerprint
    since: float


class ReadinessTracker:
    """记录根目录文件的状态指纹与稳定起始时间，判定哪些文件可以交给整理层。

    只有状态指纹连续不变达到 ``settle_seconds`` 的文件才会成为候选；
    状态改变（大小或修改时间变化、文件被替换）会重新计时。被标记为忽略的文件
    在指纹变化前不再成为候选；被标记为移动的文件从记录中移除。
    """

    def __init__(self, settle_seconds: float) -> None:
        if settle_seconds < 0:
            raise ValueError("settle_seconds 不能为负数")
        self._settle_seconds = settle_seconds
        self._states: dict[str, _EntryState] = {}
        self._ignored: dict[str, Fingerprint] = {}

    def observe(self, now: float, snapshot: Mapping[str, Fingerprint]) -> None:
        """用当前根目录快照更新状态；消失的文件会被遗忘，变化的文件重新计时。"""
        for name in list(self._states):
            if name not in snapshot:
                del self._states[name]
                self._ignored.pop(name, None)
        for name, fingerprint in snapshot.items():
            state = self._states.get(name)
            if state is None or state.fingerprint != fingerprint:
                self._states[name] = _EntryState(fingerprint=fingerprint, since=now)
                self._ignored.pop(name, None)

    def candidates(
        self, now: float, *, excluded: frozenset[str] = frozenset()
    ) -> list[tuple[str, Fingerprint]]:
        """返回已稳定达到静默期、未被忽略且不在 ``excluded`` 中的文件。"""
        ready: list[tuple[str, Fingerprint]] = []
        for name, state in self._states.items():
            if name in excluded:
                continue
            if self._ignored.get(name) == state.fingerprint:
                continue
            if now - state.since < self._settle_seconds:
                continue
            ready.append((name, state.fingerprint))
        return ready

    def fingerprint(self, name: str) -> Fingerprint | None:
        """返回文件最近一次观察到的状态指纹；未在跟踪时返回 None。"""
        state = self._states.get(name)
        return None if state is None else state.fingerprint

    def mark_moved(self, name: str) -> None:
        """文件已移走：移除记录，同名新文件会重新计时。"""
        self._states.pop(name, None)
        self._ignored.pop(name, None)

    def mark_ignored(self, name: str) -> None:
        """文件无需再尝试整理（如无法识别或按策略保留），直到文件本身变化。"""
        state = self._states.get(name)
        if state is not None:
            self._ignored[name] = state.fingerprint

    def mark_retry(self, name: str, now: float) -> None:
        """让文件再经过一个静默期后重试（如移动失败或提交后文件已变化）。"""
        state = self._states.get(name)
        if state is not None:
            state.since = now


class Watcher:
    """常驻监控器：扫描根目录、判断就绪文件、在后台调用整理层。

    ``organizer`` 默认是 :func:`pouchy.organizer.organize_directory`，测试可注入替身。
    回调都在运行 ``run`` 的主线程中触发：``on_result`` 收到每次整理结果，
    ``on_error`` 收到整理层抛出的可重试错误；未提供 ``on_error`` 时错误直接抛出。
    ``on_notice`` 收到占用检测降级等一次性说明（同一条在本次监控中只通知一次），
    同时写入 ``pouchy.occupancy`` 日志记录器。
    """

    def __init__(
        self,
        root: Path,
        *,
        conflict_policy: str = DEFAULT_CONFLICT_POLICY,
        rules: Sequence[Rule] | None = None,
        poll_interval: float = DEFAULT_POLL_INTERVAL,
        settle_seconds: float = DEFAULT_SETTLE_SECONDS,
        max_workers: int = DEFAULT_MAX_WORKERS,
        organizer: Callable[..., OrganizeResult] = organize_directory,
        clock: Callable[[], float] = time.monotonic,
        on_result: Callable[[OrganizeResult], None] | None = None,
        on_error: Callable[[Exception], None] | None = None,
        on_notice: Callable[[str], None] | None = None,
    ) -> None:
        if poll_interval <= 0:
            raise ValueError("poll_interval 必须大于 0")
        if max_workers < 1:
            raise ValueError("max_workers 必须至少为 1")
        self.root = Path(root)
        self._conflict_policy = conflict_policy
        self._rules: tuple[Rule, ...] = default_rules() if rules is None else tuple(rules)
        self._poll_interval = poll_interval
        self._max_workers = max_workers
        self._organizer = organizer
        self._clock = clock
        self._on_result = on_result
        self._on_error = on_error
        self._on_notice = on_notice
        self._tracker = ReadinessTracker(settle_seconds)
        self._inflight: dict[str, Fingerprint] = {}
        self._executor: ThreadPoolExecutor | None = None
        self._results: queue.SimpleQueue[
            tuple[str, Fingerprint, OrganizeResult | Exception | None]
        ] = queue.SimpleQueue()
        self._target_locks: dict[str, threading.Lock] = {}
        self._target_locks_guard = threading.Lock()
        self._reported_notices: set[str] = set()
        self._notice_lock = threading.Lock()
        self._pending_notices: queue.SimpleQueue[str] = queue.SimpleQueue()

    def run(self, stop_event: threading.Event | None = None) -> None:
        """循环扫描直到 ``stop_event`` 被设置；退出前等待进行中的整理结束。"""
        stop = threading.Event() if stop_event is None else stop_event
        executor = ThreadPoolExecutor(
            max_workers=self._max_workers, thread_name_prefix="pouchy-watch"
        )
        self._executor = executor
        try:
            while not stop.is_set():
                self._poll()
                stop.wait(self._poll_interval)
        finally:
            self._executor = None
            executor.shutdown(wait=True, cancel_futures=True)
            self._collect_results(self._clock())
            self._inflight.clear()

    def _poll(self) -> None:
        now = self._clock()
        self._collect_results(now)
        executor = self._executor
        if executor is None:
            return
        snapshot = self._snapshot()
        self._tracker.observe(now, snapshot)
        excluded = frozenset(self._inflight)
        with occupancy_support.occupancy_round(fresh=True):
            for name, fingerprint in self._tracker.candidates(now, excluded=excluded):
                assessment = self._assess_candidate(self.root / name)
                if assessment is None:
                    continue
                self._queue_notices(assessment.notices)
                if assessment.reason is not None:
                    # 等待中的文件（占用、aria2 未完成等）每个静默期重探一次，避免每轮都探测。
                    self._tracker.mark_retry(name, now)
                    continue
                self._inflight[name] = fingerprint
                executor.submit(self._organize_one, name, fingerprint, self._target_directory(name))
        self._dispatch_notices()

    def _snapshot(self) -> dict[str, Fingerprint]:
        """读取根目录第一层的文件状态；子文件夹（含符号链接指向的目录）不进入。"""
        snapshot: dict[str, Fingerprint] = {}
        try:
            with os.scandir(self.root) as entries:
                for entry in entries:
                    try:
                        if not entry.is_file(follow_symlinks=True):
                            continue
                        # Windows 上 DirEntry.stat() 的 st_dev/st_ino 为 0，
                        # 与移动前用 Path.stat() 复核的值不一致，这里直接 stat 路径。
                        info = os.stat(entry.path, follow_symlinks=True)
                    except OSError:
                        continue
                    snapshot[entry.name] = (
                        info.st_dev,
                        info.st_ino,
                        info.st_size,
                        info.st_mtime_ns,
                    )
        except OSError:
            return {}
        return snapshot

    def _assess_candidate(self, path: Path) -> FileAssessment | None:
        """复用整理层的「是否可整理」判断；属性读不到时留到下次扫描。"""
        try:
            return assess_file(self.root, path)
        except OSError:
            return None

    def _queue_notices(self, notices: Sequence[str]) -> None:
        if not notices:
            return
        with self._notice_lock:
            fresh = [notice for notice in notices if notice not in self._reported_notices]
            self._reported_notices.update(fresh)
        for notice in fresh:
            self._pending_notices.put(notice)

    def _dispatch_notices(self) -> None:
        while True:
            try:
                notice = self._pending_notices.get_nowait()
            except queue.Empty:
                return
            occupancy_support.logger.warning(notice)
            if self._on_notice is not None:
                self._on_notice(notice)

    def _target_directory(self, name: str) -> Path | None:
        rule = find_rule(name, self._rules)
        if rule is None:
            return None
        return rule.target_directory(self.root)

    def _target_lock(self, target_directory: Path | None) -> threading.Lock:
        key = (
            "" if target_directory is None else os.path.normcase(os.path.realpath(target_directory))
        )
        with self._target_locks_guard:
            lock = self._target_locks.get(key)
            if lock is None:
                lock = threading.Lock()
                self._target_locks[key] = lock
            return lock

    def _unchanged(self, name: str, fingerprint: Fingerprint) -> bool:
        """提交整理前复核：文件状态未变且仍通过完成判定。"""
        path = self.root / name
        try:
            info = path.stat()
            if not stat.S_ISREG(info.st_mode):
                return False
            current = (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns)
            if current != fingerprint:
                return False
            assessment = assess_file(self.root, path)
        except OSError:
            return False
        self._queue_notices(assessment.notices)
        return assessment.reason is None

    def _organize_one(
        self, name: str, fingerprint: Fingerprint, target_directory: Path | None
    ) -> None:
        outcome: OrganizeResult | Exception | None
        try:
            with self._target_lock(target_directory):
                with occupancy_support.occupancy_round(fresh=True):
                    # 取得目标文件夹的移动锁后再复核，避免等锁期间文件被追加写入却仍被搬走。
                    if not self._unchanged(name, fingerprint):
                        outcome = None
                    else:
                        outcome = self._organizer(
                            self.root,
                            conflict_policy=self._conflict_policy,
                            rules=self._rules,
                            only=[name],
                        )
        except Exception as exc:  # noqa: BLE001 - 后台任务的异常交给主线程汇报
            outcome = exc
        self._results.put((name, fingerprint, outcome))

    def _collect_results(self, now: float) -> None:
        while True:
            try:
                name, fingerprint, outcome = self._results.get_nowait()
            except queue.Empty:
                break
            self._inflight.pop(name, None)
            self._handle_outcome(name, fingerprint, outcome, now)
        self._dispatch_notices()

    def _handle_outcome(
        self,
        name: str,
        fingerprint: Fingerprint,
        outcome: OrganizeResult | Exception | None,
        now: float,
    ) -> None:
        if isinstance(outcome, OrganizeResult):
            self._queue_notices(outcome.notices)
        if isinstance(outcome, Exception):
            self._report_error(outcome)
            if self._tracker.fingerprint(name) == fingerprint:
                self._tracker.mark_retry(name, now)
            return
        if outcome is None:
            if self._tracker.fingerprint(name) == fingerprint:
                self._tracker.mark_retry(name, now)
            return
        if outcome.moved or outcome.skipped:
            if self._on_result is not None:
                self._on_result(outcome)
        if self._tracker.fingerprint(name) != fingerprint:
            return
        if any(record.source.name == name for record in outcome.moved):
            self._tracker.mark_moved(name)
            return
        skip = next((record for record in outcome.skipped if record.path.name == name), None)
        if skip is None:
            self._tracker.mark_retry(name, now)
            return
        if skip.reason in RETRY_REASONS or skip.reason.startswith(REASON_MOVE_FAILED_PREFIX):
            self._tracker.mark_retry(name, now)
            return
        self._tracker.mark_ignored(name)

    def _report_error(self, error: Exception) -> None:
        if self._on_error is None:
            raise error
        self._on_error(error)


def watch_directory(
    root: Path,
    *,
    conflict_policy: str = DEFAULT_CONFLICT_POLICY,
    rules: Sequence[Rule] | None = None,
    poll_interval: float = DEFAULT_POLL_INTERVAL,
    settle_seconds: float = DEFAULT_SETTLE_SECONDS,
    max_workers: int = DEFAULT_MAX_WORKERS,
    lock_path: Path | None = None,
    stop_event: threading.Event | None = None,
    on_start: Callable[[], None] | None = None,
    on_result: Callable[[OrganizeResult], None] | None = None,
    on_error: Callable[[Exception], None] | None = None,
    on_notice: Callable[[str], None] | None = None,
) -> None:
    """运行常驻监控直到 ``stop_event`` 被设置（命令行里按 Ctrl+C 停止）。

    同一时间只允许一个常驻实例（跨进程文件锁）：已有实例运行时抛出
    :class:`AlreadyRunningError`，不会整理任何文件。锁在监控结束（含异常）后释放。
    """
    root = Path(root)
    if conflict_policy not in CONFLICT_POLICIES:
        allowed = "、".join(CONFLICT_POLICIES)
        raise ValueError(f"冲突策略必须是 {allowed} 之一，当前为 {conflict_policy!r}")
    try:
        is_dir = root.is_dir()
    except OSError as exc:
        raise WatchError(f"无法读取监控目录：{root}（{exc}）") from exc
    if not is_dir:
        raise WatchError(f"监控目录不存在或不是目录：{root}")
    try:
        with os.scandir(root) as entries:
            next(entries, None)
    except OSError as exc:
        raise WatchError(f"无法读取监控目录：{root}（{exc}）") from exc

    lock = InstanceLock(
        lock_path if lock_path is not None else default_watch_lock_path(),
        root=root,
    )
    if not lock.try_acquire():
        raise AlreadyRunningError(_already_running_message(read_lock_owner(lock.path)))
    try:
        if on_start is not None:
            on_start()
        watcher = Watcher(
            root,
            conflict_policy=conflict_policy,
            rules=rules,
            poll_interval=poll_interval,
            settle_seconds=settle_seconds,
            max_workers=max_workers,
            on_result=on_result,
            on_error=on_error,
            on_notice=on_notice,
        )
        watcher.run(stop_event)
    finally:
        lock.release()
