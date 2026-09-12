"""Offline chat layout ablation; measures shaping cost, not live playback FPS."""

import argparse
import json
import os
from pathlib import Path
import statistics
import sys
import time


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from PySide6.QtGui import QFontDatabase
    from PySide6.QtWidgets import QApplication
    from app.danmaku.events import DanmakuEvent
    from app.ui.danmaku_workbench import DanmakuWorkbench

    app = QApplication([])
    if sys.platform == "win32":
        QFontDatabase.addApplicationFont("C:/Windows/Fonts/msyh.ttc")
    workbench = DanmakuWorkbench(max_events=500)
    delegate = workbench.itemDelegate
    messages = [f"观众 {index}：这段配合很精彩 😀 https://example.com/" * (index % 4 + 1) for index in range(400)]

    def sample(cached):
        delegate._layouts.clear()
        for message in messages:
            delegate.bodyLayout(message, 360)
        started = time.perf_counter()
        for _ in range(10):
            for message in messages:
                if not cached:
                    delegate._layouts.clear()
                delegate.bodyLayout(message, 360)
        return (time.perf_counter() - started) * 1000

    timings = {"cached": [], "uncached": []}
    for _ in range(5):
        for name in timings:
            timings[name].append(sample(name == "cached"))

    scroll_calls = []
    workbench.listView.scrollToBottom = lambda: scroll_calls.append(1)
    app.processEvents()
    scroll_calls.clear()
    for batch in range(10):
        workbench.appendEvents([
            DanmakuEvent(event_id=f"{batch}-{row}", room_id="demo", text=f"消息 {row}")
            for row in range(40)
        ])
        workbench.model.flush_pending()
    app.processEvents()
    result = {
        "workload": {"unique_messages": 400, "layout_requests": 4000, "logical_width": 360, "repeats": 5},
        "layout_ms": {name: {"median": round(statistics.median(values), 3), "samples": [round(value, 3) for value in values]}
                      for name, values in timings.items()},
        "view_updates": {"source_batches": 10, "inserted_events": 400, "scroll_to_bottom_calls": len(scroll_calls)},
        "limitations": "Synthetic text shaping and one event-loop burst; not live FPS, latency or CPU usage.",
    }
    assert workbench.model.rowCount() == 400 and len(scroll_calls) == 1
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False))
    workbench.close()


if __name__ == "__main__":
    main()
