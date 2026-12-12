"""Bounded scheduler for CPU heavy display preview builds.

One native build may run at a time and at most one request waits. Replacing or
cancelling a request publishes a terminal status immediately; a running native
slot remains occupied until its worker actually returns.
"""

from __future__ import annotations

from concurrent.futures import Executor, Future
from dataclasses import dataclass
from threading import RLock
from typing import Any, Callable

from core.contracts.model_messages import PreviewStatus


@dataclass
class _Request:
    consumer: str
    request_id: str
    work: Callable[[Callable[[], bool]], tuple[PreviewStatus, Any]]
    deliver: Callable[[PreviewStatus, Any | None], None]
    cancelled: bool = False
    terminal: bool = False


class PreviewQueue:
    def __init__(self, executor: Executor) -> None:
        self._executor = executor
        self._lock = RLock()
        self._active: _Request | None = None
        self._waiting: _Request | None = None
        self._closed = False

    def submit(
        self,
        request_id: str,
        work: Callable[[Callable[[], bool]], tuple[PreviewStatus, Any]],
        deliver: Callable[[PreviewStatus, Any | None], None],
        consumer: str = "default",
    ) -> None:
        request = _Request(consumer, request_id, work, deliver)
        replaced = None
        start = False
        with self._lock:
            if self._closed:
                replaced = (request, "CANCELLED", "preview queue stopped")
            elif self._active is None:
                self._active = request
                start = True
            elif self._waiting is not None and self._waiting.consumer != consumer:
                replaced = (request, "BUSY", "显示几何等待槽已被占用。")
            else:
                if self._waiting is not None:
                    replaced = (self._waiting, "REPLACED", "已由较新的预览请求替换。")
                self._waiting = request
        if replaced:
            self._terminal(*replaced)
        if start:
            self._start(request)

    def cancel(self, request_id: str, reason: str = "preview request cancelled", consumer: str = "default") -> bool:
        target = None
        with self._lock:
            if self._waiting is not None and self._waiting.request_id == request_id and self._waiting.consumer == consumer:
                target, self._waiting = self._waiting, None
            elif self._active is not None and self._active.request_id == request_id and self._active.consumer == consumer:
                target = self._active
                target.cancelled = True
            else:
                return False
        if target is not None:
            self._terminal(target, "CANCELLED", reason)
        return True

    def close(self) -> None:
        pending = None
        active = None
        with self._lock:
            self._closed = True
            pending, self._waiting = self._waiting, None
            active = self._active
            if active is not None:
                active.cancelled = True
        if pending is not None:
            self._terminal(pending, "CANCELLED", "preview queue stopped")
        if active is not None:
            self._terminal(active, "CANCELLED", "preview queue stopped")

    def _start(self, request: _Request) -> None:
        try:
            future = self._executor.submit(request.work, lambda: request.cancelled)
        except Exception as exc:
            next_request = None
            with self._lock:
                if self._active is request:
                    self._active = None
                    next_request = self._take_waiting_locked()
            try:
                self._terminal(request, "FAILED", str(exc))
            finally:
                if next_request is not None:
                    self._start(next_request)
            return
        future.add_done_callback(lambda done: self._finished(request, done))

    def _finished(self, request: _Request, future: Future) -> None:
        try:
            status, output = future.result()
        except BaseException as exc:
            status = PreviewStatus(request.request_id, "FAILED", reason=str(exc))
            output = None
        deliver = False
        next_request = None
        with self._lock:
            still_current = self._active is request
            if still_current:
                self._active = None
                if not request.terminal:
                    request.terminal = True
                    deliver = True
                    if request.cancelled:
                        status = PreviewStatus(request.request_id, "CANCELLED", reason="预览已取消。")
                        output = None
                next_request = self._take_waiting_locked()
        try:
            if deliver:
                request.deliver(status, output)
        finally:
            if next_request is not None:
                self._start(next_request)

    def _take_waiting_locked(self) -> _Request | None:
        if self._closed or self._active is not None or self._waiting is None:
            return None
        request, self._waiting = self._waiting, None
        self._active = request
        return request

    def _terminal(self, request: _Request, state: str, reason: str) -> None:
        with self._lock:
            if request.terminal:
                return
            request.terminal = True
        request.deliver(PreviewStatus(request.request_id, state, reason=reason), None)
