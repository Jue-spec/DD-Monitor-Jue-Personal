"""Native proof of audio-alive video-freeze recovery and true audio-only playback."""

import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import time


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    os.environ["QT_OPENGL"] = "desktop"
    args.output.mkdir(parents=True, exist_ok=True)
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        parser.error("ffmpeg is required")

    from PySide6.QtCore import QCoreApplication, QEvent, QTimer
    from PySide6.QtWidgets import QApplication, QVBoxLayout, QWidget
    from app.media.stream import GetStreamURL, FetchRoomInfo, StreamResult
    from app.media.stream_selection import StreamCandidate
    from app.ui.uikit_bridge import init_uikit
    from app.ui.video_widget import VideoWidget

    app = QApplication([])
    init_uikit()
    samples, errors, events = [], [], []
    completed = False
    state = "starting"
    state_at = time.monotonic()
    pause_position = audio_serial = None

    with tempfile.TemporaryDirectory(prefix="ddmonitor-continuity-") as directory:
        folder = Path(directory)
        for name, video_duration in (("freeze.flv", 2), ("good.mp4", 35)):
            command = [ffmpeg, "-v", "error", "-f", "lavfi", "-i",
                       f"testsrc2=size=640x360:rate=30:duration={video_duration}",
                       "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=35",
                       "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-c:a", "aac"]
            if name.endswith("mp4"):
                command += ["-movflags", "+faststart"]
            subprocess.run(command + [str(folder / name)], check=True)
        subprocess.run([ffmpeg, "-v", "error", "-i", str(folder / "good.mp4"),
                        "-vn", "-c:a", "copy", "-movflags", "+faststart", str(folder / "audio.m4a")], check=True)
        payloads = {f"/{name}": (folder / name).read_bytes() for name in ("freeze.flv", "good.mp4", "audio.m4a")}

        class Origin(BaseHTTPRequestHandler):
            def do_GET(self):
                payload = payloads.get(self.path)
                self.send_response(200 if payload else 404)
                self.send_header("Content-Length", str(len(payload or b"")))
                self.end_headers()
                if payload:
                    try:
                        self.wfile.write(payload)
                    except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                        pass

            def log_message(self, *args):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Origin)
        server.daemon_threads = True
        server_thread = threading.Thread(target=server.serve_forever, daemon=True)
        server_thread.start()
        base = f"http://127.0.0.1:{server.server_address[1]}"
        freeze = StreamCandidate(base + "/freeze.flv", "http_stream", "flv", "avc", 250)
        good = StreamCandidate(base + "/good.mp4", "http_hls", "fmp4", "avc", 250)
        audio = StreamCandidate(base + "/audio.m4a", "http_hls", "fmp4", "", 250,
                                audio_only=True, audio_codec="aac")
        GetStreamURL.start = lambda self: None
        FetchRoomInfo.start = lambda self: None
        host = QWidget()
        host.resize(900, 560)
        layout = QVBoxLayout(host)
        widget = VideoWidget(0, 0, directory, startWithDanmu=False, hardwareDecode=False)
        layout.addWidget(widget)
        poll = QTimer(host)
        poll.setInterval(250)

        def transition(name):
            nonlocal state, state_at
            state, state_at = name, time.monotonic()
            events.append(name)
            print(name, flush=True)

        def finish(error=None):
            nonlocal completed
            if completed:
                return
            completed = True
            poll.stop()
            if error:
                errors.append(error)
            result = {"events": events, "samples": samples, "errors": errors}
            widget.shutdown()
            host.close()
            host.deleteLater()
            QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
            server.shutdown()
            server.server_close()
            server_thread.join(timeout=1)
            (args.output / "result.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
            print(json.dumps({"events": events, "errors": errors, "samples": len(samples)}), flush=True)
            app.quit()

        def tick():
            nonlocal pause_position, audio_serial
            try:
                core = widget._mpv
                if core is None:
                    return
                position = core.time_pos or 0
                serial = widget.videoFrame.videoFrameSerial
                elapsed = time.monotonic() - state_at
                samples.append({"state": state, "position": position, "serial": serial,
                                "frame_info": widget.videoFrame.frameProgressAvailable,
                                "retry": widget._recoveryTimer.isActive(), "kind": widget._recoveryKind})
                if state == "starting" and widget._recoveryTimer.isActive():
                    assert position > 12 and serial > 0 and widget.videoFrame.frameProgressAvailable
                    assert widget._currentCandidate == freeze and widget._recoveryKind == "media"
                    assert not core.eof_reached and not widget._streamHistory.failed_hosts
                    pause_position = position
                    widget.mediaPlay()
                    assert not widget._recoveryTimer.isActive()
                    transition("video_freeze_detected_audio_alive_paused")
                elif state == "video_freeze_detected_audio_alive_paused" and elapsed >= 3:
                    assert core.pause and abs(position - pause_position) < 0.5
                    assert widget._currentCandidate == freeze and not widget._recoveryTimer.isActive()
                    widget.mediaPlay()
                    transition("resumed_pending_recovery")
                elif state == "resumed_pending_recovery" and widget._currentCandidate == good and position > 1:
                    assert widget.videoFrame.videoFrameSerial > serial_at_freeze()
                    assert not widget._streamHistory.failed_hosts
                    transition("alternate_format_playing")
                elif state == "alternate_format_playing" and elapsed >= 2:
                    widget.quality = widget._streamQuality = -1
                    widget.getMediaURL.setConfig(widget.roomID, -1, "")
                    widget.setMedia(StreamResult(widget.getMediaURL._request_id, widget.roomID, -1, (audio,)))
                    audio_serial = widget.videoFrame.videoFrameSerial
                    transition("audio_only")
                elif state == "audio_only" and elapsed >= 14:
                    assert position > 12, f"audio did not advance: {position}"
                    assert core.vid is False, f"video track selection: {core.vid!r}"
                    assert serial == audio_serial, f"audio-only frame count changed: {audio_serial} -> {serial}"
                    assert not widget._recoveryTimer.isActive(), "audio-only scheduled a false recovery"
                    assert all(track["type"] != "video" for track in core.track_list), "audio fixture contains video"
                    transition("audio_only_continuous")
                    finish()
                if time.monotonic() - state_at > 24:
                    finish(f"phase timeout: {state}")
            except Exception as exc:
                finish(f"{state}: {type(exc).__name__}: {exc}")

        def serial_at_freeze():
            return max(item["serial"] for item in samples if item["state"] == "starting")

        def start():
            widget.roomID = widget._danmakuHistoryRoomId = "10000"
            widget.liveStatus = 1
            widget.getMediaURL.setConfig(widget.roomID, 250, "")
            widget.setMedia(StreamResult(widget.getMediaURL._request_id, widget.roomID, 250, (freeze, good)))
            poll.start()

        poll.timeout.connect(tick)
        host.show()
        QTimer.singleShot(0, start)
        QTimer.singleShot(65000, lambda: finish("overall timeout"))
        app.exec()
    return int(bool(errors) or not completed)


if __name__ == "__main__":
    raise SystemExit(main())
