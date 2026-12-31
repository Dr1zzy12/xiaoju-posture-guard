"""Single local system chime; no system volume changes or bundled recordings."""

import os
from pathlib import Path
from PyQt6.QtCore import QUrl


class Reminder:
    def __init__(self, parent, config):
        self.config = config
        self.effect = None
        self.source = None
        try:
            from PyQt6.QtMultimedia import QSoundEffect

            media = Path(os.environ.get("WINDIR", "C:/Windows")) / "Media"
            for name in ("Windows Default.wav", "Windows Ding.wav", "ding.wav"):
                if (media / name).is_file():
                    self.source = media / name
                    self.effect = QSoundEffect(parent)
                    self.effect.setLoopCount(1)
                    self.effect.setSource(QUrl.fromLocalFile(str(self.source)))
                    break
        except (OSError, ImportError, RuntimeError):
            self.effect = None

    def play(self, preview=False):
        if self.effect is None:
            return False
        if not preview and not self.config.get("chime", True):
            return False
        if self.effect.status() == type(self.effect).Status.Error:
            return False
        self.effect.setVolume(self.config.get("volume", 35) / 100)
        if not self.effect.isPlaying():
            self.effect.play()
        return True

    def stop(self):
        if self.effect is not None:
            self.effect.stop()
