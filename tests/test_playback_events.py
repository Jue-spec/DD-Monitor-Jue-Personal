from types import SimpleNamespace

import pytest

from app.media.playback_events import MpvEventTracker, PlaybackEnd


def ev(number, **data):
    return SimpleNamespace(event_id=SimpleNamespace(value=number), data=SimpleNamespace(**data))


def sequence(message, error, entry=6, reason=4):
    tracker = MpvEventTracker()
    assert tracker.feed(ev(6, playlist_entry_id=entry)) is None
    assert tracker.feed(ev(2, level="error", text=message)) is None
    return tracker.feed(ev(7, playlist_entry_id=entry, reason=reason, error=error))


@pytest.mark.parametrize(
    ("message", "error", "kind"),
    [("HTTP 403 from server", -13, "access"),
     ("connection reset by peer", -13, "network"),
     ("Error splitting the input into NAL units", -17, "media"),
     ("audio output failed", -14, "output"),
     ("video output failed", -15, "output"),],
)
def test_live_end_classification(message, error, kind):
    result = sequence(message, error)
    assert isinstance(result, PlaybackEnd)
    assert result.kind == kind


def test_normal_eof_and_non_end_reasons_are_distinct():
    assert sequence("", 0, reason=0).kind == "eof"
    for reason in (2, 3, 5):
        assert sequence("", -13, reason=reason) is None


def test_old_entry_log_does_not_contaminate_new_entry():
    tracker = MpvEventTracker()
    tracker.feed(ev(6, playlist_entry_id=1))
    tracker.feed(ev(2, level="error", text="HTTP 403 from server"))
    tracker.feed(ev(6, playlist_entry_id=2))
    result = tracker.feed(ev(7, playlist_entry_id=2, reason=4, error=-13))
    assert result.kind == "network"


def test_nal_log_alone_does_not_emit_end_and_url_is_not_repr():
    tracker = MpvEventTracker()
    tracker.feed(ev(6, playlist_entry_id=1))
    assert tracker.feed(ev(2, level="error", text="https://secret.example/x Invalid NAL unit size")) is None
    result = tracker.feed(ev(7, playlist_entry_id=1, reason=4, error=-17))
    assert result.kind == "media"
    assert "secret.example" not in repr(result)
