"""播放器配置协调回归测试。"""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.danmaku.settings import DanmakuSettings
from app.ui.main_window import MainWindow, MAX_WINDOWS


class _Save:
    def __init__(self):
        self.count = 0

    def save(self):
        self.count += 1


def _window(widgets):
    obj = MainWindow.__new__(MainWindow)
    obj.videoWidgetList = widgets
    obj.popVideoWidgetList = []
    obj.config = {
        "danmu": [DanmakuSettings().to_config_list() for _ in range(MAX_WINDOWS)],
        "quality": [250] * MAX_WINDOWS,
        "audioChannel": [0] * MAX_WINDOWS,
        "volume": [50] * MAX_WINDOWS,
        "volumeAmplify": [1.0] * MAX_WINDOWS,
        "muted": [1] * MAX_WINDOWS,
        "translator": [False] * MAX_WINDOWS,
        "player": [0] * MAX_WINDOWS,
        "layout": [[0, 0, 1, 1]] * MAX_WINDOWS,
    }
    obj.configManager = _Save()
    obj.sender = lambda: widgets[0]
    obj.mainLayout = SimpleNamespace(addWidget=lambda *a: None, removeWidget=lambda *a: None, activate=lambda: None)
    obj.liverPanel = SimpleNamespace(updatePlayingStatus=lambda *_: None)
    return obj


def test_set_danmu_only_persists_sender_and_does_not_scan_hidden_popups():
    main = SimpleNamespace(id=0, textSetting=DanmakuSettings(enabled=False))
    popup = SimpleNamespace(id=16, textSetting=DanmakuSettings(enabled=True))
    window = _window([main])
    window.popVideoWidgetList = [popup]
    window.sender = lambda: main
    window.setDanmu()
    assert window.config["danmu"][0][0] is False
    assert window.config["danmu"][0][0] is False


def test_invalid_exchange_id_is_ignored():
    widgets = [SimpleNamespace(id=i) for i in range(2)]
    window = _window(widgets)
    before = list(window.config["danmu"])
    window.exchangeMedia([-1, 1, 0, 0])
    assert window.config["danmu"] == before


def test_layout_normalizer_rejects_out_of_range_ids():
    assert MainWindow._normaliseLayoutConfig([(16, 0, 1, 1)]) == []


@pytest.mark.parametrize("sizes", [(100, 100), (100, 200)])
def test_exchange_swaps_all_runtime_configuration(sizes):
    class Video:
        def __init__(self, ident):
            self.id = ident
            self.textSetting = DanmakuSettings()
            self.topLabel = SimpleNamespace(text=lambda: f"窗口{ident + 1}", setText=lambda _: None)
            self.volume = 10 + ident
            self.volumeAmplify = 1 + ident
            self.quality = 250 + ident
            self.audioChannel = ident
            self.applyDanmuSettings = lambda: None
            self.textBrowser = None

        def width(self):
            return sizes[self.id]

        def height(self):
            return 100

        def get_mute(self):
            return False

        def get_volume(self):
            return self.volume

        def mediaMute(self, *a, **k):
            pass

        def setVolume(self, value):
            self.volume = value

    window = _window([Video(0), Video(1)])
    first, second = window.videoWidgetList
    first.textSetting = DanmakuSettings(enabled=False)
    second.textSetting = DanmakuSettings(enabled=True)
    original_runtime = [(v.volume, v.quality, v.volumeAmplify, v.textSetting) for v in window.videoWidgetList]
    for key, vals in {
        "quality": [100, 400],
        "audioChannel": [1, 5],
        "volume": [20, 80],
        "volumeAmplify": [1.2, 2.0],
        "muted": [1, 2],
        "translator": [True, False],
        "danmu": [["a"], ["b"]],
    }.items():
        window.config[key] = vals + [vals[-1]] * (MAX_WINDOWS - 2)
    window.exchangeMedia([0, "r0", 1, "r1"])
    assert window.config["quality"][:2] == [400, 100]
    assert window.config["volumeAmplify"][:2] == [2.0, 1.2]
    assert window.config["audioChannel"][:2] == [5, 1]
    assert window.videoWidgetList == [second, first]
    assert [(v.volume, v.quality, v.volumeAmplify, v.textSetting) for v in window.videoWidgetList] == original_runtime[::-1]


def _playback_settings(ident, volume):
    from app.ui.video_widget import VideoWidget

    player = SimpleNamespace(
        id=ident,
        quality=400,
        audioChannel=5,
        volume=volume,
        volumeAmplify=2.0,
        muted=True,
        textSetting=DanmakuSettings(enabled=False),
        rollingSetting={"enabled": False},
        hardwareDecode=True,
        isHidden=lambda: False,
        isVisible=lambda: False,
        resize=Mock(),
        restoreGeometry=lambda _: False,
        show=Mock(),
        showMaximized=Mock(),
        showDanmu=Mock(),
        setDanmakuBaseViewport=Mock(),
        mediaReload=Mock(),
        applyDanmuSettings=Mock(),
    )
    player.setHardwareDecode = lambda value: setattr(player, "hardwareDecode", value)
    player.set_audio_channel = lambda value: setattr(player, "audioChannel", value)
    player.setVolume = lambda value: setattr(player, "volume", value)
    player.mediaMute = lambda value, **kwargs: setattr(player, "muted", value == 2)
    player.copyPlaybackSettingsFrom = lambda source: VideoWidget.copyPlaybackSettingsFrom(player, source)
    return player


def test_popup_round_trip_uses_latest_settings_and_never_multiplies_volume(qapp):
    main = _playback_settings(0, 30)
    popup = _playback_settings(16, 90)
    window = _window([main])
    window.popVideoWidgetList = [popup]
    window._getOrCreatePopVideoWidget = lambda _: popup
    window._resolveDanmakuBaseViewport = lambda: (1280, 720)

    window.popWindow([0, "10000", 400, False, False])
    assert popup.volume == 30 and popup.volumeAmplify == 2.0
    assert popup.muted and popup.quality == main.quality
    assert popup.textSetting is not main.textSetting
    assert popup.textSetting.to_config_list() == main.textSetting.to_config_list()
    popup.mediaReload.assert_called_once()

    popup.volume = 45
    popup.volumeAmplify = 1.5
    popup.quality = 80
    popup.audioChannel = 0
    popup.muted = False
    popup.textSetting.enabled = True
    window.closePopWindow([16, "10000"])

    assert main.volume == 45 and main.volumeAmplify == 1.5
    assert main.quality == 80 and main.audioChannel == 0 and not main.muted
    assert main.textSetting.enabled
    assert main.textSetting is not popup.textSetting
    assert window.config["volume"][0] == 45
    assert window.config["quality"][0] == 80
    assert window.config["danmu"][0][0] is True
    main.mediaReload.assert_called_once()
