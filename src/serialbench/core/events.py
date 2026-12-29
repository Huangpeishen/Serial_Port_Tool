from __future__ import annotations

"""进程内事件总线：领域层不依赖 Qt，UI 侧批量消费。"""

import threading
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Callable


@dataclass
class Event:
    kind: str
    payload: dict[str, Any] = field(default_factory=dict)


class EventBus:
    """线程安全的轻量发布/订阅。

    订阅按事件 kind 精确匹配；``"*"`` 为通配。回调在读线程内同步执行，
    订阅者必须自己保证不做重活（UI 通过队列批量拉取）。
    """

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._subs: dict[str, list[Callable[[Event], None]]] = {}
        self._queue: deque[Event] = deque()
        self._queue_lock = threading.Lock()
        self._max_queue = 5000
        self.dropped = 0

    def subscribe(self, kind: str, callback: Callable[[Event], None]) -> Callable[[], None]:
        with self._lock:
            self._subs.setdefault(kind, []).append(callback)

        def unsubscribe() -> None:
            with self._lock:
                try:
                    self._subs.get(kind, []).remove(callback)
                except ValueError:
                    pass

        return unsubscribe

    def publish(self, kind: str, **payload: Any) -> None:
        event = Event(kind, payload)
        with self._queue_lock:
            if len(self._queue) >= self._max_queue:
                drop = max(1, self._max_queue // 5)
                for _ in range(drop):
                    try:
                        self._queue.popleft()
                    except IndexError:
                        break
                self.dropped += drop
            self._queue.append(event)
        with self._lock:
            callbacks = list(self._subs.get(kind, ())) + list(self._subs.get("*", ()))
        for cb in callbacks:
            try:
                cb(event)
            except Exception:  # 订阅者异常不能影响采集线程
                pass

    def poll(self, limit: int = 500) -> list[Event]:
        """UI 定时批量取事件（不破坏订阅机制）。"""
        with self._queue_lock:
            count = min(limit, len(self._queue))
            return [self._queue.popleft() for _ in range(count)]

    def clear(self) -> None:
        with self._queue_lock:
            self._queue.clear()


BUS = EventBus()
