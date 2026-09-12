"""弹幕连接与渲染运行状态。"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from time import time


class ConnectionPhase(StrEnum):
    IDLE = "idle"
    CONNECTING = "connecting"
    CONNECTED = "connected"
    RECONNECTING = "reconnecting"
    STOPPED = "stopped"
    ERROR = "error"


@dataclass(frozen=True, slots=True)
class DanmakuConnectionState:
    room_id: str
    connection_id: int
    phase: ConnectionPhase
    attempt: int = 0
    retry_in: float = 0.0
    detail: str = ""
    timestamp: float = field(default_factory=time)

    @property
    def label(self) -> str:
        if self.phase is ConnectionPhase.CONNECTED:
            return "已连接"
        if self.phase is ConnectionPhase.CONNECTING:
            return "连接中"
        if self.phase is ConnectionPhase.RECONNECTING:
            return f"重连 {self.attempt}"
        if self.phase is ConnectionPhase.ERROR:
            return "连接异常"
        if self.phase is ConnectionPhase.STOPPED:
            return "已停止"
        return "未连接"


def retry_delay(attempt: int, *, random_value: float, cap=30.0) -> float:
    """Return capped exponential backoff with bounded positive jitter."""

    base = min(float(cap), 1.0 * (2 ** min(max(0, int(attempt) - 1), 5)))
    jitter = min(3.0, base * 0.25) * min(1.0, max(0.0, float(random_value)))
    return min(float(cap), base + jitter)


@dataclass(frozen=True, slots=True)
class DanmakuRuntimeMetrics:
    active_sprites: int = 0
    pending_sprites: int = 0
    cache_size: int = 0
    cache_hits: int = 0
    cache_misses: int = 0
    cache_dropped: int = 0
    filtered_events: int = 0
    rendered_events: int = 0
    degraded: bool = False

    @property
    def cache_hit_rate(self) -> int:
        total = self.cache_hits + self.cache_misses
        return int(round(self.cache_hits * 100 / total)) if total else 100
