"""Copy and classify mpv events without retaining native pointers or log text."""

from dataclasses import dataclass
import re


@dataclass(frozen=True)
class PlaybackEnd:
    entry_id: int
    reason: int
    error_code: int
    kind: str


def classify_log_error(text):
    message = str(text)[:4096].lower()
    if re.search(r"\b(?:http(?: error)?|server returned)\s+(?:401|403|404|410)\b", message):
        return "access"
    if any(fragment in message for fragment in (
        "invalid nal unit", "error splitting", "error while decoding",
        "could not open codec", "unrecognized file format", "decoder initialization failed",
    )):
        return "media"
    if any(fragment in message for fragment in (
        "connection reset", "connection refused", "connection timed out",
        "network is unreachable", "ffurl_read returned", "failed to open https://",
    )):
        return "network"
    return ""


def classify_end_error(error_code, hint=""):
    if error_code in (-14, -15):  # MPV_ERROR_AO_INIT_FAILED / VO_INIT_FAILED
        return "output"
    if hint == "access":
        return hint
    if error_code in (-17, -18):  # MPV_ERROR_UNKNOWN_FORMAT / UNSUPPORTED
        return "media"
    if error_code == -13:  # MPV_ERROR_LOADING_FAILED (includes HTTP/network errors)
        return "network"
    return hint or "unknown"


class MpvEventTracker:
    """Called by the mpv event thread; observations are bound to playlist IDs."""

    def __init__(self):
        self.entry_id = None
        self.error_hint = ""

    def feed(self, event):
        event_id = event.event_id.value
        if event_id == 6:  # MPV_EVENT_START_FILE
            self.entry_id = int(event.data.playlist_entry_id)
            self.error_hint = ""
        elif event_id == 2 and self.entry_id is not None:  # MPV_EVENT_LOG_MESSAGE
            if event.data.level in ("warn", "error", "fatal"):
                kind = classify_log_error(event.data.text)
                # A later generic loading error must not erase an HTTP status.
                if kind and self.error_hint != "access":
                    self.error_hint = kind
        elif event_id == 7:  # MPV_EVENT_END_FILE
            data = event.data
            entry_id, reason, error = int(data.playlist_entry_id), int(data.reason), int(data.error)
            hint = self.error_hint if entry_id == self.entry_id else ""
            if reason in (0, 4):
                return PlaybackEnd(entry_id, reason, error,
                                   "eof" if reason == 0 else classify_end_error(error, hint))
        return None
