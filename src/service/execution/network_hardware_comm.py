"""网络 / 硬件通信模块 (Network/HardwareComm)。

异步收发外部数据：
- 发送：经线程处理器异步执行（可注入实际发送逻辑）
- 接收：外部数据到达后，经线程处理器分发到接收回调

对应架构关系：
- 网络/硬件通信模块 -> 线程处理器 : 异步执行
"""

from __future__ import annotations

import threading
from concurrent.futures import Future
from typing import Any, Callable


class NetworkHardwareComm:
    """网络 / 硬件通信模块：异步收发外部数据。"""

    def __init__(
        self,
        thread_processor: Any | None = None,
        send_fn: Callable[[Any], Any] | None = None,
        log_service: Callable[[dict], None] | None = None,
    ) -> None:
        self._lock = threading.RLock()
        self._tp = thread_processor            # ThreadProcessor
        self._send_fn = send_fn                # 实际发送逻辑（可注入）
        self._receive_callback: Callable[[Any], None] | None = None
        self._log_service = log_service

    def set_thread_processor(self, thread_processor: Any) -> None:
        """设置线程处理器。"""
        with self._lock:
            self._tp = thread_processor

    def set_send_fn(self, send_fn: Callable[[Any], Any]) -> None:
        """设置实际发送逻辑：fn(data) -> 发送结果。"""
        with self._lock:
            self._send_fn = send_fn

    def set_receive_callback(self, callback: Callable[[Any], None]) -> None:
        """设置接收回调：外部数据到达时调用。"""
        with self._lock:
            self._receive_callback = callback

    # ------------------------------------------------------------------
    # 发送（异步执行）
    # ------------------------------------------------------------------

    def send_async(
        self,
        requester: str,
        data: Any,
        callback: Callable[[Any], None] | None = None,
    ) -> Future:
        """经线程处理器异步发送数据。"""
        with self._lock:
            tp = self._tp
        if tp is None or not tp.running:
            raise RuntimeError("thread processor is not running")

        def _task() -> Any:
            result = self._do_send(data)
            if callback is not None:
                callback(result)
            return result

        return tp.submit(_task)

    def send(
        self,
        requester: str,
        data: Any,
        timeout: float | None = None,
    ) -> Any:
        """同步发送数据。"""
        future = self.send_async(requester, data)
        return future.result(timeout=timeout)

    # ------------------------------------------------------------------
    # 接收（外部数据到达 -> 线程处理器分发）
    # ------------------------------------------------------------------

    def receive(self, data: Any) -> Future:
        """外部数据到达：经线程处理器分发到接收回调。"""
        with self._lock:
            tp = self._tp
        if tp is None or not tp.running:
            raise RuntimeError("thread processor is not running")

        def _task() -> Any:
            with self._lock:
                callback = self._receive_callback
            if callback is not None:
                callback(data)
            if self._log_service is not None:
                self._log_service({"event": "comm_receive", "ok": True})
            return data

        return tp.submit(_task)

    # ------------------------------------------------------------------
    # 内部
    # ------------------------------------------------------------------

    def _do_send(self, data: Any) -> Any:
        """执行发送：默认仅记录，可注入实际逻辑。"""
        with self._lock:
            send_fn = self._send_fn
        result = send_fn(data) if send_fn is not None else None
        if self._log_service is not None:
            self._log_service({"event": "comm_send", "ok": True})
        return result

    def __repr__(self) -> str:
        with self._lock:
            return (
                f"NetworkHardwareComm(tp={'set' if self._tp else 'none'}, "
                f"send_fn={'set' if self._send_fn else 'none'}, "
                f"recv_cb={'set' if self._receive_callback else 'none'})"
            )
