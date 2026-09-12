"""Offline libmpv/Qt playback diagnostic; requires ffmpeg and a desktop session.

Example: python scripts/check_playback.py --hwdec auto-copy --windows 4 --output work/playback
Uses generated H.264 color bars, never reads the application configuration.
Each invocation creates its own QApplication/OpenGL backend.
"""

from __future__ import annotations

import argparse
import faulthandler
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--hwdec", choices=("no", "auto-copy"), default="no")
    parser.add_argument("--opengl", choices=("desktop", "software"), default="desktop")
    parser.add_argument("--windows", type=int, choices=range(1, 17), default=1)
    parser.add_argument("--seconds", type=float, default=4)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    faulthandler.enable()
    os.environ["QT_OPENGL"] = args.opengl
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    args.output.mkdir(parents=True, exist_ok=True)
    ffmpeg = shutil.which("ffmpeg")
    if ffmpeg is None:
        parser.error("ffmpeg is required on PATH to generate the synthetic video")

    from PySide6 import __version__ as qt_version
    from PySide6.QtCore import QTimer
    from PySide6.QtWidgets import QApplication, QGridLayout, QWidget
    from app.media.mpv_gl_widget import MpvGLWidget
    from app.media.mpv_runtime import MPV_EMBEDDED_SCRIPT_OPTIONS, load_mpv_module

    with tempfile.TemporaryDirectory(prefix="ddmonitor-playback-") as directory:
        media = Path(directory) / "bars.mp4"
        subprocess.run(
            [ffmpeg, "-v", "error", "-f", "lavfi", "-i", "smptebars=size=640x360:rate=30", "-t", "2", "-c:v", "libx264", "-pix_fmt", "yuv420p", str(media)],
            check=True,
        )
        app = QApplication([])
        host = QWidget()
        layout = QGridLayout(host)
        widgets = [MpvGLWidget() for _ in range(args.windows)]
        for index, widget in enumerate(widgets):
            layout.addWidget(widget, index // 4, index % 4)
        host.resize(min(1280, args.windows * 320), 240 * ((args.windows + 3) // 4))
        module = load_mpv_module()
        if module is None:
            raise RuntimeError("libmpv could not be loaded")
        players = []
        swaps = [0] * args.windows
        result = {"qt": qt_version, "requested_hwdec": args.hwdec, "opengl": args.opengl, "windows": []}
        failure = []

        def count_swap(index):
            swaps[index] += 1

        for index, widget in enumerate(widgets):
            widget.frameSwapped.connect(lambda index=index: count_swap(index))

        def start():
            try:
                for widget in widgets:
                    player = module.MPV(vo="libmpv", hwdec=args.hwdec, gpu_hwdec_interop="no", ao="null", loop_file="inf", **MPV_EMBEDDED_SCRIPT_OPTIONS)
                    players.append(player)
                    widget.setPlayer(player)
                    widget.setPlaybackActive(True)
                    player.play(str(media))
                result["mpv"] = players[0].mpv_version
                print("playback started", flush=True)
            except Exception as exc:
                failure.append(str(exc))
                finish()
                return
            QTimer.singleShot(int(max(1, args.seconds) * 1000), finish)

        def finish():
            try:
                for index, (widget, player) in enumerate(zip(widgets, players)):
                    player.pause = True
                    entry = {
                        "hwdec_current": player.hwdec_current,
                        "time_pos": player.time_pos,
                        "video_format": player.video_format,
                        "video_params": player.video_params,
                        "frame_swaps": swaps[index],
                        "frame_drop_count": player.frame_drop_count,
                        "decoder_frame_drop_count": player.decoder_frame_drop_count,
                    }
                    frame = widget.grabFramebuffer()
                    entry["frame_size"] = [frame.width(), frame.height()]
                    entry["frame_saved"] = frame.save(str(args.output / f"frame-{index}.png"))
                    result["windows"].append(entry)
            except Exception as exc:
                failure.append(str(exc))
            finally:
                for widget, player in zip(widgets, players):
                    widget.setPlaybackActive(False)
                    player.stop()
                    widget.setPlayer(None)
                    player.terminate()
                host.close()
                result["errors"] = failure
                result["elapsed_seconds"] = round(time.monotonic() - started, 2)
                (args.output / "result.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
                print(json.dumps(result), flush=True)
                app.quit()

        started = time.monotonic()
        host.show()
        QTimer.singleShot(0, start)
        app.exec()
        if failure or len(result["windows"]) != args.windows:
            return 1
        if any(not row["frame_saved"] or row["frame_swaps"] < 2 or row["time_pos"] is None for row in result["windows"]):
            return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
