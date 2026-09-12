"""设置对话框预览状态回归测试。"""

import time

from app.core.config_manager import ConfigManager, DEFAULT_CONFIG
from app.ui import settings_dialog


def _dialog(tmp_path):
    resources = tmp_path / "resources"
    resources.mkdir()
    manager = ConfigManager(str(tmp_path))
    config = dict(DEFAULT_CONFIG)
    manager.config = config
    return settings_dialog.SettingsDialog(None, config, manager, lambda: None, lambda: None)


def test_reject_restores_original_accent(qapp, tmp_path, monkeypatch):
    accent_changes = []
    monkeypatch.setattr(settings_dialog, "set_accent", accent_changes.append)
    dialog = _dialog(tmp_path)

    dialog._previewAccent(1)
    dialog.reject()

    assert accent_changes == ["teal", "blue"]
    dialog.deleteLater()


def test_applied_settings_do_not_restore_preview(qapp, tmp_path, monkeypatch):
    accent_changes = []
    monkeypatch.setattr(settings_dialog, "set_accent", accent_changes.append)
    dialog = _dialog(tmp_path)

    dialog._previewAccent(1)
    dialog._settings_applied = True
    dialog.reject()

    assert accent_changes == ["teal"]
    dialog.deleteLater()


def test_reopened_dialog_reuses_widget_and_discards_unapplied_values(qapp, tmp_path):
    dialog = _dialog(tmp_path)
    expected_volume = dialog.config["globalVolume"]
    dialog.show()
    qapp.processEvents()
    dialog.volumeSlider.setValue(87)
    started = time.perf_counter()
    dialog.close()
    close_elapsed = time.perf_counter() - started
    dialog._settings_applied = True
    dialog.show()
    qapp.processEvents()

    assert close_elapsed < 0.15
    assert dialog.volumeSlider.value() == expected_volume
    assert not dialog._settings_applied
    dialog.close()
    dialog.deleteLater()


def test_semantic_navigation_and_legacy_indices(qapp, tmp_path):
    dialog = _dialog(tmp_path)
    assert dialog.tabWidget._stack.count() == 4
    for name, expected in (("playback", 0), ("danmaku", 1), ("workspace", 2), ("about", 3)):
        dialog.selectSection(name)
        assert dialog.tabWidget.currentIndex() == expected
    dialog.tabWidget.setLegacyIndex(5)
    assert dialog.tabWidget.currentIndex() == 3
    dialog.deleteLater()


def test_rapid_navigation_finishes_on_requested_page(qapp, tmp_path):
    dialog = _dialog(tmp_path)
    dialog.show()
    for index in (1, 2, 3, 0, 2):
        dialog.tabWidget.setCurrentIndex(index)
    qapp.processEvents()
    assert dialog.tabWidget.currentIndex() == 2
    assert dialog.tabWidget._stack.currentWidget().geometry().top() >= 0
    dialog.close()
    dialog.deleteLater()


def test_merged_pages_are_scrollable_in_narrow_dialog(qapp, tmp_path):
    dialog = _dialog(tmp_path)
    dialog.resize(430, 360)
    dialog.selectSection("playback")
    qapp.processEvents()
    page = dialog.tabWidget._stack.currentWidget()
    assert page.verticalScrollBar().maximum() > 0
    dialog.selectSection("workspace")
    qapp.processEvents()
    assert dialog.tabWidget._stack.currentWidget().verticalScrollBar().maximum() > 0
    dialog.deleteLater()
