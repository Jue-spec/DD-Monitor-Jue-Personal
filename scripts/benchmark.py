"""Offline ablations: batching, text caching, filtering and recorder admission.

Run from the repository root: python scripts/benchmark.py --output result.json
Each case uses synthetic events, warm-up and repeated samples. Wall times are
microbenchmarks, not live playback FPS or whole-application CPU measurements.
"""

from __future__ import annotations

import argparse
from dataclasses import asdict
import gc
import importlib.metadata
import json
import os
from pathlib import Path
import platform
import statistics
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QModelIndex  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from app.danmaku.events import DanmakuEvent  # noqa: E402
from app.danmaku.model import DanmakuEventModel, DanmakuFilterProxyModel, DanmakuRole  # noqa: E402
from app.danmaku.renderer import DanmakuImageCache, DanmakuStyle  # noqa: E402
from app.danmaku.replay import DanmakuEventRecorder, load_events  # noqa: E402


def measure(fn, repeats):
    fn()
    samples = []
    details = []
    for _ in range(repeats):
        gc.collect()
        start = time.perf_counter()
        detail = fn()
        samples.append((time.perf_counter() - start) * 1000)
        details.append(detail or {})
    result = {"median_ms": round(statistics.median(samples), 3), "samples_ms": [round(x, 3) for x in samples]}
    if detail:
        result.update({key: value for key, value in detail.items() if key != "admission_ms"})
    admission = [item["admission_ms"] for item in details if "admission_ms" in item]
    if admission:
        result["admission_samples_ms"] = [round(x, 3) for x in admission]
        result["admission_median_ms"] = round(statistics.median(admission), 3)
    return result


def run(repeats=5, count=2000):
    app = QApplication.instance() or QApplication([])
    events = [
        DanmakuEvent(
            event_id=f"bench-{i}",
            room_id="10000",
            connection_id=1,
            kind="danmaku",
            text=f"synthetic message {i % 32}",
            uname=f"user-{i % 16}",
            timestamp_ms=1_700_000_000_000 + i,
        )
        for i in range(count)
    ]

    def model_case(batch_size):
        model = DanmakuEventModel(max_events=500, max_pending=count)
        signals = []
        model.rowsInserted.connect(lambda *args: signals.append(1))
        for offset in range(0, count, batch_size):
            model.append_events(events[offset : offset + batch_size])
            model.flush_pending()
        assert model.rowCount() == min(500, count)
        model._flush_timer.stop()
        return {"insert_signals": len(signals), "retained": model.rowCount()}

    style = DanmakuStyle()
    texts = [f"message {i % 32}" for i in range(512)]

    def cache_case(enabled):
        cache = DanmakuImageCache()
        rendered = 0
        for text in texts:
            if enabled:
                cache.get_or_create(text, "#FFFFFF", style)
            else:
                key = cache._build_key(text, "#FFFFFF", style)
                cache._render_sprite(key, text, "#FFFFFF", style)
            rendered += 1
        return {"requests": rendered, "unique_texts": 32}

    model = DanmakuEventModel(max_events=count, max_pending=count)
    model.append_events(events)
    model.flush_pending()
    model._flush_timer.stop()
    proxy = DanmakuFilterProxyModel()
    proxy.setSourceModel(model)
    proxy.set_search_text("message 1")

    class QtRoleFilter(DanmakuFilterProxyModel):
        def filterAcceptsRow(self, source_row, source_parent):
            # Same policy as the production proxy, with only the event access
            # path changed back to QModelIndex/data for the ablation.
            source = self.sourceModel()
            if source is None:
                return False
            event = source.data(source.index(source_row, 0), DanmakuRole.EVENT)
            if not isinstance(event, DanmakuEvent):
                return False
            if self._mode == "chat" and event.category != "chat":
                return False
            if self._mode == "translation" and event.category != "translation":
                return False
            if self._mode == "interaction" and event.category != "interaction":
                return False
            if self._mode == "all":
                if event.category == "translation" and self._translation_mode == 1:
                    return False
                if event.category == "chat" and self._translation_mode == 2:
                    return False
            if event.category == "interaction" and not self._accept_interaction(event):
                return False
            if self._query:
                haystack = "\n".join((event.text, event.uname, event.medal_name, event.kind_label)).casefold()
                if self._query not in haystack:
                    return False
            return True

    role_proxy = QtRoleFilter()
    role_proxy.setSourceModel(model)
    role_proxy.set_search_text("message 1")

    def search_case(role=False):
        target = role_proxy if role else proxy
        accepted = sum(target.filterAcceptsRow(row, QModelIndex()) for row in range(count))
        return {"accepted": accepted, "scanned": count}

    # Verification is outside the timed path so neither variant pays for
    # scanning the other one a second time.
    assert search_case(False) == search_case(True)

    with tempfile.TemporaryDirectory(prefix="ddmonitor-bench-") as directory:
        path = Path(directory) / "events.jsonl"

        def recorder_case():
            recorder = DanmakuEventRecorder(path)
            start = time.perf_counter()
            for event in events:
                recorder.append(event)
            admission_ms = (time.perf_counter() - start) * 1000
            recorder.close()
            assert len(recorder.load()) == count
            path.unlink()
            return {"admission_ms": round(admission_ms, 3), "events": count}

        def synchronous_recorder_case():
            start = time.perf_counter()
            with path.open("a", encoding="utf-8") as stream:
                for index, event in enumerate(events, 1):
                    stream.write(json.dumps(asdict(event), ensure_ascii=False) + "\n")
                    if index % 20 == 0:
                        stream.flush()
                admission_ms = (time.perf_counter() - start) * 1000
            assert len(load_events(path)) == count
            path.unlink()
            return {"admission_ms": admission_ms, "events": count}

        cases = {
            "model_batched": measure(lambda: model_case(64), repeats),
            "model_without_batching": measure(lambda: model_case(1), repeats),
            "sprites_cached": measure(lambda: cache_case(True), repeats),
            "sprites_without_cache": measure(lambda: cache_case(False), repeats),
            "filter_scan": measure(lambda: search_case(False), repeats),
            "filter_scan_qt_roles": measure(lambda: search_case(True), repeats),
            "recorder": measure(recorder_case, repeats),
            "recorder_synchronous_asdict": measure(synchronous_recorder_case, repeats),
        }
    app.processEvents()
    source_paths = list((ROOT / "app").rglob("*.py"))
    return {
        "environment": {"python": platform.python_version(), "system": platform.system(), "qt": importlib.metadata.version("PySide6")},
        "workload": {"events": count, "repeats": repeats, "network": False, "qt_platform": os.environ["QT_QPA_PLATFORM"]},
        "structure": {"scope": "app/", "python_files": len(source_paths), "source_bytes": sum(p.stat().st_size for p in source_paths)},
        "cases": cases,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--repeats", type=int, default=5)
    args = parser.parse_args()
    result = run(max(1, args.repeats))
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False, indent=2))
