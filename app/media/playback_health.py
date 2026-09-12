"""Progress-based liveness checks independent of Qt and mpv native handles."""

import math
from dataclasses import dataclass


@dataclass
class PlaybackHealth:
    startup_timeout: float = 18.0
    stall_timeout: float = 12.0
    stable_seconds: float = 10.0
    loaded_at: float = 0.0
    progress_at: float = 0.0
    stable_since: float | None = None
    position: float | None = None
    marked_good: bool = False
    video_frame: int | None = None
    video_progress_at: float = 0.0
    video_started: bool = False
    video_tracking: bool = False

    def reset(self, now, video_frame=None):
        self.loaded_at = self.progress_at = now
        self.stable_since = None
        self.position = None
        self.marked_good = False
        self.video_frame = video_frame
        self.video_progress_at = now
        self.video_started = self.video_tracking = False

    def observe(self, now, position, *, paused=False, eof=False, idle=False,
                video_frame=None, expect_video=False):
        """Return healthy once, stalled after a grace period, or no action.

        core-idle is also true while paused/buffering, so it cannot prove failure.
        time-pos can continue with audio while video is frozen. The optional
        frame serial counts presented video frames, excluding redraws/repeats.
        """
        if paused:
            self.reset(now, video_frame)
            return ""
        if expect_video and video_frame is not None:
            if not self.video_tracking:
                self.video_tracking = True
                self.video_progress_at = now
            if self.video_frame is not None and video_frame != self.video_frame:
                self.video_progress_at = now
                self.video_started = True
            self.video_frame = video_frame
            deadline = self.stall_timeout if self.video_started else self.startup_timeout
            if now - self.video_progress_at >= deadline:
                self.marked_good = False
                self.stable_since = None
                return "video_stalled"
        else:
            self.video_frame = video_frame
            self.video_progress_at = now
            self.video_started = self.video_tracking = False
        valid = isinstance(position, (int, float)) and math.isfinite(position)
        changed = valid and (self.position is None or abs(position - self.position) > 0.01)
        if changed:
            self.position = float(position)
            self.progress_at = now
            if self.stable_since is None:
                self.stable_since = now
            video_fresh = not self.video_tracking or (
                self.video_started and now - self.video_progress_at <= 2.5)
            if not video_fresh:
                self.stable_since = None
            if (video_fresh and not self.marked_good and self.stable_since is not None
                    and now - self.stable_since >= self.stable_seconds):
                self.marked_good = True
                return "healthy"
        elif now - self.progress_at > 2.5:
            self.stable_since = None
        if eof and now - self.loaded_at >= 2:
            self.marked_good = False
            return "stalled"
        if idle and now - self.loaded_at >= 3:
            self.marked_good = False
            return "stalled"
        deadline = self.stall_timeout if self.position is not None else self.startup_timeout
        if now - self.progress_at >= deadline:
            self.marked_good = False
            return "stalled"
        return ""


def retry_delay_ms(failures, window_id=0):
    """Bound retries and stagger tiles; repeated failures never become a hot loop."""
    return min(30_000, 2000 * 2 ** min(max(int(failures) - 1, 0), 4)) + (window_id % 16) * 73
