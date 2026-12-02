# DD Monitor Jue Personal

A Windows-focused community fork of [BaoZiFly-233/DD_Monitor](https://github.com/BaoZiFly-233/DD_Monitor), based on upstream tag `v3.51`. Original project by 神君Channel, with upstream v3.51 maintained by BaoZi_Fly.

## Changes

- Double-click to focus a stream and double-click again to return.
- Four-tile and main-view layouts, with click-to-promote, drag-to-swap, and a highlighted drop target.
- All embedded rooms play audio in multi-window layouts. Focusing a single room routes audio exclusively to it. Scrolling danmaku can independently follow the main room.
- A compact menu bar, an immersive view with hover controls and Escape to exit, and a live danmaku font-size slider.
- Add-room shortcut, batch room IDs, and a name filter for the followed-streamer list.
- Windows playback prefers HLS/fMP4 H.264 and can fall back across available formats. The QR-login handler preserves the session when the login response supplies it through cookies.

## Run from source

Use Python 3.11 on Windows, install dependencies from `requirements.txt`, and place the appropriate `libmpv-2.dll` beside the entry point as described in the [upstream v3.51 README](https://github.com/BaoZiFly-233/DD_Monitor/tree/v3.51). Then run:

    python -X utf8 DD监控室.py

Runtime account data stays in the user's local configuration. This branch adds no runtime configuration, login data, room selections, logs, or binaries.

The fork retains the upstream [GNU LGPL 2.1 license](LICENSE) and original notices. It is an independent fork.
