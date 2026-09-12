"""Interruptible transitions for small UI surfaces, never for video/GL widgets."""

from PySide6.QtCore import QAbstractAnimation, QEasingCurve, QObject, QPropertyAnimation, Qt
from PySide6.QtWidgets import QGraphicsOpacityEffect

from qfluentwidgets_pro import RoundMenu


def animations_enabled():
    """Use the same preference as the Fluent menu and page transitions."""
    return bool(getattr(RoundMenu, "animationEnabled", True))


class FadeVisibility(QObject):
    """Reverse an overlay fade from its current opacity without restarting it."""

    def __init__(self, widget, duration=150):
        super().__init__(widget)
        self.widget = widget
        self.duration = duration
        self.target_visible = not widget.isHidden()
        self.effect = QGraphicsOpacityEffect(widget)
        self.effect.setOpacity(1.0 if self.target_visible else 0.0)
        widget.setGraphicsEffect(self.effect)
        self.animation = QPropertyAnimation(self.effect, b"opacity", self)
        self.animation.setEasingCurve(QEasingCurve.OutCubic)
        self.animation.finished.connect(self._finish)

    def setVisible(self, visible, *, animate=True):
        visible = bool(visible)
        target = 1.0 if visible else 0.0
        if (visible == self.target_visible and animate and animations_enabled()
                and self.animation.state() == QAbstractAnimation.Running):
            # Hover/pressed/clicked can request the same state within one fade.
            # Preserve its timeline instead of repeatedly restarting the easing.
            return
        if visible == self.target_visible and self.effect.opacity() == target:
            self.widget.setVisible(visible)
            return
        self.target_visible = visible
        self.animation.stop()
        self.widget.setAttribute(Qt.WA_TransparentForMouseEvents, not visible)
        if visible:
            self.widget.show()
        if not animate or not animations_enabled() or not self.widget.isVisible():
            self.effect.setOpacity(target)
            self._finish()
            return
        self.animation.setStartValue(self.effect.opacity())
        self.animation.setEndValue(target)
        distance = abs(target - self.effect.opacity())
        self.animation.setDuration(max(40, round(self.duration * distance)))
        self.animation.start()

    def _finish(self):
        self.effect.setOpacity(1.0 if self.target_visible else 0.0)
        if not self.target_visible:
            self.widget.hide()
