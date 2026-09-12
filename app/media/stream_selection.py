"""Typed live streams and per-room selection history, independent of Qt/mpv."""

from dataclasses import dataclass, field
import time
from urllib.parse import urlsplit


def is_valid_stream_url(url) -> bool:
    if not isinstance(url, str) or not url.strip() or any(c.isspace() for c in url.strip()):
        return False
    try:
        parsed = urlsplit(url.strip())
        return parsed.scheme in ("http", "https") and bool(parsed.hostname) and parsed.port != 0
    except ValueError:
        return False


def _objects(value):
    return [item for item in value if isinstance(item, dict)] if isinstance(value, list) else []


def _quality(value):
    try:
        return int(value) if not isinstance(value, bool) and int(value) > 0 else None
    except (TypeError, ValueError, OverflowError):
        return None


def _name(value):
    return value.lower() if isinstance(value, str) else ""


class RoomUnavailable(RuntimeError):
    """The API explicitly reports that the room is not live."""


class NoPlayableStream(RuntimeError):
    """The response contains no usable HTTP media address."""


@dataclass(frozen=True)
class StreamCandidate:
    # Signed media addresses must never leak through object repr/logging.
    url: str = field(repr=False)
    protocol: str = ""
    format: str = ""
    codec: str = ""
    quality: int | None = None
    accepted_qualities: tuple[int, ...] = ()
    audio_only: bool = False
    audio_codec: str = ""

    @property
    def host(self):
        return urlsplit(self.url).hostname or ""

    @property
    def stream_key(self):
        return self.protocol, self.format, self.codec, self.audio_only


@dataclass(frozen=True)
class StreamResult:
    request_id: int
    room_id: str
    requested_quality: int
    candidates: tuple[StreamCandidate, ...]


def parse_stream_candidates(play_info, *, audio_only=False):
    """Keep protocol/format/codec/quality data alongside each upstream address.

    In current getRoomPlayInfo responses, audio_codecs can be metadata rather
    than an address list. An explicit only_audio request instead returns its
    audio-only address in the ordinary codec.base_url/url_info fields.
    """
    if not isinstance(play_info, dict):
        raise NoPlayableStream("直播地址响应格式不正确")
    if play_info.get("live_status") in (0, 2):
        raise RoomUnavailable("直播尚未开始")
    playurl_info = play_info.get("playurl_info")
    playurl = playurl_info.get("playurl") if isinstance(playurl_info, dict) else None
    if not isinstance(playurl, dict):
        raise NoPlayableStream("接口没有返回直播地址")
    result = []
    seen = set()
    for stream in _objects(playurl.get("stream")):
        for format_info in _objects(stream.get("format")):
            for codec in _objects(format_info.get("codec")):
                # DRM streams are not a fallback for this player.
                if codec.get("drm") not in (None, False, 0, "0", ""):
                    continue
                audio = codec.get("audio_codecs")
                audio_entries = ([audio] if isinstance(audio, dict) else _objects(audio))
                media_entries = [(codec, audio_only)]
                if audio_only:
                    media_entries = [(item, True) for item in audio_entries] + media_entries
                accepted = codec.get("accept_qn")
                qualities = tuple(sorted({_quality(qn) for qn in accepted
                                          if _quality(qn) is not None}, reverse=True)) if isinstance(accepted, list) else ()
                for media, is_audio in media_entries:
                    base_url = media.get("base_url")
                    if not isinstance(base_url, str) or not base_url:
                        continue
                    for info in _objects(media.get("url_info")):
                        host, extra = info.get("host"), info.get("extra", "")
                        if not isinstance(host, str) or not isinstance(extra, str):
                            continue
                        url = f"{host}{base_url}{extra}".strip()
                        if not is_valid_stream_url(url) or url in seen:
                            continue
                        seen.add(url)
                        result.append(StreamCandidate(
                            url=url,
                            protocol=_name(stream.get("protocol_name")),
                            format=_name(format_info.get("format_name")),
                            codec=_name(codec.get("codec_name")),
                            quality=_quality(codec.get("current_qn")),
                            accepted_qualities=qualities,
                            audio_only=is_audio,
                            audio_codec=_name(audio.get("codec_name") or audio.get("base")) if isinstance(audio, dict) else "",
                        ))
    if not result:
        raise NoPlayableStream("接口没有返回可播放的直播地址")
    return tuple(result)


def _quality_rank(actual, requested):
    if requested < 0 or actual == requested:
        return 0, 0
    if actual is None:
        return 3, 0
    # Prefer the closest available lower quality before a more costly one.
    return (1, -actual) if actual < requested else (2, actual)


class StreamHistory:
    """Bounded observations and user stream preference for one room session."""

    COOLDOWN = 120.0
    MAX_FAILURES = 32

    def __init__(self):
        self.preferred_host = ""
        self.preferred_stream = None
        self.failed_hosts = {}
        self.failed_streams = {}
        self.failed_urls = {}

    def clear(self):
        self.preferred_host = ""
        self.preferred_stream = None
        self.failed_hosts.clear()
        self.failed_streams.clear()
        self.failed_urls.clear()

    def prefer(self, candidate):
        self.preferred_stream = candidate.stream_key

    def mark_good(self, candidate):
        self.preferred_host = candidate.host
        self.failed_hosts.pop(candidate.host, None)
        self.failed_streams.pop(candidate.stream_key, None)
        self.failed_urls.pop(candidate.url, None)

    def mark_failed(self, candidate, kind="network"):
        if kind == "media":
            failures, key = self.failed_streams, candidate.stream_key
        elif kind == "network":
            failures, key = self.failed_hosts, candidate.host
            if key == self.preferred_host:
                self.preferred_host = ""
        else:
            # Authorization and unknown stalls describe this signed address,
            # not proof that every format on the host is unhealthy.
            failures, key = self.failed_urls, candidate.url
        failures[key] = time.monotonic() + self.COOLDOWN
        while len(failures) > self.MAX_FAILURES:
            failures.pop(next(iter(failures)))

    def rank(self, candidates, requested_quality, *, exclude_urls=()):
        now = time.monotonic()
        for failures in (self.failed_hosts, self.failed_streams, self.failed_urls):
            for key in [key for key, deadline in failures.items() if deadline <= now]:
                del failures[key]
        excluded = set(exclude_urls)
        unique = {}
        for candidate in candidates:
            if isinstance(candidate, StreamCandidate) and is_valid_stream_url(candidate.url) and candidate.url not in excluded:
                unique.setdefault(candidate.url, candidate)
        return sorted(unique.values(), key=lambda item: (
            item.stream_key in self.failed_streams,
            item.host in self.failed_hosts,
            item.url in self.failed_urls,
            0 if requested_quality < 0 and item.audio_only else 1,
            item.stream_key != self.preferred_stream,
            _quality_rank(item.quality, requested_quality),
            item.host != self.preferred_host,
            {"avc": 0, "hevc": 1, "av1": 2}.get(item.codec, 3),
            {"flv": 0, "fmp4": 1, "ts": 2}.get(item.format, 3),
        ))[:32]


def lower_quality(current, accepted_qualities):
    """Choose only a server-advertised lower quality when that list is known."""
    choices = accepted_qualities or (10000, 400, 250, 150, 80)
    lower = [quality for quality in choices if 0 < quality < current]
    return max(lower) if lower else current
