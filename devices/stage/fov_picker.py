"""Picker for a saved FOV bookmark (`fov_store`'s Qt front end), used by the
Stage tab's "Go to FOV…" and a routine step's "FOV…". A `SessionPicker` like
the DMD's `RoiSetPicker`, plus the position in each row and a thumbnail.
"""
from __future__ import annotations

from pathlib import Path

from PyQt6.QtCore import QSize, Qt
from PyQt6.QtGui import QIcon, QPixmap
from PyQt6.QtWidgets import QMessageBox

from acqApp.devices.stage import fov_store
from acqApp.widgets import SessionPicker, mouse_only

_THUMB = QSize(64, 64)


class FovPicker(SessionPicker):
    """Modal picker. `.fov` is the chosen `SavedFov` after `exec()`, else `None`."""

    def __init__(self, parent=None):
        super().__init__(
            parent, fov_store,
            title="Choose a saved FOV",
            empty="(none saved this session)",
            browse_caption="Older FOV",
            browse_filter="FOV bookmarks (*.fov.json);;All files (*)",
            browse_tip="FOVs from earlier runs live here, not in the quick "
                       "list above, so a long history never slows finding "
                       "today's spot.",
            icon_size=_THUMB)
        self.fov: fov_store.SavedFov | None = None
        mouse_only(self)

    def keyPressEvent(self, event) -> None:
        # Choosing is a stage move (Go to FOV): double-click or OK, not Enter.
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            event.accept()
            return
        super().keyPressEvent(event)

    def row(self, rec) -> tuple[str, QIcon | None]:
        z_txt = "" if rec.z_um is None else f", {rec.z_um:.0f}"
        text = (f"{rec.name}  ({rec.saved_at})  "
                f"[{rec.x_um:.0f}, {rec.y_um:.0f}{z_txt}] µm")
        if rec.image_path is None:
            return text, None
        pix = QPixmap(str(rec.image_path))
        return text, (None if pix.isNull() else QIcon(pix))

    def chose(self, path: Path) -> None:
        # Callers read `.fov`, not `.path` — the position is the point.
        try:
            self.fov = fov_store.load(path)
        except (OSError, ValueError, TypeError) as e:     # Browse takes any file
            QMessageBox.warning(self, "Saved FOV", f"Can't read {path.name}: {e}")
            return
        super().chose(path)
