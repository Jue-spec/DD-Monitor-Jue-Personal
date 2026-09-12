"""Exercise real HTTP errors, EOF recovery and pause with a native VideoWidget.

The local origin serves generated H.264/AAC. Only room metadata and URL discovery
are fixtures; HTTP, demuxing, playback, Qt worker signals and timers are real.
"""

from __future__ import annotations

import argparse
import faulthandler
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
    root = Path(__file__).resolve().parents[1]
    sys.path.insert(0, str(root))
    os.environ["QT_OPENGL"] = "desktop"
    faulthandler.enable()
    args.output.mkdir(parents=True, exist_ok=True)
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        parser.error("ffmpeg is required on PATH")

    from PySide6.QtCore import QCoreApplication, QEvent, QTimer
    from PySide6.QtWidgets import QApplication, QVBoxLayout, QWidget
    from app.media.stream import FetchRoomInfo, GetStreamURL
    from app.ui.uikit_bridge import init_uikit
    from app.ui.video_widget import VideoWidget

    app = QApplication([])
    init_uikit()
    requests = []
    request_headers = []
    events = []
    errors = []
    fetch_count = 0
    metadata = {"live_status": 1}
    state = "starting"
    state_at = time.monotonic()
    completed = False
    paused_position = None
    pause_requests = 0
    sync_samples = []
    frame_samples = []
    eof_fetch_start = None

    with tempfile.TemporaryDirectory(prefix="ddmonitor-http-") as directory:
        media = Path(directory) / "live.flv"
        subprocess.run([ffmpeg, "-v", "error", "-f", "lavfi", "-i",
                        "testsrc2=size=640x360:rate=30", "-f", "lavfi", "-i",
                        "sine=frequency=440:sample_rate=48000", "-t", "20", "-c:v", "libx264",
                        "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-c:a", "aac",
                        "-f", "flv", str(media)], check=True)
        payload = media.read_bytes()

        class Origin(BaseHTTPRequestHandler):
            def do_GET(self):
                requests.append(self.path)
                request_headers.append({"user_agent": self.headers.get("User-Agent"),
                                        "referer": self.headers.get("Referer")})
                if self.path.startswith("/unavailable"):
                    self.send_response(403)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                self.send_response(200)
                self.send_header("Content-Type", "video/x-flv")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                try:
                    self.wfile.write(payload)
                except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                    pass  # Switching/closing a player deliberately closes HTTP.

            def log_message(self, *args):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Origin)
        server.daemon_threads = True
        server_thread = threading.Thread(target=server.serve_forever, daemon=True)
        server_thread.start()
        port = server.server_address[1]
        bad = f"http://127.0.0.1:{port}/unavailable.flv"
        good = f"http://localhost:{port}/live.flv"

        def discover(*args):
            nonlocal fetch_count
            fetch_count += 1
            from app.media.stream_selection import StreamCandidate
            urls = [bad, good] if fetch_count == 1 else [good]
            return tuple(StreamCandidate(url, "http_stream", "flv", "avc", 250) for url in urls)

        def room_info(worker):
            worker.roomInfo.emit({"roomID": worker.roomID, "request_id": worker._request_id,
                                  "title": "Local continuity test", "uname": "Synthetic stream",
                                  **metadata})

        GetStreamURL._fetch_candidates = staticmethod(lambda room_id, quality, session_data, credential: discover())
        FetchRoomInfo.run = room_info
        host = QWidget()
        host.resize(900, 560)
        layout = QVBoxLayout(host)
        widget = VideoWidget(0, 0, directory, startWithDanmu=False, hardwareDecode=False)
        layout.addWidget(widget)
        poll = QTimer(host)
        poll.setInterval(200)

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
            data = {"events": events, "requests": requests, "url_fetches": fetch_count,
                    "avsync_max_seconds": max(sync_samples, default=None),
                    "request_headers": request_headers, "errors": errors}
            try:
                data["frame_saved"] = widget.videoFrame.grabFramebuffer().save(str(args.output / "frame.png"))
                data["audio_params"] = widget._mpv.audio_params if widget._mpv else None
            finally:
                widget.shutdown()
                host.close()
                host.deleteLater()
                QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
                server.shutdown()
                server.server_close()
                server_thread.join(timeout=1)
                (args.output / "result.json").write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
                print(json.dumps(data), flush=True)
                app.quit()

        def tick():
            nonlocal paused_position, pause_requests, eof_fetch_start
            try:
                core = widget._mpv
                if core is None:
                    return
                position = core.time_pos
                avsync = core.avsync
                if isinstance(avsync, (int, float)) and position and position > 1 and not core.pause:
                    sync_samples.append(abs(avsync))
                frame_samples.append({"serial": widget.videoFrame.videoFrameSerial,
                                      "progress": widget.videoFrame.frameProgressAvailable})
                elapsed = time.monotonic() - state_at
                if state == "starting" and widget._stream_url == good and position and position > 1:
                    assert "/unavailable.flv" in requests
                    assert all("KHTML, like Gecko" in row["user_agent"]
                               and row["referer"] == "https://live.bilibili.com/" for row in request_headers)
                    assert widget._streamHistory.preferred_host == ""
                    transition("http_403_recovered")
                elif state == "http_403_recovered" and widget._streamHistory.preferred_host == "localhost":
                    assert core.audio_params and core.audio_params["samplerate"] == 48000
                    # A metadata outage must leave this live connection intact.
                    widget._onRoomInfo({"roomID": widget.roomID, "error": "network"})
                    assert widget.videoFrame._playback_active
                    widget.mediaPlay()
                    assert widget.userPause and core.pause
                    paused_position = position
                    pause_requests = len(requests)
                    transition("paused_after_stable_playback")
                elif state == "paused_after_stable_playback" and elapsed >= 14:
                    assert core.pause and abs(core.time_pos - paused_position) < 0.5
                    assert len(requests) == pause_requests and not widget._recoveryTimer.isActive()
                    widget.mediaPlay()
                    widget._streamFetchedAt -= 120  # An older set of signed URLs.
                    eof_fetch_start = fetch_count
                    transition("resumed_waiting_for_eof")
                elif state == "resumed_waiting_for_eof" and eof_fetch_start is not None and fetch_count > eof_fetch_start and position and 1 < position < 5:
                    assert not core.pause
                    assert len([path for path in requests if path == "/live.flv"]) >= 2
                    assert sync_samples and max(sync_samples) < 0.15
                    assert any(sample["progress"] and sample["serial"] > 0 for sample in frame_samples)
                    transition("eof_refetched_and_playing")
                    finish()
                if elapsed > 25:
                    finish(f"phase timeout: {state}")
            except Exception as exc:
                finish(f"{state}: {type(exc).__name__}: {exc}")

        def start():
            widget.roomID = "10000"
            widget.mediaReload()
            poll.start()

        poll.timeout.connect(tick)
        host.show()
        QTimer.singleShot(0, start)
        QTimer.singleShot(75000, lambda: finish("overall timeout"))
        app.exec()
    return int(bool(errors) or not completed)


if __name__ == "__main__":
    raise SystemExit(main())
