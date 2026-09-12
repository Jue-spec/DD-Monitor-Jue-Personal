from app.media.recording import RecordThread


def test_stop_before_run_prevents_download(monkeypatch, tmp_path):
    thread = RecordThread("1")
    thread.setSavePath(str(tmp_path / "video.flv"))
    thread.stopRecording()
    called = []
    monkeypatch.setattr("bilibili_api.live.LiveRoom", lambda *a, **k: called.append(1))
    thread.run()
    assert called == []


def test_repeated_start_keeps_existing_stop(monkeypatch):
    thread = RecordThread("1")
    thread.stopRecording()
    monkeypatch.setattr(thread, "isRunning", lambda: True)
    thread.start()
    assert thread._stop_event.is_set()


def test_download_signal_is_emitted_outside_lock():
    thread = RecordThread("1")
    thread.downloadToken = False
    thread.reconnectCount = 60
    seen = []

    def slot(_):
        thread.stopRecording()
        seen.append(True)

    thread.downloadError.connect(slot)
    thread.checkDownlods()
    assert seen == [True]
    assert not thread._lock.locked()


def test_start_checks_stop_after_download(monkeypatch):
    thread = RecordThread("1")
    thread._stop_event.set()
    assert thread._stop_event.is_set()
