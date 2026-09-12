# -*- coding: utf-8 -*-
"""弹幕渲染器。"""

from collections import OrderedDict
from dataclasses import dataclass, field, replace
import logging
import threading
import time
import weakref

from PySide6.QtCore import QObject, QRunnable, QRectF, Qt, QThread, QThreadPool, Signal, Slot
from PySide6.QtGui import QColor, QFont, QFontMetrics, QImage, QPainter, QPainterPath, QPen

from app.danmaku.layout import BottomLayout, RollLayout, TopLayout


@dataclass(frozen=True)
class DanmakuStyle:
    font_family: str = "Microsoft YaHei"
    font_size: int = 36
    bold: bool = True
    stroke_width: float = 3.0
    stroke_color: str = "#000000"
    opacity: float = 0.85
    display_ratio: float = 0.55
    shadow_enabled: bool = False
    shadow_strength: int = 35
    device_pixel_ratio: float = 1.0


@dataclass
class CachedSprite:
    key: tuple
    image: QImage
    width: int
    height: int
    layout_height: int


@dataclass
class ActiveDanmaku:
    sprite: CachedSprite
    kind: str
    y: float
    width: int
    height: int
    start_time: float
    start_x: float
    speed: float
    expire_time: float = 0.0


@dataclass(frozen=True)
class DanmakuItemData:
    text: str
    color: str = "#FFFFFF"
    kind: str = "scroll"
    uname: str = ""
    created_at: float = field(default_factory=time.monotonic)


@dataclass(frozen=True)
class DanmakuFilterResult:
    filtered: bool = False
    reason: str = ""


class DanmakuDataFilter:
    def filter(self, item: DanmakuItemData, renderer):
        return DanmakuFilterResult()


class DanmakuLayoutFilter:
    def filter(self, item: DanmakuItemData, placement, renderer):
        return DanmakuFilterResult()


class EmptyTextFilter(DanmakuDataFilter):
    def filter(self, item: DanmakuItemData, renderer):
        if not item.text.strip():
            return DanmakuFilterResult(True, "empty_text")
        return DanmakuFilterResult()


_SPRITE_POOL = None


def _sprite_pool():
    global _SPRITE_POOL
    if _SPRITE_POOL is None:
        _SPRITE_POOL = QThreadPool()
        _SPRITE_POOL.setMaxThreadCount(max(1, min(2, QThread.idealThreadCount())))
        _SPRITE_POOL.setExpiryTimeout(10_000)
    return _SPRITE_POOL


class _SpriteRenderTask(QRunnable):
    def __init__(self, cache, key, text, color, style, generation, cancelled):
        super().__init__()
        self._cache_ref = weakref.ref(cache)
        self._key = key
        self._text = text
        self._color = color
        self._style = style
        self._generation = generation
        self._cancelled = cancelled

    def run(self):
        sprite = None
        try:
            if not self._cancelled.is_set():
                sprite = DanmakuImageCache._render_sprite(self._key, self._text, self._color, self._style)
        except Exception:
            logging.exception("弹幕文字绘制失败")
        cache = self._cache_ref()
        if cache is None:
            return
        try:
            cache._sprite_rendered.emit(self._key, self._generation, sprite)
        except RuntimeError:
            return


class DanmakuImageCache(QObject):
    """LRU sprite cache with bounded asynchronous miss rendering."""

    _sprite_rendered = Signal(object, int, object)

    def __init__(self, max_items=128, max_pending=256, parent=None, *, max_bytes=16 * 1024 * 1024):
        super().__init__(parent)
        self._cache = OrderedDict()
        self._pending = {}
        self._pending_count = 0
        self._max_items = max(32, int(max_items))
        self._max_pending = max(1, int(max_pending))
        self._max_bytes = max(1, int(max_bytes))
        self._cache_bytes = 0
        self._generation = 0
        self._cancelled = threading.Event()
        self._jobs = set()
        self._hits = 0
        self._misses = 0
        self._dropped_requests = 0
        self._sprite_rendered.connect(self._on_sprite_rendered)

    def _cached_sprite(self, key):
        sprite = self._cache.get(key)
        if sprite is not None:
            self._cache.move_to_end(key)
        return sprite

    def _store_sprite(self, sprite):
        previous = self._cache.pop(sprite.key, None)
        if previous is not None:
            self._cache_bytes -= previous.image.sizeInBytes()
        size = sprite.image.sizeInBytes()
        if size > self._max_bytes:
            return
        self._cache[sprite.key] = sprite
        self._cache_bytes += size
        while len(self._cache) > self._max_items or self._cache_bytes > self._max_bytes:
            _, removed = self._cache.popitem(last=False)
            self._cache_bytes -= removed.image.sizeInBytes()

    def get_or_create(self, text, color, style: DanmakuStyle):
        """Synchronously fetch a sprite for tests and explicit pre-warming."""
        key = self._build_key(text, color, style)
        sprite = self._cached_sprite(key)
        if sprite is not None:
            return sprite
        sprite = self._render_sprite(key, text, color, style)
        self._store_sprite(sprite)
        return sprite

    def get_or_request(self, text, color, style: DanmakuStyle, callback):
        """Return a hit immediately or queue one bounded background render."""
        key = self._build_key(text, color, style)
        sprite = self._cached_sprite(key)
        if sprite is not None:
            self._hits += 1
            return sprite
        self._misses += 1
        if self._pending_count >= self._max_pending:
            self._dropped_requests += 1
            return None

        callbacks = self._pending.get(key)
        if callbacks is None:
            # Include cancelled jobs until their completion signal arrives, so
            # repeatedly changing size/room cannot flood the shared pool.
            if len(self._jobs) >= self._max_pending:
                self._dropped_requests += 1
                return None
            callbacks = []
            self._pending[key] = callbacks
            self._jobs.add((self._generation, key))
            _sprite_pool().start(_SpriteRenderTask(self, key, text, color, style, self._generation, self._cancelled))
        callbacks.append(callback)
        self._pending_count += 1
        return None

    @property
    def pending_count(self):
        return self._pending_count

    @property
    def max_pending(self):
        return self._max_pending

    @property
    def cache_size(self):
        return len(self._cache)

    @property
    def cache_bytes(self):
        return self._cache_bytes

    @property
    def inflight_count(self):
        return len(self._jobs)

    @property
    def cache_hits(self):
        return self._hits

    @property
    def cache_misses(self):
        return self._misses

    @property
    def cache_hit_rate(self):
        total = self._hits + self._misses
        return 1.0 if total <= 0 else self._hits / total

    @property
    def dropped_requests(self):
        return self._dropped_requests

    def cancel_pending(self):
        self._cancelled.set()
        self._cancelled = threading.Event()
        self._generation += 1
        self._pending.clear()
        self._pending_count = 0

    @Slot(object, int, object)
    def _on_sprite_rendered(self, key, generation, sprite):
        self._jobs.discard((generation, key))
        if generation != self._generation:
            return
        callbacks = self._pending.pop(key, None)
        if callbacks is None:
            return
        self._pending_count = max(0, self._pending_count - len(callbacks))
        if not isinstance(sprite, CachedSprite):
            return
        self._store_sprite(sprite)
        for callback in callbacks:
            callback(sprite)

    @staticmethod
    def _build_key(text, color, style: DanmakuStyle):
        return (
            text, color, style.font_family, style.font_size, style.bold,
            style.stroke_width, style.stroke_color, style.shadow_enabled, style.shadow_strength,
            style.device_pixel_ratio,
        )

    @staticmethod
    def _render_sprite(key, text, color, style: DanmakuStyle):
        font = QFont(style.font_family)
        # The renderer and lane allocator use logical pixels, just like the
        # Fluent UI fonts. Point sizes would inflate text again at 96+ DPI.
        font.setPixelSize(style.font_size)
        # 600 比 Qt 默认的 700 粗体更接近视频弹幕的清晰字重，描边负责
        # 提升复杂画面上的可读性，避免填充笔画糊成一团。
        font.setWeight(QFont.Weight.DemiBold if style.bold else QFont.Weight.Normal)
        font.setStyleStrategy(QFont.StyleStrategy.PreferAntialias)

        path = QPainterPath()
        path.addText(0, 0, font, text)
        bounds = path.boundingRect()
        metrics = QFontMetrics(font)
        shadow_offset = max(0.0, style.shadow_strength / 20.0) if style.shadow_enabled else 0.0
        padding = int(style.stroke_width * 2 + 6 + shadow_offset * 2 + 0.999)
        logical_width = max(1, int(bounds.width() + padding * 2 + 0.999))
        logical_height = max(1, int(bounds.height() + padding * 2 + shadow_offset + 0.999))
        dpr = min(max(float(style.device_pixel_ratio), 1.0), 4.0)
        width = max(1, int(logical_width * dpr + 0.999))
        height = max(1, int(logical_height * dpr + 0.999))
        layout_height = min(
            logical_height,
            max(
                metrics.height() + int(round(style.stroke_width * 2 + shadow_offset * 0.5)),
                int(round(style.font_size * 1.05)),
            ),
        )

        image = QImage(width, height, QImage.Format_ARGB32_Premultiplied)
        image.setDevicePixelRatio(dpr)
        image.fill(Qt.transparent)

        painter = QPainter(image)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setRenderHint(QPainter.TextAntialiasing)
        # QPainter already applies the QImage devicePixelRatio transform.
        painter.translate(padding - bounds.left(), padding - bounds.top())
        if style.shadow_enabled and style.shadow_strength > 0:
            shadow_alpha = min(180, 30 + int(style.shadow_strength * 1.2))
            shadow_color = QColor(0, 0, 0, shadow_alpha)
            painter.fillPath(path.translated(shadow_offset, shadow_offset), shadow_color)
        pen = QPen(QColor(style.stroke_color), style.stroke_width)
        pen.setJoinStyle(Qt.RoundJoin)
        painter.setPen(pen)
        painter.drawPath(path)
        painter.fillPath(path, QColor(color))
        painter.end()
        return CachedSprite(
            key=key,
            image=image,
            width=logical_width,
            height=logical_height,
            layout_height=layout_height,
        )


class DanmakuRenderer:
    ROLL_KIND = "scroll"
    TOP_KIND = "top"
    BOTTOM_KIND = "bottom"
    _FIXED_DURATION = 5.0
    _MAX_FIXED_PER_KIND = 20

    def __init__(self):
        self._style = DanmakuStyle()
        self._roll_layout = RollLayout()
        self._top_layout = TopLayout()
        self._bottom_layout = BottomLayout()
        self._image_cache = DanmakuImageCache(max_items=128, max_pending=256)
        self._active = []
        self._render_generation = 0
        self._enabled = True
        self._roll_duration = 12.0
        self._viewport_width = 0
        self._viewport_height = 0
        self._update_callback = None
        self._data_filters = [EmptyTextFilter()]
        self._layout_filters = []
        self._top_enabled = True
        self._bottom_enabled = True
        self._rendered_events = 0
        self._filtered_events = 0
        self._degraded_until = 0.0
        self._admission_counter = 0

    def initialize_gl(self):
        return

    def cleanup_gl(self):
        return

    def cleanup_file(self):
        return

    def setUpdateCallback(self, callback):
        self._update_callback = callback

    def setDataFilters(self, filters):
        self._data_filters = list(filters or [EmptyTextFilter()])
        if not self._data_filters:
            self._data_filters = [EmptyTextFilter()]

    def setLayoutFilters(self, filters):
        self._layout_filters = list(filters or [])

    def _run_data_filters(self, item):
        for danmaku_filter in self._data_filters:
            result = danmaku_filter.filter(item, self)
            if result.filtered:
                return result
        return DanmakuFilterResult()

    def _run_layout_filters(self, item, placement):
        for danmaku_filter in self._layout_filters:
            result = danmaku_filter.filter(item, placement, self)
            if result.filtered:
                return result
        return DanmakuFilterResult()

    def hasActiveDanmaku(self):
        return bool(self._active)

    def activeCount(self):
        """返回当前活跃弹幕数量（用于密度显示）"""
        return len(self._active)

    def metrics(self):
        from app.danmaku.runtime import DanmakuRuntimeMetrics

        return DanmakuRuntimeMetrics(
            active_sprites=len(self._active),
            pending_sprites=self._image_cache.pending_count,
            cache_size=self._image_cache.cache_size,
            cache_hits=self._image_cache.cache_hits,
            cache_misses=self._image_cache.cache_misses,
            cache_dropped=self._image_cache.dropped_requests,
            rendered_events=self._rendered_events,
            filtered_events=self._filtered_events,
            degraded=time.monotonic() < self._degraded_until,
        )

    def _request_update(self):
        if self._update_callback is not None:
            self._update_callback()

    def _update_style(self, *, reset=False, request_update=True, **changes):
        next_style = replace(self._style, **changes)
        if next_style == self._style:
            return
        self._style = next_style
        if reset:
            self.reset()
            return
        if request_update:
            self._request_update()

    @staticmethod
    def _normalize_kind(kind):
        normalized = str(kind or DanmakuRenderer.ROLL_KIND).strip().lower()
        if normalized in {DanmakuRenderer.TOP_KIND, DanmakuRenderer.BOTTOM_KIND, DanmakuRenderer.ROLL_KIND}:
            return normalized
        return DanmakuRenderer.ROLL_KIND

    def setEnabled(self, enabled):
        self._enabled = bool(enabled)
        if not self._enabled:
            self.reset()
        else:
            self._request_update()

    def setFontFamily(self, family):
        family = str(family).strip() or self._style.font_family
        self._update_style(font_family=family, reset=True)

    def setDevicePixelRatio(self, dpr):
        """设置精灵生成的设备像素比；布局尺寸始终使用逻辑像素。"""
        dpr = min(max(float(dpr), 1.0), 4.0)
        if abs(dpr - self._style.device_pixel_ratio) < 0.001:
            return
        self._update_style(device_pixel_ratio=dpr, reset=True)

    def setFontSize(self, size):
        size = max(20, int(size))
        if size == self._style.font_size:
            return
        self._update_style(font_size=size, reset=True, request_update=False)
        self._configure_layouts()

    def setDuration(self, seconds):
        self._roll_duration = max(5.0, min(float(seconds), 20.0))

    def setOpacity(self, value):
        if value > 1.0:
            value = value / 100.0
        value = min(max(float(value), 0.07), 1.0)
        self._update_style(opacity=value)

    def setDisplayArea(self, ratio):
        ratio = min(max(float(ratio), 0.1), 1.0)
        self._update_style(display_ratio=ratio, request_update=False)
        self._configure_layouts()
        self._request_update()

    def setStrokeWidth(self, width):
        width = min(max(float(width), 0.0), 8.0)
        self._update_style(stroke_width=width, reset=True)

    def setShadowEnabled(self, enabled):
        self._update_style(shadow_enabled=bool(enabled), reset=True)

    def setShadowStrength(self, strength):
        strength = max(0, min(int(strength), 100))
        self._update_style(shadow_strength=strength, reset=True)

    def setSpeedFactor(self, factor):
        self._roll_layout.setSpeedFactor(factor)

    def setDenseLevel(self, level):
        level = max(0, min(int(level), 2))
        if self._roll_layout._dense_level == level:
            return
        self._roll_layout.setDenseLevel(level)
        self.reset()

    def setTopEnabled(self, enabled):
        self._top_enabled = bool(enabled)
        if not self._top_enabled:
            self._active = [item for item in self._active if item.kind != self.TOP_KIND]
            self._top_layout.reset()
            self._request_update()

    def setBottomEnabled(self, enabled):
        self._bottom_enabled = bool(enabled)
        if not self._bottom_enabled:
            self._active = [item for item in self._active if item.kind != self.BOTTOM_KIND]
            self._bottom_layout.reset()
            self._request_update()

    def setViewportSize(self, width, height):
        next_width = max(0, int(width))
        next_height = max(0, int(height))
        if next_width == self._viewport_width and next_height == self._viewport_height:
            return
        self._viewport_width = next_width
        self._viewport_height = next_height
        self._configure_layouts()
        self._request_update()

    def _configure_layouts(self):
        self._roll_layout.configure(
            self._viewport_width,
            self._viewport_height,
            font_size=self._style.font_size,
            display_ratio=self._style.display_ratio,
        )
        self._top_layout.configure(
            self._viewport_width,
            self._viewport_height,
            font_size=self._style.font_size,
            display_ratio=1.0,
        )
        self._bottom_layout.configure(
            self._viewport_width,
            self._viewport_height,
            font_size=self._style.font_size,
            display_ratio=1.0,
        )

    def _active_count_by_kind(self, kind):
        return sum(1 for bullet in self._active if bullet.kind == kind)

    def addEvent(self, event):
        if not getattr(event, "is_overlay", False):
            return
        self.addDanmaku(
            event.text,
            color=event.color,
            kind=event.position,
            uname=event.uname,
        )

    def addDanmaku(self, text, color="#FFFFFF", kind="scroll", uname=""):
        if not self._enabled or self._viewport_width <= 0 or self._viewport_height <= 0:
            self._filtered_events += 1
            return

        normalized_kind = self._normalize_kind(kind)
        if normalized_kind == self.TOP_KIND and not self._top_enabled:
            self._filtered_events += 1
            return
        if normalized_kind == self.BOTTOM_KIND and not self._bottom_enabled:
            self._filtered_events += 1
            return
        if (
            normalized_kind in {self.TOP_KIND, self.BOTTOM_KIND}
            and self._active_count_by_kind(normalized_kind) >= self._MAX_FIXED_PER_KIND
        ):
            return

        overlay_text = str(text).strip()
        if len(overlay_text) > 200:
            overlay_text = overlay_text[:197] + "..."
        now = time.monotonic()
        self._admission_counter += 1
        pending_count = int(getattr(self._image_cache, "pending_count", 0))
        max_pending = int(getattr(self._image_cache, "max_pending", 256))
        if pending_count >= max_pending:
            self._degraded_until = max(self._degraded_until, now + 3.0)
            self._filtered_events += 1
            return
        if now < self._degraded_until and len(self._active) >= 24 and self._admission_counter % 2:
            self._filtered_events += 1
            return

        item = DanmakuItemData(
            text=overlay_text,
            color=str(color),
            kind=normalized_kind,
            uname=str(uname),
            created_at=now,
        )
        if self._run_data_filters(item).filtered:
            self._filtered_events += 1
            return

        generation = self._render_generation
        sprite = self._image_cache.get_or_request(
            item.text,
            item.color,
            self._style,
            lambda ready, pending=item, token=generation: self._on_sprite_ready(
                pending,
                ready,
                token,
            ),
        )
        if sprite is not None:
            self._place_item(item, sprite)

    def _on_sprite_ready(self, item, sprite, generation):
        if generation != self._render_generation or not self._enabled:
            return
        self._place_item(replace(item, created_at=time.monotonic()), sprite)

    def _place_item(self, item, sprite):
        normalized_kind = item.kind
        self._purge(item.created_at)
        if normalized_kind == self.ROLL_KIND:
            layout = self._roll_layout
            duration = self._roll_duration
        else:
            if normalized_kind == self.TOP_KIND and not self._top_enabled:
                return
            if normalized_kind == self.BOTTOM_KIND and not self._bottom_enabled:
                return
            if self._active_count_by_kind(normalized_kind) >= self._MAX_FIXED_PER_KIND:
                return
            layout = self._top_layout if normalized_kind == self.TOP_KIND else self._bottom_layout
            duration = self._FIXED_DURATION

        # Each allocator protects its own tracks. Reserve crossed tracks as
        # well, so a fixed caption cannot sit on top of a moving line. These
        # reservations expire naturally with the allocator's normal lifetime.
        for _ in range(min(64, self._viewport_height // max(1, sprite.layout_height) + 1)):
            placement = layout.allocate(item.created_at, sprite.width, sprite.layout_height, duration)
            if placement is None:
                return
            if not any(
                bullet.kind != normalized_kind
                and placement.y < bullet.y + bullet.height + 2
                and placement.y + sprite.layout_height + 2 > bullet.y
                for bullet in self._active
            ):
                break
        else:
            return

        if normalized_kind == self.ROLL_KIND:
            expire_time = item.created_at + float(placement.duration)
            start_x = float(placement.start_x)
            speed = float(placement.speed)
            y = float(placement.y)
        else:
            expire_time = item.created_at + float(placement.duration)
            start_x = float(placement.x)
            speed = 0.0
            y = float(placement.y)

        if self._run_layout_filters(item, placement).filtered:
            self._filtered_events += 1
            return

        self._active.append(
            ActiveDanmaku(
                sprite=sprite,
                kind=normalized_kind,
                y=y,
                width=sprite.width,
                height=sprite.layout_height,
                start_time=item.created_at,
                start_x=start_x,
                speed=speed,
                expire_time=expire_time,
            )
        )
        self._rendered_events += 1
        self._request_update()

    def stop(self):
        self._render_generation += 1
        self._image_cache.cancel_pending()
        self._active.clear()
        self._roll_layout.reset()
        self._top_layout.reset()
        self._bottom_layout.reset()
        self._request_update()

    def reset(self):
        self.stop()

    def _purge(self, now):
        self._roll_layout.release_expired(now)
        self._top_layout.release_expired(now)
        self._bottom_layout.release_expired(now)
        kept = []
        for bullet in self._active:
            if bullet.kind == self.ROLL_KIND:
                if self._x_for(bullet, now) + bullet.width > 0:
                    kept.append(bullet)
            elif now < bullet.expire_time:
                kept.append(bullet)
        self._active = kept

    def _x_for(self, bullet: ActiveDanmaku, now):
        if bullet.kind != self.ROLL_KIND:
            return bullet.start_x
        elapsed = max(0.0, now - bullet.start_time)
        return bullet.start_x - elapsed * bullet.speed

    def paint(self, painter, logical_width, logical_height):
        if not self._enabled:
            return
        self.setViewportSize(logical_width, logical_height)
        if not self._active or self._viewport_width <= 0 or self._viewport_height <= 0:
            return

        now = time.monotonic()
        self._purge(now)
        if not self._active:
            return

        painter.save()
        try:
            painter.setRenderHint(QPainter.SmoothPixmapTransform)
            painter.setCompositionMode(QPainter.CompositionMode_SourceOver)
            painter.setOpacity(self._style.opacity)
            for bullet in self._active:
                sprite = bullet.sprite
                x = self._x_for(bullet, now)
                if x >= logical_width or x + sprite.width <= 0:
                    continue
                if bullet.y >= logical_height or bullet.y + sprite.height <= 0:
                    continue
                painter.drawImage(QRectF(x, bullet.y, sprite.width, sprite.height), sprite.image)
        finally:
            painter.restore()
