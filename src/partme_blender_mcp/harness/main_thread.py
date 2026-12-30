"""Queue command work for execution on Blender's owning thread."""

from __future__ import annotations

import queue
import threading
from dataclasses import dataclass, field
from collections.abc import Callable

from .errors import HarnessError


@dataclass(frozen=True)
class NextTick:
    """文件读取通知处理完之后才能在 Blender 主线程继续。"""

    finish: Callable[[], object]


@dataclass
class _WorkItem:
    callback: Callable[[], object]
    completed: threading.Event = field(default_factory=threading.Event)
    result: object = None
    error: BaseException | None = None
    cancelled: bool = False


class MainThreadExecutor:
    def __init__(self, owner_thread_id: int | None = None):
        self.owner_thread_id = owner_thread_id or threading.get_ident()
        self._queue: queue.Queue[_WorkItem] = queue.Queue()
        self._continuation: _WorkItem | None = None

    def submit(self, callback: Callable[[], object], *, timeout: float = 30.0):
        if threading.get_ident() == self.owner_thread_id:
            return callback()
        item = _WorkItem(callback=callback)
        self._queue.put(item)
        if not item.completed.wait(timeout):
            item.cancelled = True
            raise HarnessError("COMMAND_TIMEOUT", f"main-thread command timed out after {timeout}s", retryable=True)
        if item.error is not None:
            raise item.error
        return item.result

    def _next(self):
        if self._continuation is not None:
            item, self._continuation = self._continuation, None
            return item
        return self._queue.get_nowait()

    def pump(self, *, limit: int = 64) -> int:
        if threading.get_ident() != self.owner_thread_id:
            raise HarnessError("MAIN_THREAD_REQUIRED", "command queue must be pumped by Blender's main thread")
        processed = 0
        while processed < limit:
            # 请求超时可取消未开始的命令。文件已经载入时，仍要完成修改标记与事务核验。
            continuing = self._continuation is not None
            try:
                item = self._next()
            except queue.Empty:
                break
            if continuing or not item.cancelled:
                try:
                    result = item.callback()
                    if isinstance(result, NextTick):
                        # 必须先于其他写入及查询完成。即使本轮还有余量，也要把控制权交还给 Blender。
                        item.callback = result.finish
                        self._continuation = item
                        return processed + 1
                    item.result = result
                except BaseException as exc:
                    item.error = exc
            item.completed.set()
            processed += 1
        return processed

    def blender_timer_callback(self):
        self.pump(limit=1)
        return 0.02

    @property
    def pending_count(self):
        return self._queue.qsize() + int(self._continuation is not None)

    def cancel_pending(self, code="SESSION_REVOKED"):
        while True:
            try:
                item = self._next()
            except queue.Empty:
                return
            item.cancelled = True
            item.error = HarnessError(code, "pending command cancelled at a user-control boundary")
            item.completed.set()
