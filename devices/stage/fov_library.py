"""The Stage settings' "Saved FOVs" box: every saved FOV (this run's and the
archive's) with its position, a snapshot preview, and delete."""
from __future__ import annotations

from pathlib import Path

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtWidgets import (
    QAbstractItemView, QGroupBox, QLabel, QMessageBox, QPushButton,
    QTreeWidget, QTreeWidgetItem, QVBoxLayout,
)

from acqApp.devices.stage import fov_store
from acqApp.widgets import button_row

_COLS = ("Name", "Saved", "X µm", "Y µm", "Z µm", "Where", "Snapshot")


def _num(v: float | None) -> str:
    return "—" if v is None else f"{v:.0f}"


class FovLibrary(QGroupBox):
    preview_requested = pyqtSignal(object)   # a SavedFov
    deleted = pyqtSignal(list)               # the deleted FOVs' paths

    def __init__(self, parent=None) -> None:
        super().__init__("Saved FOVs", parent)
        self._fovs: list[fov_store.SavedFov] = []
        self._tree = QTreeWidget()
        self._tree.setHeaderLabels(_COLS)
        self._tree.setRootIsDecorated(False)
        self._tree.setUniformRowHeights(True)
        self._tree.setSelectionMode(
            QAbstractItemView.SelectionMode.ExtendedSelection)
        self._tree.itemSelectionChanged.connect(self._sync_buttons)
        self._tree.itemDoubleClicked.connect(lambda *_: self._preview())
        self._lbl_count = QLabel()
        self._lbl_count.setStyleSheet("color:#9aa0a6;")

        self._btn_preview = QPushButton("Show snapshot + ROIs…")
        self._btn_preview.setToolTip("The selected FOV's camera snapshot, with "
                                     "its paired ROI set if there is one.")
        self._btn_preview.clicked.connect(self._preview)
        self._btn_delete = QPushButton("Delete…")
        self._btn_delete.setToolTip(
            "Delete the selected FOVs and their snapshots from disk. Routine "
            "steps keep their own copy of the position.")
        self._btn_delete.clicked.connect(self._delete)
        btn_reload = QPushButton("Refresh")
        btn_reload.clicked.connect(self.reload)

        lay = QVBoxLayout(self)
        lay.addWidget(self._tree, 1)
        lay.addLayout(button_row(self._btn_preview, self._btn_delete,
                                 right=(self._lbl_count, btn_reload)))
        self._sync_buttons()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self.reload()

    def reload(self) -> None:
        """Re-read both folders, newest first; keeps the selection by path."""
        keep = {f.path for f in self._selected()}
        try:
            session = fov_store.list_session()
            archive = fov_store.list_archive()
        except OSError:
            session, archive = [], []
        here = {f.path for f in session}
        self._fovs = sorted(session + archive, key=lambda f: f.saved_at,
                            reverse=True)
        self._tree.clear()
        for f in self._fovs:
            item = QTreeWidgetItem([
                f.name, f.saved_at.replace("T", " "), _num(f.x_um),
                _num(f.y_um), _num(f.z_um),
                "this run" if f.path in here else "archive",
                "yes" if f.image_path is not None else "—"])
            for c in (2, 3, 4):
                item.setTextAlignment(c, Qt.AlignmentFlag.AlignRight
                                      | Qt.AlignmentFlag.AlignVCenter)
            item.setToolTip(0, str(f.path))
            self._tree.addTopLevelItem(item)
            item.setSelected(f.path in keep)
        for c in range(len(_COLS)):
            self._tree.resizeColumnToContents(c)
        n = len(self._fovs)
        self._lbl_count.setText(f"{n} saved" if n else "none saved")
        self._sync_buttons()

    def _selected(self) -> list[fov_store.SavedFov]:
        rows = sorted(self._tree.indexOfTopLevelItem(i)
                      for i in self._tree.selectedItems())
        return [self._fovs[r] for r in rows if 0 <= r < len(self._fovs)]

    def _sync_buttons(self) -> None:
        sel = self._selected()
        self._btn_preview.setEnabled(len(sel) == 1)
        self._btn_delete.setEnabled(bool(sel))

    def _preview(self) -> None:
        sel = self._selected()
        if len(sel) == 1:
            self.preview_requested.emit(sel[0])

    def _delete(self) -> None:
        sel = self._selected()
        if not sel:
            return
        names = ", ".join(f'"{f.name}"' for f in sel[:5])
        more = f" and {len(sel) - 5} more" if len(sel) > 5 else ""
        if QMessageBox.question(
            self, "Delete FOVs",
            f"Delete {len(sel)} saved FOV{'s' * (len(sel) > 1)} ({names}{more}) "
            f"and their snapshots from disk? This can't be undone."
        ) != QMessageBox.StandardButton.Yes:
            return
        gone: list[Path] = []
        failed: list[str] = []
        for f in sel:
            try:
                fov_store.delete(f)
                gone.append(f.path)
            except OSError as e:
                failed.append(f"{f.name}: {e}")
        self.reload()
        if gone:
            self.deleted.emit(gone)
        if failed:
            QMessageBox.warning(self, "Delete FOVs",
                                "Could not delete:\n" + "\n".join(failed))
