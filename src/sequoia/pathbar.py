# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Danilo Tardioli <dantard@unizar.es>
#
# This file is part of Sequoia.
#
# Sequoia is free software: you can redistribute it and/or modify it under the
# terms of the GNU General Public License as published by the Free Software
# Foundation, either version 3 of the License, or (at your option) any later
# version.
#
# Sequoia is distributed in the hope that it will be useful, but WITHOUT ANY
# WARRANTY; without even the implied warranty of MERCHANTABILITY or FITNESS FOR
# A PARTICULAR PURPOSE. See the GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License along with
# Sequoia. If not, see <https://www.gnu.org/licenses/>.
"""Breadcrumb bar (Kraken/Nautilus look) showing the folder being looked at."""
import os

from PyQt5.QtCore import QSize, Qt, QTimer, pyqtSignal
from PyQt5.QtWidgets import QFrame, QHBoxLayout, QLabel, QSizePolicy, QToolButton

from .theme import HOME, icon


def _within(child, parent):
    child, parent = os.path.normpath(child), os.path.normpath(parent)
    return child == parent or child.startswith(parent.rstrip(os.sep) + os.sep)


def _safe(s):
    try:
        s.encode("utf-8")
        return s
    except UnicodeEncodeError:
        return s.encode("utf-8", "surrogateescape").decode("utf-8", "replace")


class PathBar(QFrame):
    """Crumbs from Home (or /) to the current folder.

    Crumbs inside the scanned folder emit ``selected``; crumbs above it emit
    ``scanRequested`` (they are outside what was analyzed).
    """
    selected = pyqtSignal(str)
    scanRequested = pyqtSignal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("crumbs")
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.setMinimumWidth(80)
        self._lay = QHBoxLayout(self)
        self._lay.setContentsMargins(4, 0, 4, 0)
        self._lay.setSpacing(0)
        self._lay.addStretch(1)
        self._buttons = []
        self._path = self._root = ""
        self.setFixedHeight(32)

    def sizeHint(self):
        return QSize(200, 32)

    def set_path(self, path, root):
        if (path, root) == (self._path, self._root):
            return
        self._path, self._root = path, root
        self._rebuild()

    def clear(self):
        self.set_path("", "")

    def _segments(self):
        path = self._path
        if not path:
            return []
        if _within(path, HOME):
            segs = [("Home", HOME, "user-home")]
            rel, base = os.path.relpath(path, HOME), HOME
        else:
            segs = [("", "/", "drive-harddisk")]
            rel, base = path.lstrip("/"), "/"
        if rel and rel != ".":
            for part in rel.split(os.sep):
                base = os.path.join(base, part)
                segs.append((part, base, None))
        return segs

    def _rebuild(self):
        for b, sep in self._buttons:
            for w in (b, sep):
                if w is not None:
                    self._lay.removeWidget(w)
                    w.hide()
                    w.deleteLater()
        self._buttons = []
        for i, (label, path, ic) in enumerate(self._segments()):
            sep = None
            if i > 0:
                sep = QLabel("/")
                sep.setObjectName("crumbSep")
                sep.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Preferred)
                self._lay.insertWidget(self._lay.count() - 1, sep)
            inside = _within(path, self._root)
            b = QToolButton()
            b.setAutoRaise(True)
            b.setCheckable(True)
            b.setChecked(path == self._path)
            b.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Preferred)
            b.setToolButtonStyle(Qt.ToolButtonTextBesideIcon if label and ic
                                 else Qt.ToolButtonIconOnly if ic else Qt.ToolButtonTextOnly)
            if ic:
                b.setIcon(icon(ic))
            b.setText(_safe(label))
            f = b.font()
            if path == self._path:
                f.setBold(True)
            b.setFont(f)
            if not inside:
                b.setStyleSheet("QToolButton { color: palette(mid); }")
                b.setToolTip(f"{_safe(path)}\nOutside the analyzed folder — click to scan it")
                b.clicked.connect(lambda _=False, p=path: self._outside(p))
            else:
                b.setToolTip(_safe(path) + ("  (analyzed folder)" if path == self._root else ""))
                b.clicked.connect(lambda _=False, p=path: self._inside(p))
            self._lay.insertWidget(self._lay.count() - 1, b)
            self._buttons.append((b, sep))
        QTimer.singleShot(0, self._fit)

    def _inside(self, path):
        for b, _ in self._buttons:
            b.setChecked(False)
        self.selected.emit(path)

    def _outside(self, path):
        self._rebuild()          # undo the button's checked toggle
        self.scanRequested.emit(path)

    def _fit(self):
        """Hide leading crumbs that don't fit, always keeping the last one."""
        avail = self.width() - 16
        widths = [b.sizeHint().width() + (s.sizeHint().width() if s else 0)
                  for b, s in self._buttons]
        total = sum(widths)
        visible = [True] * len(self._buttons)
        i = 0
        while total > avail and i < len(self._buttons) - 1:
            visible[i] = False
            total -= widths[i]
            i += 1
        for (b, s), v in zip(self._buttons, visible):
            b.setVisible(v)
            if s:
                s.setVisible(v)
        if True in visible:
            first = visible.index(True)
            if self._buttons[first][1]:
                self._buttons[first][1].setVisible(first > 0)

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._fit()
