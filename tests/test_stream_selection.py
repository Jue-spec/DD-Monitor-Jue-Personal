"""Stream candidate parsing and bounded preference history tests."""

import time

import pytest

from app.media.stream_selection import (
    NoPlayableStream,
    StreamCandidate,
    StreamHistory,
    lower_quality,
    parse_stream_candidates,
)


def _play_info(**codec_overrides):
    codec = {
        "codec_name": "AVC",
        "current_qn": 80,
        "accept_qn": [80, 250, 400],
        "base_url": "/live/test.flv",
        "url_info": [{"host": "https://media.example.com", "extra": "?sign=secret"}],
        **codec_overrides,
    }
    return {"live_status": 1, "playurl_info": {"playurl": {
        "stream": [{"protocol_name": "HTTP-FLV", "format": [{
            "format_name": "FLV", "codec": [codec]
        }]}]
    }}}


def test_parse_preserves_metadata_and_hides_signed_url_in_repr():
    candidate = parse_stream_candidates(_play_info())[0]
    assert candidate.protocol == "http-flv"
    assert candidate.format == "flv"
    assert candidate.codec == "avc"
    assert candidate.quality == 80
    assert candidate.accepted_qualities == (400, 250, 80)
    assert "sign=secret" not in repr(candidate)


def test_audio_only_uses_codec_base_url_and_supports_audio_list():
    info = _play_info(audio_codecs={"codec_name": "AAC"}, base_url="/audio.m4s")
    result = parse_stream_candidates(info, audio_only=True)
    assert any(c.audio_only and c.audio_codec == "aac" and c.url.endswith("?sign=secret") for c in result)
    assert all("audio_codecs" not in c.url for c in result)


def test_malformed_empty_and_drm_candidates_are_rejected():
    bad = _play_info(base_url="/x")
    bad["playurl_info"]["playurl"]["stream"][0]["format"][0]["codec"][0]["drm"] = True
    with pytest.raises(NoPlayableStream):
        parse_stream_candidates(bad)
    bad = _play_info()
    bad["playurl_info"]["playurl"]["stream"][0]["format"][0]["codec"][0]["url_info"] = [{"host": "", "extra": ""}]
    with pytest.raises(NoPlayableStream):
        parse_stream_candidates(bad)


def test_history_preference_health_and_failure_scope():
    good = StreamCandidate("https://a.example/1", "http", "flv", "avc", 250)
    alternate = StreamCandidate("https://b.example/2", "http", "flv", "avc", 250)
    other_codec = StreamCandidate("https://a.example/3", "http", "flv", "hevc", 250)
    history = StreamHistory()
    history.prefer(good)
    history.mark_good(good)
    assert history.rank([alternate, good], 250)[0] == good
    history.mark_failed(good, "network")
    assert history.rank([good, alternate], 250)[0] == alternate
    history.mark_failed(other_codec, "media")
    ranked = history.rank([good, other_codec, alternate], 250)
    # media 故障只降低同一 codec/封装键；不会把同主机的其他 codec 再降一次。
    assert ranked.index(good) < ranked.index(other_codec)
    history.clear()
    assert history.rank([good, alternate], 250)[0] == good


def test_history_unknown_failure_is_url_scoped_and_bounded(monkeypatch):
    history = StreamHistory()
    candidates = [StreamCandidate(f"https://h{i}.example/x", "http", "flv", "avc", 80) for i in range(40)]
    for candidate in candidates:
        history.mark_failed(candidate, "authorization")
    assert len(history.failed_urls) == history.MAX_FAILURES
    assert not history.failed_hosts
    history.failed_urls[candidates[-1].url] = time.monotonic() - 1
    assert history.rank([candidates[-1]], 80) == [candidates[-1]]


def test_rank_respects_quality_preference_and_server_accept_list():
    low = StreamCandidate("https://a.example/low", "http", "flv", "avc", 80, (80, 250))
    high = StreamCandidate("https://b.example/high", "http", "flv", "avc", 400, (80, 250, 400))
    assert StreamHistory().rank([high, low], 250)[0] == low
    assert lower_quality(400, (80, 250, 400)) == 250
    assert lower_quality(80, (80, 250)) == 80
