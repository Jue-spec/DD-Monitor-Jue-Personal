"""Live continuity across CDN errors, stalled playback, pause and room changes."""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from PySide6.QtWidgets import QGridLayout, QWidget

from app.media.playback_health import PlaybackHealth, retry_delay_ms
from app.media.stream import FetchRoomInfo, GetStreamURL, StreamFailure, StreamResult
from app.media.stream_selection import StreamCandidate
from app.media.playback_events import PlaybackEnd
from app.ui.main_window import MainWindow
from app.ui.video_widget import VideoWidget


@pytest.fixture
def player(qapp, monkeypatch, tmp_path):
    clock = [100.0]
    monkeypatch.setattr("app.ui.video_widget.time.monotonic", lambda: clock[0])
    monkeypatch.setattr(FetchRoomInfo, "start", lambda self: None)
    monkeypatch.setattr(GetStreamURL, "start", lambda self: None)
    widget = VideoWidget(0, 0, str(tmp_path), startWithDanmu=False)
    core = SimpleNamespace(play=Mock(), stop=Mock(), terminate=Mock(), pause=False,
                           time_pos=None, eof_reached=False, idle_active=False,
                           volume=0, mute=False, track_list=[])
    def command(name, url, mode):
        assert name == "loadfile" and mode == "replace"
        core.play(url)
        return {"playlist_entry_id": core.play.call_count}
    core.command = command
    widget._mpv = core
    widget.roomID = "100"
    widget.liveStatus = 1
    widget._danmakuHistoryRoomId = "100"
    widget.getMediaURL.setConfig("100", 250, "")
    yield widget, core, clock
    widget.shutdown()
    widget.deleteLater()


def load(widget, *urls):
    urls = urls or ("https://a.example/live.flv", "https://b.example/live.flv")
    worker = widget.getMediaURL
    candidates = tuple(StreamCandidate(url, "http_stream", "flv", "avc", 250) for url in urls)
    widget.setMedia(StreamResult(worker._request_id, str(widget.roomID), widget._streamQuality, candidates))


def fire_retry(widget):
    assert widget._recoveryTimer.isActive()
    widget._recoveryTimer.stop()
    widget._retryPlayback()


def test_paused_tile_restores_layout_and_can_be_globally_resumed(player):
    widget, core, _ = player
    load(widget)
    host = QWidget()
    layout = QGridLayout(host)
    spare = QWidget()
    layout.addWidget(spare, 0, 0)
    layout.addWidget(widget, 0, 1)
    widget.textSetting[0] = False
    widget.mediaPlay(1, setUserPause=True)
    controller = MainWindow.__new__(MainWindow)
    controller.mainLayout = layout
    controller.videoWidgetList = [spare, widget]
    controller.config = {"layout": [(0, 0, 1, 1), (0, 1, 1, 1)]}
    controller.configManager = SimpleNamespace(save=Mock())
    controller._applyDanmakuBaseViewport = Mock()
    controller.globalPlayToken = False
    controller.play = SimpleNamespace(setIcon=Mock())
    spare.mediaPlay = Mock()
    spare.roomID = "0"
    spare.show()
    widget.show()
    controller.changeLayout([(0, 0, 1, 1)])
    assert widget._playbackSuspended and widget.userPause and core.pause
    controller.changeLayout([(0, 0, 1, 1), (0, 1, 1, 1)])
    assert not widget._playbackSuspended
    assert widget.userPause and core.pause
    controller.globalMediaPlay()
    assert not widget.userPause and not core.pause
    widget.setParent(None)
    host.close()


def test_success_requires_sustained_progress_not_loadfile_acceptance(player):
    widget, core, clock = player
    load(widget)
    assert widget._streamHistory.preferred_host == ""
    widget.retryTimes = 3
    for second in range(12):
        clock[0] = 100 + second
        core.time_pos = second
        widget.checkPlayStatus()
    assert widget._streamHistory.preferred_host == "a.example"
    assert widget.retryTimes == 0
    assert core.play.call_count == 1


def test_frozen_time_position_rotates_cdn_even_when_core_not_idle(player):
    widget, core, clock = player
    load(widget)
    core.time_pos = 1
    widget.checkPlayStatus()
    clock[0] += 12
    widget.checkPlayStatus()
    assert core.play.call_count == 1
    fire_retry(widget)
    assert core.play.call_args.args == ("https://b.example/live.flv",)
    assert "https://a.example/live.flv" in widget._streamHistory.failed_urls
    assert widget._streamHistory.preferred_host == ""


def test_rejected_http_stream_uses_next_candidate_after_idle_grace(player):
    widget, core, clock = player
    load(widget)
    core.idle_active = True
    clock[0] += 2
    widget.checkPlayStatus()
    assert core.play.call_count == 1
    clock[0] += 1
    widget.checkPlayStatus()
    fire_retry(widget)
    assert core.play.call_count == 2


def test_progress_recovery_cancels_scheduled_reload(player):
    widget, core, clock = player
    load(widget, "https://a.example/live.flv")
    core.time_pos = 1
    widget.checkPlayStatus()
    clock[0] += 12
    widget.checkPlayStatus()
    assert widget._recoveryTimer.isActive()
    clock[0] += 1
    core.time_pos = 2
    widget.checkPlayStatus()
    assert not widget._recoveryTimer.isActive()
    assert not widget._needsStream
    assert core.play.call_count == 1


def test_watchdog_does_not_schedule_parallel_recovery_while_fetching(player, monkeypatch):
    widget, core, clock = player
    load(widget, "https://a.example/live.flv")
    clock[0] += 20
    monkeypatch.setattr(widget.getMediaURL, "isRunning", lambda: True)
    widget.checkPlayStatus()
    assert not widget._recoveryTimer.isActive()
    assert core.play.call_count == 1


def test_eof_reconnects_and_old_candidates_are_refetched(player):
    widget, core, clock = player
    load(widget)
    clock[0] += 100
    core.eof_reached = True
    widget.checkPlayStatus()
    assert core.play.call_count == 1
    assert widget._recoveryTimer.isActive()
    assert widget._needsStream


def test_native_keep_open_pause_is_not_treated_as_user_pause(player):
    widget, core, clock = player
    load(widget)
    clock[0] += 3
    core.pause = core.eof_reached = True
    widget.checkPlayStatus()
    fire_retry(widget)
    assert core.play.call_count == 2
    assert not core.pause


def test_transient_metadata_error_preserves_video_audio_and_title(player):
    widget, core, _ = player
    load(widget)
    widget.title = "live title"
    widget._onRoomInfo({"roomID": "100", "error": "network"})
    assert widget.liveStatus == 1
    assert widget.videoFrame._playback_active
    assert widget.title == "live title"
    assert core.stop.call_count == 0
    assert core.play.call_count == 1


def test_live_metadata_poll_does_not_reload_a_working_stream(player):
    widget, core, _ = player
    load(widget)
    before = widget.getMediaURL._request_id
    widget._onRoomInfo({"roomID": "100", "live_status": 1, "title": "new title"})
    assert widget.title == "new title"
    assert widget.getMediaURL._request_id == before
    assert core.play.call_count == 1


def test_offline_stops_audio_and_polling_reconnects_when_live(player):
    widget, core, _ = player
    load(widget)
    widget._onRoomInfo({"roomID": "100", "live_status": 0})
    assert core.stop.call_count == 1
    assert not widget.videoFrame._playback_active
    assert widget._roomPollTimer.isActive()
    assert not widget.checkPlaying.isActive()
    assert not widget._recoveryTimer.isActive()
    widget._onRoomInfo({"roomID": "100", "live_status": 1})
    assert widget.getMediaURL.recordToken
    assert not widget._needsStream


def test_failures_back_off_and_duplicate_signals_do_not_create_a_hot_loop(player):
    widget, _, _ = player
    worker = widget.getMediaURL
    for _ in range(30):
        widget._onStreamFailure(StreamFailure(worker._request_id, "100", 250))
    assert widget.retryTimes == 1
    assert widget._recoveryTimer.interval() == 2000
    widget._recoveryTimer.stop()
    widget._onStreamFailure(StreamFailure(worker._request_id, "100", 250))
    assert widget.retryTimes == 2
    assert widget._recoveryTimer.interval() == 4000
    assert retry_delay_ms(100) == 30000


def test_user_pause_survives_late_fetch_manual_cdn_switch_and_layout_resume(player):
    widget, core, clock = player
    load(widget)
    widget.mediaPlay()
    assert widget.userPause and core.pause
    load(widget)
    assert core.pause
    clock[0] += 100
    core.idle_active = True
    widget.checkPlayStatus()
    assert not widget._recoveryTimer.isActive()
    widget._menuSelectCdn(1)
    assert core.pause
    widget.mediaPlay(1)
    widget.mediaPlay(2)
    assert core.pause and widget.userPause
    widget.mediaPlay()
    assert not core.pause and not widget.userPause


def test_pausing_during_retry_cancels_timer_until_user_resumes(player):
    widget, _, _ = player
    widget._scheduleRecovery()
    widget.mediaPlay()
    assert not widget._recoveryTimer.isActive()
    assert widget._needsStream
    widget._retryPlayback()
    assert widget.fetchRoomInfo._request_id == 0
    widget.mediaPlay()
    fire_retry(widget)
    assert widget.fetchRoomInfo._request_id == 1


def test_stop_invalidates_late_success_failure_and_room_info(player):
    widget, core, _ = player
    worker = widget.getMediaURL
    request_id = worker._request_id
    room_request = widget.fetchRoomInfo._request_id
    widget.mediaStop(deleteMedia=False)
    widget.setMedia(StreamResult(request_id, "100", 250, ("https://old.example/live.flv",)))
    widget._onStreamFailure(StreamFailure(request_id, "100", 250))
    widget._onRoomInfo({"roomID": "100", "request_id": room_request, "live_status": 1})
    assert core.play.call_count == 0
    assert not widget._recoveryTimer.isActive()
    assert not widget._roomPollTimer.isActive()


def test_same_room_aba_rejects_metadata_and_stream_from_previous_visit(player):
    widget, core, _ = player
    request_id = widget.getMediaURL._request_id
    room_request = widget.fetchRoomInfo._request_id
    widget.roomID = "200"
    widget.mediaReload()
    widget.roomID = "100"
    widget.mediaReload()
    widget.setMedia(StreamResult(request_id, "100", 250, ("https://old.example/live.flv",)))
    widget._onRoomInfo({"roomID": "100", "request_id": room_request, "live_status": 0})
    assert core.play.call_count == 0
    assert "还未开播" not in widget._connectionMessage


def test_manual_next_cdn_wraps_and_does_not_claim_stability(player):
    widget, core, _ = player
    load(widget)
    widget._menuSwitchCdn()
    assert widget._stream_candidate_index == 1
    widget._menuSwitchCdn()
    assert widget._stream_candidate_index == 0
    assert core.play.call_count == 3
    assert widget._streamHistory.preferred_host == ""


def test_cdn_menu_actions_select_their_own_candidate_and_hide_signed_queries(player, monkeypatch):
    from PySide6.QtCore import QPoint
    from qfluentwidgets_pro import RoundMenu

    widget, core, _ = player
    load(widget, "https://a.example/live.flv?sign=private", "https://b.example/live.m3u8?sign=private")
    captured = []
    monkeypatch.setattr(RoundMenu, "exec", lambda menu, *args: captured.append(menu))
    widget.rightMouseClicked(SimpleNamespace(pos=lambda: QPoint()))
    cdn = next(menu for menu in captured[0]._subMenus if menu.title() == "播放线路 / CDN")
    actions = cdn.menuActions()
    assert all("sign=" not in action.text() for action in actions)
    next(action for action in actions if "b.example" in action.text()).trigger()
    assert core.play.call_args.args == ("https://b.example/live.m3u8?sign=private",)
    assert widget._stream_candidate_index == 1
    captured[0].close()
    captured[0].deleteLater()


def test_audio_only_request_disables_video_when_api_has_only_muxed_streams(player):
    widget, core, _ = player
    widget.quality = widget._streamQuality = -1
    load(widget)
    assert core.vid == "no"
    widget.quality = widget._streamQuality = 250
    load(widget)
    assert core.vid == "auto"


def test_quality_fallback_preserves_user_preference_and_never_becomes_audio_only(player):
    widget, _, _ = player
    widget.retryTimes = 4
    for _ in range(8):
        widget._retryPlayback()
    assert widget._streamQuality == 80
    assert widget.quality == 250
    widget.mediaReload()
    assert widget._streamQuality == 250


def test_layout_resume_applies_a_quality_preference_changed_while_hidden(player):
    widget, core, _ = player
    load(widget)
    widget.mediaPlay(1)
    widget.quality = 400
    widget.mediaPlay(2)
    assert widget._needsStream
    widget._onRoomInfo({"roomID": "100", "live_status": 1})
    assert widget.getMediaURL.quality == 400
    assert core.play.call_count == 1  # Keep the old frame until fresh URLs arrive.


def test_watchdog_ignores_pause_and_requires_startup_grace():
    health = PlaybackHealth()
    health.reset(10)
    assert health.observe(27, None) == ""
    assert health.observe(28, None) == "stalled"
    assert health.observe(100, None, paused=True, eof=True, idle=True) == ""
    assert health.observe(101, None) == ""


def test_buffer_gaps_do_not_mark_an_unstable_cdn_good():
    health = PlaybackHealth()
    health.reset(0)
    assert health.observe(1, 1) == ""
    assert health.observe(6, 1) == ""
    assert health.observe(11, 2) == ""
    assert not health.marked_good


def test_native_end_is_deduplicated_delayed_and_bound_to_the_loaded_entry(player):
    widget, core, _ = player
    load(widget)
    old_entry = widget._currentEntryId
    failure = PlaybackEnd(old_entry, 4, -13, "network")
    widget._onPlaybackEnded(failure)
    widget._onPlaybackEnded(failure)
    assert widget.retryTimes == 1 and core.play.call_count == 1
    assert "a.example" in widget._streamHistory.failed_hosts
    # A metadata response already in flight must not bypass the pending delay.
    before = widget.getMediaURL._request_id
    widget._onRoomInfo({"roomID": "100", "live_status": 1})
    assert widget.getMediaURL._request_id == before
    fire_retry(widget)
    assert core.play.call_args.args == ("https://b.example/live.flv",)
    widget._onPlaybackEnded(failure)
    assert not widget._recoveryTimer.isActive() and not widget._ended


def test_media_failure_changes_codec_without_penalizing_the_host(player):
    widget, core, _ = player
    candidates = tuple(StreamCandidate(f"https://a.example/{codec}.flv", "http_stream", "flv", codec, 250)
                       for codec in ("avc", "hevc"))
    worker = widget.getMediaURL
    widget.setMedia(StreamResult(worker._request_id, "100", 250, candidates))
    widget._onPlaybackEnded(PlaybackEnd(widget._currentEntryId, 4, -17, "media"))
    fire_retry(widget)
    assert core.play.call_args.args == ("https://a.example/hevc.flv",)
    assert not widget._streamHistory.failed_hosts


def test_access_failure_renews_addresses_and_output_failure_stops_retries(player):
    widget, core, _ = player
    load(widget)
    widget._onPlaybackEnded(PlaybackEnd(widget._currentEntryId, 4, -13, "access"))
    fire_retry(widget)
    assert core.play.call_count == 1 and widget.fetchRoomInfo._request_id == 1
    assert not widget._streamHistory.failed_hosts
    load(widget)
    widget._onPlaybackEnded(PlaybackEnd(widget._currentEntryId, 4, -15, "output"))
    assert not widget.checkPlaying.isActive() and not widget._recoveryTimer.isActive()


def test_native_failure_during_pause_recovers_only_after_resume(player):
    widget, core, _ = player
    load(widget)
    widget.mediaPlay()
    widget._onPlaybackEnded(PlaybackEnd(widget._currentEntryId, 0, 0, "eof"))
    assert core.pause and widget._needsStream and not widget._recoveryTimer.isActive()
    widget.mediaPlay()
    assert widget.fetchRoomInfo._request_id == 1 and not core.pause


def test_video_freeze_is_detected_while_audio_time_advances_and_audio_only_is_exempt():
    health = PlaybackHealth()
    health.reset(0, 10)
    for second in range(1, 14):
        state = health.observe(second, second, video_frame=11, expect_video=True)
    assert state == "video_stalled"
    assert not health.marked_good
    health.reset(0, 10)
    for second in range(1, 31):
        assert health.observe(second, second, video_frame=10, expect_video=False) != "video_stalled"
    assert health.marked_good
    # Hidden/resumed video starts with a fresh observation window.
    assert health.observe(31, 31, video_frame=10, expect_video=True) == ""


def test_video_stall_queues_codec_recovery_and_audio_progress_cannot_cancel_it(player, monkeypatch):
    widget, core, clock = player
    load(widget)
    monkeypatch.setattr(widget.videoFrame, "isVisible", lambda: True)
    widget.videoFrame._render_suspended = False
    widget.videoFrame._frame_progress_available = True
    core.track_list = [{"type": "video", "selected": True}]
    for second in range(1, 15):
        clock[0] = 100 + second
        core.time_pos = second
        widget.videoFrame._video_frame_serial = 1
        widget.checkPlayStatus()
    assert widget._recoveryTimer.isActive()
    assert widget._recoveryKind == "media" and widget.retryTimes == 1
    assert not widget._streamHistory.failed_hosts
    assert core.play.call_count == 1
    widget.mediaPlay()
    widget.mediaPlay()
    clock[0] += 1
    core.time_pos += 1
    widget.checkPlayStatus()
    assert widget._recoveryTimer.isActive()  # Audio-only progress after resume cannot cancel a video fault.


def test_quality_fallback_uses_advertised_actual_qualities(player):
    widget, _, _ = player
    candidate = StreamCandidate("https://a.example/live.flv", "http_hls", "fmp4", "hevc", 250, (10000, 400, 250))
    widget.quality = widget._streamQuality = 10000
    widget.setMedia(StreamResult(widget.getMediaURL._request_id, "100", 10000, (candidate,)))
    assert widget._currentCandidate.quality == 250
    assert widget._acceptedQualities == (10000, 400, 250)
    assert widget._nextLowerQuality(250) == 250
    widget.retryTimes = 4
    widget._retryPlayback()
    assert widget._streamQuality == 10000  # Server already delivered its lowest offered quality.
    widget._streamHistory.prefer(candidate)
    widget._refreshStreamAddresses()
    assert widget._streamHistory.preferred_stream == candidate.stream_key
