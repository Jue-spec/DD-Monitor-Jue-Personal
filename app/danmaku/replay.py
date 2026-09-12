"""JSONL recording with a bounded queue and one lazy disk writer."""

from __future__ import annotations

import json
import logging
import queue
import threading
import time
from dataclasses import fields
from pathlib import Path

from app.danmaku.events import DanmakuEvent

_EVENT_FIELDS = tuple(field.name for field in fields(DanmakuEvent))
_STOP = object()


def _serialize(event):
    # Events contain immutable scalar fields; recursive deepcopy via asdict is
    # unnecessary on this hot path.
    return json.dumps({name: getattr(event, name) for name in _EVENT_FIELDS}, ensure_ascii=False, separators=(",", ":")) + "\n"


class DanmakuEventRecorder:
    """Nonblocking admission; flush/close wait for accepted events to be written.

    Overflow rejects the newest event and increments dropped_count. A disk
    failure is retained in error and re-raised by flush/close. Constructing a
    disabled recorder creates no files or threads.
    """

    def __init__(self, path, *, enabled=True, flush_every=20, max_pending=4096):
        self.path = Path(path)
        self.enabled = bool(enabled)
        self.flush_every = max(1, int(flush_every))
        self._queue = queue.Queue(maxsize=max(1, int(max_pending)))
        self._lock = threading.Lock()
        self._thread = None
        self._closed = False
        self._closing = False
        self.error = None
        self.dropped_count = 0

    def append(self, event: DanmakuEvent):
        if not isinstance(event, DanmakuEvent):
            raise TypeError("recorder only accepts DanmakuEvent")
        with self._lock:
            if not self.enabled or self._closing or self.error is not None:
                return False
            if self._thread is None:
                self._thread = threading.Thread(target=self._write, name="danmaku-recorder", daemon=True)
                self._thread.start()
            try:
                self._queue.put_nowait(event)
            except queue.Full:
                self.dropped_count += 1
                return False
        return True

    @property
    def pending_count(self):
        return self._queue.qsize()

    def _write(self):
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("a", encoding="utf-8", newline="\n") as stream:
                pending = 0
                while True:
                    if self._closing and self._queue.empty():
                        return
                    try:
                        item = self._queue.get(timeout=0.5)
                    except queue.Empty:
                        if pending:
                            stream.flush()
                            pending = 0
                        continue
                    if item is _STOP:
                        return
                    if isinstance(item, threading.Event):
                        stream.flush()
                        pending = 0
                        item.set()
                        continue
                    stream.write(_serialize(item))
                    pending += 1
                    if pending >= self.flush_every:
                        stream.flush()
                        pending = 0
        except Exception as exc:
            self.error = exc
            logging.exception("弹幕记录写入失败")

    def _check_error(self):
        if self.error is not None:
            raise OSError("弹幕记录写入失败") from self.error

    def flush(self, timeout=5.0):
        deadline = time.monotonic() + max(0.0, timeout)
        with self._lock:
            self._check_error()
            if self._thread is None or self._closed:
                return
            if self._closing:
                raise RuntimeError("弹幕记录正在关闭")
            barrier = threading.Event()
            try:
                self._queue.put(barrier, timeout=timeout)
            except queue.Full as exc:
                self._check_error()
                raise TimeoutError("弹幕记录队列未能排空") from exc
        if not barrier.wait(max(0.0, deadline - time.monotonic())):
            self._check_error()
            raise TimeoutError("弹幕记录刷新超时")
        self._check_error()

    def close(self, timeout=5.0):
        with self._lock:
            if self._closed:
                self._check_error()
                return
            self._closing = True
            thread = self._thread
            if thread is not None and thread.is_alive():
                try:
                    self._queue.put_nowait(_STOP)
                except queue.Full:
                    # The worker also exits when closing and its queue empties.
                    # A timed-out close remains joinable by the next call.
                    pass
        if thread is not None:
            thread.join(timeout)
            if thread.is_alive():
                raise TimeoutError("弹幕记录关闭超时")
        self._closed = True
        self._check_error()

    def load(self) -> list[DanmakuEvent]:
        self.flush()
        return load_events(self.path) if self.path.exists() else []


def dump_events(path, events) -> int:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    count = 0
    with target.open("w", encoding="utf-8", newline="\n") as stream:
        for event in events:
            stream.write(_serialize(event))
            count += 1
    return count


def iter_events(path):
    """Stream large replay files without retaining the complete recording."""
    with Path(path).open("r", encoding="utf-8") as stream:
        for line_number, line in enumerate(stream, 1):
            text = line.strip()
            if not text:
                continue
            try:
                yield DanmakuEvent(**json.loads(text))
            except (TypeError, ValueError) as exc:
                raise ValueError(f"无效弹幕回放记录，第 {line_number} 行") from exc


def load_events(path) -> list[DanmakuEvent]:
    return list(iter_events(path))


load_replay_events = load_events
