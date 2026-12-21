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
"""Sequoia — a disk usage analyzer in Python and Qt, inspired by GNOME Baobab."""
import argparse
import datetime
import heapq
import os
import shutil
import stat
import subprocess
import sys
import time

import qtpy
from qtpy.QtCore import (QAbstractItemModel, QAbstractTableModel, QFile, QModelIndex,
                          QRectF, QSettings, QSize, QSortFilterProxyModel, Qt, QThread, QUrl,
                          QTimer, Signal)
from qtpy.QtGui import QDesktopServices, QIcon, QKeySequence, QPainter, QPalette
from qtpy.QtWidgets import (QAbstractItemView, QAction, QActionGroup, QApplication, QFrame, QDialog, QDialogButtonBox, QFileDialog, QFileIconProvider,
                             QHBoxLayout, QHeaderView, QLabel, QLayout, QLineEdit, QListWidget,
                             QListWidgetItem, QMainWindow, QMenu, QMessageBox, QPlainTextEdit, QSizePolicy,
                             QProgressBar, QPushButton, QSpinBox, QSplitter, QStackedWidget, QStyle,
                             QStyledItemDelegate, QToolButton, QTreeView, QVBoxLayout,
                             QWidget)

from . import desktop

# Qt5 views want the alignment as an int; PyQt6 enums are not ints.
_RIGHT_ALIGN = (int(Qt.AlignRight | Qt.AlignVCenter) if qtpy.QT5
                else Qt.AlignRight | Qt.AlignVCenter)
from .pathbar import PathBar
from .sidebar import Sidebar
from .theme import STYLE, chevron_icon, icon

FRACTION_ROLE = Qt.UserRole + 1
SORT_ROLE = Qt.UserRole + 2


# ----------------------------------------------------------------- helpers

def human_size(n):
    if n < 1000:
        return f"{n} bytes"
    for unit in ("kB", "MB", "GB", "TB", "PB"):
        n /= 1000
        if n < 1000 or unit == "PB":
            return f"{n:.1f} {unit}"


def fmt_time(t):
    return datetime.datetime.fromtimestamp(t).strftime("%Y-%m-%d %H:%M") if t else ""


def safe(s):
    """Make names with undecodable bytes displayable by Qt."""
    try:
        s.encode("utf-8")
        return s
    except UnicodeEncodeError:
        return s.encode("utf-8", "surrogateescape").decode("utf-8", "replace")


def settings():
    return QSettings("sequoia", "sequoia")   # ~/.config/sequoia/sequoia.conf


def setup_header(view, widths, default_sort, state=None):
    """Make every column resizable and movable, then restore a saved layout."""
    view.setSortingEnabled(False)      # sort once, at the end, not on every change
    hdr = view.header()
    hdr.setSectionsMovable(True)
    hdr.setFirstSectionMovable(True)
    hdr.setStretchLastSection(True)
    hdr.setSectionResizeMode(QHeaderView.Interactive)
    for col, width in widths:
        hdr.resizeSection(col, width)
    if state is None or not hdr.restoreState(state):
        hdr.setSortIndicator(*default_sort)
    view.setSortingEnabled(True)       # sorts by the header's sort indicator


class Node:
    """A file or directory. Files have children=None."""
    __slots__ = ("name", "parent", "children", "size", "count", "mtime", "row", "error")

    def __init__(self, name, parent, is_dir, size=0, mtime=0.0):
        self.name = name            # the root holds its absolute path here
        self.parent = parent
        self.children = [] if is_dir else None
        self.size = size            # bytes allocated on disk
        self.count = 0              # number of items below a directory
        self.mtime = mtime          # latest modification inside
        self.row = 0                # position within parent.children
        self.error = False          # directory could not be fully read

    @property
    def is_dir(self):
        return self.children is not None

    def path(self):
        parts, n = [], self
        while n is not None:
            parts.append(n.name)
            n = n.parent
        return os.path.join(*reversed(parts))

    def label(self):
        return safe(self.name if self.parent is None else self.name)


class Cancelled(Exception):
    pass


class Scanner(QThread):
    progress = Signal(object, object, str)   # items, bytes, current dir
    done = Signal(object)                     # root Node, or None if cancelled
    failed = Signal(str)

    def __init__(self, path, one_filesystem=True):
        super().__init__()
        self.path = path
        self.one_filesystem = one_filesystem
        self._cancel = False

    def cancel(self):
        self._cancel = True

    def run(self):
        try:
            root = self.scan()
        except Cancelled:
            self.done.emit(None)
        except OSError as e:
            self.failed.emit(str(e))
        else:
            self.done.emit(root)

    def scan(self):
        root_path = os.path.abspath(self.path)
        st = os.stat(root_path)
        if not stat.S_ISDIR(st.st_mode):
            raise NotADirectoryError(f"{root_path} is not a directory")
        root = Node(root_path, None, True, st.st_blocks * 512, st.st_mtime)
        dev = st.st_dev
        seen_links = set()
        stack = [(root, root_path)]
        order = []                       # directories in pre-order
        items = total = 0
        last = 0.0

        while stack:
            if self._cancel:
                raise Cancelled
            node, path = stack.pop()
            order.append(node)
            children = node.children
            try:
                with os.scandir(path) as it:
                    for e in it:
                        try:
                            st = e.stat(follow_symlinks=False)
                        except OSError:
                            continue
                        size = st.st_blocks * 512
                        if stat.S_ISDIR(st.st_mode):
                            child = Node(e.name, node, True, size, st.st_mtime)
                            children.append(child)
                            if not self.one_filesystem or st.st_dev == dev:
                                stack.append((child, e.path))
                        else:
                            if st.st_nlink > 1:  # count hard links once
                                key = (st.st_dev, st.st_ino)
                                if key in seen_links:
                                    continue
                                seen_links.add(key)
                            children.append(Node(e.name, node, False, size, st.st_mtime))
                        items += 1
                        total += size
            except OSError:
                node.error = True

            now = time.monotonic()
            if now - last > 0.1:
                last = now
                self.progress.emit(items, total, path)

        # Children are always processed before their parents in reverse pre-order.
        for node in reversed(order):
            kids = node.children
            kids.sort(key=lambda n: n.size, reverse=True)
            size, count, mtime = node.size, len(kids), node.mtime
            for i, k in enumerate(kids):
                k.row = i
                size += k.size
                count += k.count
                if k.mtime > mtime:
                    mtime = k.mtime
            node.size, node.count, node.mtime = size, count, mtime
        return root


# ------------------------------------------------------------------- model

class DiskModel(QAbstractItemModel):
    NAME, SIZE, USAGE, CONTENTS, MODIFIED = range(5)
    HEADERS = ["Name", "Size", "Usage", "Contents", "Modified"]

    def __init__(self, root, parent=None):
        super().__init__(parent)
        self.root = root
        prov = QFileIconProvider()
        self.dir_icon = prov.icon(QFileIconProvider.Folder)
        self.file_icon = prov.icon(QFileIconProvider.File)
        self.warn_icon = icon("dialog-warning")

    # structure
    def index(self, row, column, parent=QModelIndex()):
        if not parent.isValid():
            return self.createIndex(0, column, self.root) if row == 0 else QModelIndex()
        p = parent.internalPointer()
        if p.children is None or not 0 <= row < len(p.children):
            return QModelIndex()
        return self.createIndex(row, column, p.children[row])

    def parent(self, index=None):
        if index is None:
            return super().parent()
        if not index.isValid():
            return QModelIndex()
        p = index.internalPointer().parent
        return QModelIndex() if p is None else self.createIndex(p.row, 0, p)

    def index_for(self, node, column=0):
        return self.createIndex(node.row, column, node)

    def rowCount(self, parent=QModelIndex()):
        if not parent.isValid():
            return 1
        if parent.column() > 0:
            return 0
        kids = parent.internalPointer().children
        return len(kids) if kids else 0

    def columnCount(self, parent=QModelIndex()):
        return len(self.HEADERS)

    def hasChildren(self, parent=QModelIndex()):
        if not parent.isValid():
            return True
        return parent.column() == 0 and bool(parent.internalPointer().children)

    # content
    def headerData(self, section, orientation, role=Qt.DisplayRole):
        if orientation == Qt.Horizontal and role == Qt.DisplayRole:
            return self.HEADERS[section]
        return None

    @staticmethod
    def fraction(n):
        return n.size / n.parent.size if n.parent and n.parent.size else 1.0

    def data(self, index, role=Qt.DisplayRole):
        if not index.isValid():
            return None
        n, col = index.internalPointer(), index.column()
        if role == Qt.DisplayRole:
            if col == self.NAME:
                return n.label()
            if col == self.SIZE:
                return human_size(n.size)
            if col == self.USAGE:
                return f"{self.fraction(n) * 100:.1f} %"
            if col == self.CONTENTS:
                return (f"{n.count:,} item" + ("" if n.count == 1 else "s")) if n.is_dir else ""
            if col == self.MODIFIED:
                return fmt_time(n.mtime)
        elif role == Qt.DecorationRole and col == self.NAME:
            if n.error:
                return self.warn_icon
            return self.dir_icon if n.is_dir else self.file_icon
        elif role == Qt.TextAlignmentRole and col in (self.SIZE, self.CONTENTS):
            return _RIGHT_ALIGN
        elif role == Qt.ToolTipRole and col == self.NAME:
            tip = safe(n.path())
            if n.error:
                tip += "\n(some contents could not be read)"
            return tip
        elif role == FRACTION_ROLE:
            return self.fraction(n)
        return None

    def sort(self, column, order=Qt.AscendingOrder):
        keys = {
            self.NAME: lambda n: n.name.lower(),
            self.SIZE: lambda n: n.size,
            self.USAGE: lambda n: n.size,
            self.CONTENTS: lambda n: n.count,
            self.MODIFIED: lambda n: n.mtime,
        }
        key, rev = keys[column], order == Qt.DescendingOrder
        self.layoutAboutToBeChanged.emit()
        old = self.persistentIndexList()
        refs = [(i.internalPointer(), i.column()) for i in old]
        stack = [self.root]
        while stack:
            n = stack.pop()
            n.children.sort(key=key, reverse=rev)
            for i, c in enumerate(n.children):
                c.row = i
                if c.children:
                    stack.append(c)
        self.changePersistentIndexList(old, [self.createIndex(n.row, c, n) for n, c in refs])
        self.layoutChanged.emit()

    def remove(self, node):
        p, row = node.parent, node.row
        self.beginRemoveRows(self.index_for(p), row, row)
        del p.children[row]
        for i in range(row, len(p.children)):
            p.children[i].row = i
        a = p
        while a is not None:
            a.size -= node.size
            a.count -= node.count + 1
            a = a.parent
        self.endRemoveRows()
        a = p
        while a is not None:
            self.dataChanged.emit(self.index_for(a), self.index_for(a, self.MODIFIED))
            a = a.parent


class LargestFilesModel(QAbstractTableModel):
    """A flat list of the biggest files anywhere below the scanned root."""
    NAME, SIZE, SHARE, DIRECTORY, MODIFIED = range(5)
    HEADERS = ["Name", "Size", "% of Total", "Directory", "Modified"]

    def __init__(self, parent=None):
        super().__init__(parent)
        self.root = None
        self.files = []
        self.file_icon = QFileIconProvider().icon(QFileIconProvider.File)

    def populate(self, root, limit):
        self.beginResetModel()
        self.root = root
        self.files = heapq.nlargest(limit, self._iter_files(root), key=lambda n: n.size) if root else []
        self.endResetModel()

    @staticmethod
    def _iter_files(root):
        stack = [root]
        while stack:
            for c in stack.pop().children:
                if c.children is None:
                    yield c
                else:
                    stack.append(c)

    def node(self, index):
        return self.files[index.row()] if index.isValid() else None

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.files)

    def columnCount(self, parent=QModelIndex()):
        return len(self.HEADERS)

    def headerData(self, section, orientation, role=Qt.DisplayRole):
        if role != Qt.DisplayRole:
            return None
        return self.HEADERS[section] if orientation == Qt.Horizontal else section + 1

    def data(self, index, role=Qt.DisplayRole):
        if not index.isValid():
            return None
        n, col = self.files[index.row()], index.column()
        total = self.root.size or 1
        if role == Qt.DisplayRole:
            if col == self.NAME:
                return n.label()
            if col == self.SIZE:
                return human_size(n.size)
            if col == self.SHARE:
                return f"{n.size / total * 100:.2f} %"
            if col == self.DIRECTORY:
                return safe(n.parent.path())
            if col == self.MODIFIED:
                return fmt_time(n.mtime)
        elif role == SORT_ROLE:
            return (n.name.lower(), n.size, n.size, safe(n.parent.path()).lower(), n.mtime)[col]
        elif role == Qt.DecorationRole and col == self.NAME:
            return self.file_icon
        elif role == Qt.TextAlignmentRole and col in (self.SIZE, self.SHARE):
            return _RIGHT_ALIGN
        elif role == Qt.ToolTipRole:
            return safe(n.path())
        return None


class FilesProxy(QSortFilterProxyModel):
    """Sorts by raw values and filters on file name or directory."""

    text = ""

    def set_text(self, text):
        self.text = text.lower()
        self.invalidateFilter()

    def filterAcceptsRow(self, row, parent):
        text = self.text
        if not text:
            return True
        n = self.sourceModel().files[row]
        return text in n.name.lower() or text in safe(n.parent.path()).lower()


class LargestFilesPage(QWidget):
    summaryChanged = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.model = LargestFilesModel(self)
        self.proxy = FilesProxy(self)
        self.proxy.setSourceModel(self.model)
        self.proxy.setSortRole(SORT_ROLE)
        self.root = None

        self.limit = QSpinBox()
        self.limit.setRange(10, 100000)
        self.limit.setSingleStep(100)
        self.limit.setValue(100)
        self.limit.setKeyboardTracking(False)
        self.limit.valueChanged.connect(lambda: self.refresh())
        self.filter = QLineEdit()
        self.filter.setPlaceholderText("Filter by name or directory…")
        self.filter.setClearButtonEnabled(True)
        self.filter.textChanged.connect(self.proxy.set_text)
        self.summary = ""

        bar = QWidget()
        bar.setObjectName("filterBar")
        top = QHBoxLayout(bar)
        top.setContentsMargins(8, 4, 8, 6)
        top.addWidget(QLabel("Show the"))
        top.addWidget(self.limit)
        top.addWidget(QLabel("largest files"))
        top.addSpacing(12)
        top.addWidget(self.filter, 1)

        self.view = QTreeView()
        self.view.setFrameShape(QFrame.NoFrame)
        self.view.setRootIsDecorated(False)
        self.view.setUniformRowHeights(True)
        self.view.setAlternatingRowColors(True)
        self.view.setSortingEnabled(True)
        self.view.setTextElideMode(Qt.ElideMiddle)
        self.view.setContextMenuPolicy(Qt.CustomContextMenu)
        self.view.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.view.setModel(self.proxy)
        self.view.selectionModel().selectionChanged.connect(self.update_summary)
        cfg = settings()
        setup_header(self.view,
                     ((LargestFilesModel.NAME, 240), (LargestFilesModel.SIZE, 90),
                      (LargestFilesModel.SHARE, 90), (LargestFilesModel.DIRECTORY, 320),
                      (LargestFilesModel.MODIFIED, 145)),
                     (LargestFilesModel.SIZE, Qt.DescendingOrder),
                     cfg.value("largest/header"))
        self.limit.blockSignals(True)
        self.limit.setValue(int(cfg.value("largest/limit", 100)))
        self.limit.blockSignals(False)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        lay.addWidget(bar)
        lay.addWidget(self.view)

    def set_root(self, root):
        self.root = root
        self.refresh()

    def refresh(self):
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            self.model.populate(self.root, self.limit.value())
        finally:
            QApplication.restoreOverrideCursor()
        self.update_summary()

    def update_summary(self, *_):
        total = sum(n.size for n in self.model.files)
        share = total / self.root.size * 100 if self.root and self.root.size else 0
        text = f"{len(self.model.files):,} files · {human_size(total)} ({share:.1f}% of total)"
        sel = self.selected_nodes()
        if sel:
            text = f"{len(sel):,} selected ({human_size(sum(n.size for n in sel))}) · " + text
        self.summary = text
        self.summaryChanged.emit(text)

    def save_settings(self, cfg):
        cfg.setValue("largest/header", self.view.header().saveState())
        cfg.setValue("largest/limit", self.limit.value())

    def selected_nodes(self):
        rows = self.view.selectionModel().selectedRows(0)
        return [self.model.node(self.proxy.mapToSource(i)) for i in rows]


class UsageDelegate(QStyledItemDelegate):
    """Draws the share of the parent's size as a bar."""

    def paint(self, painter, option, index):
        frac = index.data(FRACTION_ROLE) or 0.0
        widget = option.widget
        style = widget.style() if widget else QApplication.style()
        style.drawPrimitive(QStyle.PE_PanelItemViewItem, option, painter, widget)

        pal = option.palette
        selected = option.state & QStyle.State_Selected
        r = QRectF(option.rect).adjusted(6, 6, -62, -6)
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setPen(Qt.NoPen)
        painter.setBrush(pal.color(QPalette.Midlight if not selected else QPalette.Mid))
        painter.drawRoundedRect(r, 3, 3)
        if frac > 0:
            fill = QRectF(r)
            fill.setWidth(max(2.0, r.width() * frac))
            painter.setBrush(pal.color(QPalette.Highlight) if not selected
                             else pal.color(QPalette.HighlightedText))
            painter.drawRoundedRect(fill, 3, 3)
        painter.setPen(pal.color(QPalette.HighlightedText if selected else QPalette.Text))
        text_rect = QRectF(r.right() + 2, option.rect.top(), 56, option.rect.height())
        painter.drawText(text_rect, Qt.AlignRight | Qt.AlignVCenter, f"{frac * 100:.1f}%")
        painter.restore()

    def sizeHint(self, option, index):
        return QSize(160, super().sizeHint(option, index).height())


# ----------------------------------------------------------------- dialogs

class ScanningDialog(QDialog):
    """Floating progress window shown while a scan runs."""
    cancelRequested = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Scanning")
        self.setWindowModality(Qt.WindowModal)
        self.setMinimumWidth(460)
        self.title = QLabel()
        self.stats = QLabel()
        self.current = QLabel()
        self.current.setStyleSheet("color: palette(mid);")
        bar = QProgressBar()
        bar.setRange(0, 0)
        # Only appear if the scan is not over almost at once: showing and
        # hiding a window within a few milliseconds can leave it stuck on
        # screen, because the window manager has not mapped it yet.
        self.show_timer = QTimer(self)
        self.show_timer.setSingleShot(True)
        self.show_timer.setInterval(300)
        self.show_timer.timeout.connect(self.show)
        self.cancel_btn = QPushButton("Cancel")
        self.cancel_btn.clicked.connect(self.reject)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(18, 16, 18, 14)
        lay.addWidget(self.title)
        lay.addWidget(bar)
        lay.addWidget(self.stats)
        lay.addWidget(self.current)
        lay.addWidget(self.cancel_btn, 0, Qt.AlignRight)

    def start(self, path):
        self.title.setText(f"<b>Scanning {safe(path)}…</b>")
        self.stats.setText("Starting…")
        self.current.setText("")
        self.cancel_btn.setEnabled(True)
        self.show_timer.start()

    def update_progress(self, items, total, current):
        self.stats.setText(f"{items:,} items — {human_size(total)}")
        fm = self.current.fontMetrics()
        self.current.setText(fm.elidedText(safe(current), Qt.ElideMiddle, max(200, self.width() - 40)))

    def reject(self):
        # Esc, the close button and Cancel all stop the scan; the dialog
        # closes once the scanner thread has actually stopped.
        self.stats.setText("Cancelling…")
        self.cancel_btn.setEnabled(False)
        self.cancelRequested.emit()

    def finish(self):
        self.show_timer.stop()
        self.hide()


class ConfirmDeleteDialog(QDialog):
    """Permanent deletion needs the user to type the word "delete"."""
    WORD = "delete"

    def __init__(self, nodes, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Delete Permanently")
        self.setMinimumWidth(480)
        total = sum(n.size for n in nodes)
        what = f"“{nodes[0].label()}”" if len(nodes) == 1 else f"these {len(nodes):,} items"
        icon_label = QLabel()
        icon_label.setPixmap(icon("dialog-warning").pixmap(40, 40))
        msg = QLabel(f"<b>Permanently delete {what} ({human_size(total)})?</b><br>"
                     "They will <b>not</b> go to the trash and cannot be recovered.")
        msg.setWordWrap(True)
        listing = QListWidget()
        listing.setTextElideMode(Qt.ElideMiddle)
        listing.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        for n in nodes[:200]:
            QListWidgetItem(f"{safe(n.path())}  —  {human_size(n.size)}", listing)
        if len(nodes) > 200:
            QListWidgetItem(f"… and {len(nodes) - 200:,} more", listing)
        listing.setMaximumHeight(140 if len(nodes) > 1 else 40)
        self.entry = QLineEdit()
        self.entry.setPlaceholderText(self.WORD)
        self.buttons = QDialogButtonBox(QDialogButtonBox.Cancel)
        self.delete_btn = self.buttons.addButton("Delete", QDialogButtonBox.DestructiveRole)
        self.delete_btn.setEnabled(False)
        self.delete_btn.setStyleSheet("QPushButton:enabled { color: white; background: #c01c28; }")
        self.buttons.rejected.connect(self.reject)
        self.delete_btn.clicked.connect(self.accept)
        self.entry.textChanged.connect(
            lambda t: self.delete_btn.setEnabled(t.strip() == self.WORD))
        self.entry.returnPressed.connect(
            lambda: self.delete_btn.isEnabled() and self.accept())

        top = QHBoxLayout()
        top.addWidget(icon_label, 0, Qt.AlignTop)
        top.addWidget(msg, 1)
        lay = QVBoxLayout(self)
        lay.addLayout(top)
        lay.addWidget(listing)
        lay.addWidget(QLabel(f"Type <b>{self.WORD}</b> to confirm:"))
        lay.addWidget(self.entry)
        lay.addWidget(self.buttons)
        self.entry.setFocus()


class AboutDialog(QDialog):
    def __init__(self, parent=None):
        from . import __copyright__, __version__, desktop
        super().__init__(parent)
        self.setWindowTitle("About Sequoia")

        logo = QLabel()
        logo.setPixmap(QIcon(desktop.data_path("sequoia.svg")).pixmap(112, 112))
        logo.setAlignment(Qt.AlignCenter)
        title = QLabel(f"<h2 style='margin-bottom:0'>Sequoia</h2>Version {__version__}")
        title.setAlignment(Qt.AlignCenter)
        about = QLabel("A disk usage analyzer: see what takes up space on your drives, "
                       "folder by folder, and find the biggest files.")
        about.setWordWrap(True)
        about.setAlignment(Qt.AlignCenter)
        muted = self.palette().color(QPalette.Disabled, QPalette.WindowText).name()

        def row(label, value):
            return (f"<tr><td style='color:{muted}; padding:2px 14px 2px 0' align='right'>"
                    f"{label}</td><td style='padding:2px 0'>{value}</td></tr>")
        info = QLabel(
            "<table cellspacing='0' align='center'>"
            + row("Authors", "Danilo Tardioli &amp; Claude AI")
            + row("Email", "<a href='mailto:dantard@unizar.es'>dantard@unizar.es</a>")
            + row("Website", "<a href='https://github.com/dantard/sequoia'>"
                             "github.com/dantard/sequoia</a>")
            + row("License", "GNU GPL v3 or later")
            + row("Built with", f"{qtpy.API_NAME} · Qt {qtpy.QT_VERSION}")
            + "</table>")
        info.setAlignment(Qt.AlignCenter)
        info.setOpenExternalLinks(True)
        info.setTextInteractionFlags(Qt.TextBrowserInteraction)
        notice = QLabel(
            f"<p style='color:{muted}'>Copyright © 2026 Danilo Tardioli</p>"
            "<p>This program comes with <b>ABSOLUTELY NO WARRANTY</b>. "
            "This is free software, and you are welcome to redistribute it under "
            "the terms of the GNU General Public License, version 3 or (at your "
            "option) any later version.</p>"
            "<p><a href='https://www.gnu.org/licenses/gpl-3.0.html'>"
            "https://www.gnu.org/licenses/gpl-3.0.html</a></p>")
        notice.setWordWrap(True)
        notice.setAlignment(Qt.AlignCenter)
        notice.setOpenExternalLinks(True)
        notice.setTextInteractionFlags(Qt.TextBrowserInteraction)

        buttons = QDialogButtonBox(QDialogButtonBox.Close)
        license_btn = buttons.addButton("License", QDialogButtonBox.HelpRole)
        license_btn.clicked.connect(self.show_license)
        buttons.rejected.connect(self.reject)

        lay = QVBoxLayout(self)
        lay.setSizeConstraint(QLayout.SetFixedSize)   # fit the wrapped text exactly
        lay.setContentsMargins(24, 20, 24, 14)
        for w in (logo, title, about, info, notice):
            w.setFixedWidth(400)
            lay.addWidget(w)
        lay.addSpacing(6)
        lay.addWidget(buttons)

    def show_license(self):
        from . import desktop
        try:
            with open(desktop.data_path("LICENSE"), encoding="utf-8") as f:
                text = f.read()
        except OSError:
            text = ("The license text is missing from this installation.\n"
                    "See https://www.gnu.org/licenses/gpl-3.0.txt")
        dlg = QDialog(self)
        dlg.setWindowTitle("GNU General Public License, version 3")
        dlg.resize(640, 560)
        view = QPlainTextEdit(text)
        view.setReadOnly(True)
        font = view.font()
        font.setFamily("monospace")
        font.setStyleHint(font.Monospace)
        view.setFont(font)
        buttons = QDialogButtonBox(QDialogButtonBox.Close)
        buttons.rejected.connect(dlg.reject)
        lay = QVBoxLayout(dlg)
        lay.addWidget(view)
        lay.addWidget(buttons)
        dlg.exec_()


# ------------------------------------------------------------- main window

class MainWindow(QMainWindow):
    def __init__(self, initial_path=None):
        super().__init__()
        self.setWindowTitle("Sequoia")
        self.scanner = None
        self.model = None
        self.scan_path = None
        self.scan_started = 0.0
        self.scan_finished_at = None
        self.error_count = 0
        cfg = settings()
        self.tree_state = cfg.value("tree/header")
        self.current_view = cfg.value("window/view", "tree")

        self.scanning = ScanningDialog(self)
        self.scanning.cancelRequested.connect(self.cancel_scan)

        # folder tree
        self.tree = QTreeView()
        self.tree.setFrameShape(QFrame.NoFrame)
        self.tree.setUniformRowHeights(True)
        self.tree.setAlternatingRowColors(True)
        self.tree.setSortingEnabled(True)
        self.tree.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.tree.setItemDelegateForColumn(DiskModel.USAGE, UsageDelegate(self.tree))
        self.tree.setContextMenuPolicy(Qt.CustomContextMenu)
        self.tree.customContextMenuRequested.connect(self.tree_context_menu)
        self.tree.doubleClicked.connect(self.toggle_or_open)

        # largest files
        self.largest = LargestFilesPage()
        self.largest.summaryChanged.connect(lambda _t: self.update_status())
        self.largest.view.customContextMenuRequested.connect(self.files_context_menu)
        self.largest.view.doubleClicked.connect(
            lambda idx: self.open_path(self.largest.model.node(self.largest.proxy.mapToSource(idx)).path()))
        self._largest_stale = True

        for view in (self.tree, self.largest.view):
            for keys, permanent in ((QKeySequence.Delete, False), (QKeySequence("Shift+Delete"), True)):
                act = QAction(view)
                act.setShortcut(keys)
                act.setShortcutContext(Qt.WidgetShortcut)
                act.triggered.connect(lambda _=False, v=view, p=permanent: self._shortcut_remove(v, p))
                view.addAction(act)

        # welcome screen, shown until something is scanned
        self.empty = QWidget()
        logo = QLabel()
        logo.setPixmap(QIcon(desktop.data_path("sequoia.svg")).pixmap(128, 128))
        title = QLabel("Select a location to analyze")
        title.setObjectName("emptyTitle")
        hint = QLabel("Pick a drive or one of its folders on the left, or choose any folder.")
        hint.setObjectName("emptyHint")
        pick = QPushButton(icon("folder-open"), "Scan Folder…")
        pick.clicked.connect(self.choose_folder)
        el = QVBoxLayout(self.empty)
        el.addStretch(1)
        for w in (logo, title, hint):
            w.setAlignment(Qt.AlignCenter)
            el.addWidget(w)
        el.addSpacing(10)
        el.addWidget(pick, 0, Qt.AlignCenter)
        el.addStretch(2)

        self.views = QStackedWidget()
        for w in (self.empty, self.tree, self.largest):
            self.views.addWidget(w)

        # pane: header (up + breadcrumbs), views, status line
        header = self.pane_header = QWidget()
        header.setObjectName("paneHeader")
        hl = QHBoxLayout(header)
        hl.setContentsMargins(4, 4, 4, 4)
        hl.setSpacing(2)
        self.btn_up = QToolButton()
        self.btn_up.setAutoRaise(True)
        self.btn_up.setIcon(icon("go-up-symbolic", "go-up"))
        self.btn_up.setToolTip("Parent folder (Alt+Up)")
        self.btn_up.clicked.connect(self.go_up)
        self.pathbar = PathBar()
        self.pathbar.selected.connect(self.select_path)
        self.pathbar.scanRequested.connect(self.start_scan)
        hl.addWidget(self.btn_up)
        hl.addWidget(self.pathbar, 1)

        self.status = QLabel()
        self.status.setObjectName("paneStatus")
        self.status.setContentsMargins(8, 2, 8, 3)
        self._flash_timer = QTimer(self)
        self._flash_timer.setSingleShot(True)
        self._flash_timer.timeout.connect(self.update_status)

        self.pane = QFrame()
        self.pane.setObjectName("pane")
        pl = QVBoxLayout(self.pane)
        pl.setContentsMargins(1, 1, 1, 1)
        pl.setSpacing(0)
        pl.addWidget(header)
        pl.addWidget(self.views, 1)
        pl.addWidget(self.status)

        self.sidebar = Sidebar()
        self.sidebar.scanRequested.connect(self.start_scan)
        self.split = QSplitter(Qt.Horizontal)
        self.split.setChildrenCollapsible(False)
        self.split.addWidget(self.sidebar)
        self.split.addWidget(self.pane)
        self.split.setStretchFactor(1, 1)
        self.split.setSizes([210, 900])

        central = QWidget()
        cl = QVBoxLayout(central)
        cl.setContentsMargins(4, 0, 4, 4)
        cl.addWidget(self.split)
        self.setCentralWidget(central)
        self.setStyleSheet(STYLE)

        self._build_actions()
        self._build_menus()
        self._build_toolbar()

        geometry = cfg.value("window/geometry")
        if geometry is not None:
            self.restoreGeometry(geometry)
        else:
            self.resize(1150, 720)
        split = cfg.value("window/split")
        if split is not None:
            self.split.restoreState(split)
        # isVisible() is False until the window is shown, so use the setting itself
        show_sidebar = cfg.value("window/sidebar", True, bool)
        self.act_sidebar.setChecked(show_sidebar)
        self.sidebar.setVisible(show_sidebar)
        self.show_view()
        if initial_path:
            # Wait until the main window is on screen before scanning.
            QTimer.singleShot(0, lambda: self.start_scan(initial_path))

    # ------------------------------------------------------------ chrome
    def _action(self, text, icon_=None, shortcut=None, slot=None, checkable=False):
        a = QAction(text, self)
        if icon_ is not None:
            a.setIcon(icon_)
        if shortcut:
            a.setShortcuts(shortcut if isinstance(shortcut, list) else [shortcut])
        if slot:
            a.triggered.connect(slot)
        a.setCheckable(checkable)
        self.addAction(a)
        return a

    def _build_actions(self):
        self.act_sidebar = self._action("Show &Sidebar", icon("sidebar-show-symbolic", "view-sidetree",
                                                               "view-left-pane"),
                                        QKeySequence("F9"), checkable=True)
        self.act_sidebar.toggled.connect(self.sidebar.setVisible)
        self.act_open = self._action("&Scan Folder…", icon("document-open-symbolic", "folder-open"),
                                     QKeySequence.Open, self.choose_folder)
        self.act_rescan = self._action("&Rescan", icon("view-refresh-symbolic", "view-refresh"),
                                       [QKeySequence.Refresh, QKeySequence("Ctrl+R")],
                                       lambda: self.scan_path and self.start_scan(self.scan_path))
        self.act_view_tree = self._action("&Folders", icon("format-indent-more-symbolic", "view-list-symbolic",
                                                           "folder"),
                                          QKeySequence("Ctrl+1"), lambda: self.show_view("tree"), True)
        self.act_view_files = self._action("&Largest Files",
                                           icon("view-sort-descending-symbolic", "view-list-symbolic",
                                                "text-x-generic"),
                                           QKeySequence("Ctrl+2"), lambda: self.show_view("files"), True)
        group = QActionGroup(self)
        group.addAction(self.act_view_tree)
        group.addAction(self.act_view_files)
        self.act_up = self._action("&Parent Folder", icon("go-up-symbolic", "go-up"),
                                   QKeySequence("Alt+Up"), self.go_up)
        self.act_expand = self._action("&Expand All", chevron_icon(True), QKeySequence("Ctrl+E"),
                                       lambda: self.tree.expandToDepth(2))
        self.act_collapse = self._action("&Collapse All", chevron_icon(False),
                                         QKeySequence("Ctrl+Shift+E"), self.collapse)
        self.act_about = self._action("&About Sequoia", icon("help-about-symbolic", "help-about"),
                                      QKeySequence.HelpContents, lambda: AboutDialog(self).exec_())
        self.act_quit = self._action("&Quit", icon("application-exit"), QKeySequence.Quit, self.close)

    def _build_menus(self):
        mb = self.menuBar()
        m = mb.addMenu("&File")
        for a in (self.act_open, self.act_rescan, None, self.act_quit):
            m.addAction(a) if a else m.addSeparator()
        m = mb.addMenu("&View")
        for a in (self.act_sidebar, None, self.act_view_tree, self.act_view_files, None,
                  self.act_up, self.act_expand, self.act_collapse):
            m.addAction(a) if a else m.addSeparator()
        m = mb.addMenu("&Help")
        m.addAction(self.act_about)

    def _build_toolbar(self):
        tb = self.addToolBar("Main")
        tb.setObjectName("mainToolbar")
        tb.setMovable(False)
        tb.setIconSize(QSize(22, 22))
        tb.setToolButtonStyle(Qt.ToolButtonIconOnly)
        for a in (self.act_sidebar, None, self.act_open, self.act_rescan, None,
                  self.act_view_tree, self.act_view_files, None, self.act_expand, self.act_collapse):
            tb.addAction(a) if a else tb.addSeparator()
        spacer = QWidget()
        spacer.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        tb.addWidget(spacer)
        tb.addAction(self.act_about)

    # ------------------------------------------------------------ views
    def show_view(self, which=None):
        if which:
            self.current_view = which
        self.pane_header.setVisible(self.model is not None)
        if self.model is None:
            self.views.setCurrentWidget(self.empty)
        elif self.current_view == "files":
            if self._largest_stale:
                self.largest.set_root(self.model.root)
                self._largest_stale = False
            self.views.setCurrentWidget(self.largest)
            self.largest.view.setFocus()
        else:
            self.views.setCurrentWidget(self.tree)
            self.tree.setFocus()
        (self.act_view_files if self.current_view == "files" else self.act_view_tree).setChecked(True)
        self.update_pathbar()
        self.update_status()
        self.update_actions()

    def update_actions(self):
        has = self.model is not None
        scanning = self.scanner is not None
        on_tree = has and self.views.currentWidget() is self.tree
        self.act_rescan.setEnabled(bool(self.scan_path) and not scanning)
        self.act_open.setEnabled(not scanning)
        for a in (self.act_view_tree, self.act_view_files):
            a.setEnabled(has and not scanning)
        self.act_expand.setEnabled(on_tree)
        self.act_collapse.setEnabled(on_tree)
        folder = self.current_folder()
        can_up = on_tree and folder is not None and folder.parent is not None
        self.act_up.setEnabled(can_up)
        self.btn_up.setEnabled(can_up)

    def current_folder(self):
        """The folder the user is looking at: the selected one in the tree, else the root."""
        if self.model is None:
            return None
        if self.views.currentWidget() is self.tree:
            idx = self.tree.currentIndex()
            if idx.isValid():
                node = idx.internalPointer()
                return node if node.is_dir else node.parent
        return self.model.root

    def update_pathbar(self):
        folder = self.current_folder()
        if folder is None:
            self.pathbar.clear()
        else:
            self.pathbar.set_path(folder.path(), self.model.root.name)

    def select_node(self, node):
        self.show_view("tree")
        index = self.model.index_for(node)
        self.tree.scrollTo(index, QTreeView.PositionAtCenter)
        self.tree.setCurrentIndex(index)
        self.tree.expand(index)

    def select_path(self, path):
        """Select a folder (given by path) of the current scan in the tree."""
        if self.model is None:
            return
        node = self.model.root
        rel = os.path.relpath(path, node.name)
        if rel != ".":
            for part in rel.split(os.sep):
                node = next((c for c in node.children or () if c.name == part), None)
                if node is None:
                    return
        self.select_node(node)

    def go_up(self):
        folder = self.current_folder()
        if folder is not None and folder.parent is not None:
            self.select_node(folder.parent)

    def _tree_current_changed(self, *_):
        self.update_pathbar()
        self.update_actions()

    # ------------------------------------------------------------ status line
    def update_status(self):
        if self._flash_timer.isActive():
            return
        if self.model is None:
            self.status.setText("")
            return
        root = self.model.root
        if self.views.currentWidget() is self.largest:
            parts = [self.largest.summary]
        else:
            parts = [f"{human_size(root.size)}", f"{root.count:,} items"]
            sel = top_level_nodes([i.internalPointer() for i in self.tree.selectionModel().selectedRows(0)])
            if sel and not (len(sel) == 1 and sel[0] is root):
                parts.insert(0, f"{len(sel):,} selected ({human_size(sum(n.size for n in sel))})")
        try:
            parts.append(f"{human_size(shutil.disk_usage(root.name).free)} free")
        except OSError:
            pass
        if self.error_count:
            parts.append(f"{self.error_count:,} folders could not be read")
        if self.scan_finished_at:
            parts.append(f"scanned {self.scan_finished_at:%H:%M}")
        self.status.setText(" · ".join(p for p in parts if p))

    def flash(self, msg, ms=5000):
        """Show a message in the status line for a while."""
        self.status.setText(msg)
        self._flash_timer.start(ms)

    def choose_folder(self):
        path = QFileDialog.getExistingDirectory(self, "Select Folder to Scan",
                                                self.scan_path or os.path.expanduser("~"))
        if path:
            self.start_scan(path)

    # ------------------------------------------------------------ scanning
    def start_scan(self, path):
        if self.scanner:
            return
        self.scan_path = os.path.abspath(os.path.expanduser(path))
        self.scanner = Scanner(self.scan_path)
        self.scanner.progress.connect(self.scanning.update_progress)
        self.scanner.done.connect(self.scan_done)
        self.scanner.failed.connect(self.scan_failed)
        self.scanning.start(self.scan_path)
        self.centralWidget().setEnabled(False)   # no clicks behind the (delayed) dialog
        self.scan_started = time.monotonic()
        self._flash_timer.stop()
        self.status.setText(f"Scanning {safe(self.scan_path)}…")
        self.scanner.start()
        self.update_actions()

    def cancel_scan(self):
        if self.scanner:
            self.scanner.cancel()

    def _finish_scanner(self):
        self.scanner.wait()
        self.scanner.deleteLater()
        self.scanner = None
        self.scanning.finish()
        self.centralWidget().setEnabled(True)

    def scan_failed(self, msg):
        self._finish_scanner()
        QMessageBox.critical(self, "Scan Failed", msg)
        self.update_status()
        self.update_actions()

    def scan_done(self, root):
        self._finish_scanner()
        if root is None:
            self.update_actions()
            self.flash("Scan cancelled", 4000)
            return

        old = self.model
        if old:
            self.tree_state = self.tree.header().saveState()
        self.model = DiskModel(root, self)
        self.tree.setSortingEnabled(False)  # setup_header sorts once afterwards
        self.tree.setModel(self.model)
        if old:
            old.deleteLater()
        self.tree.selectionModel().currentChanged.connect(self._tree_current_changed)
        self.tree.selectionModel().selectionChanged.connect(lambda *_: self.update_status())
        setup_header(self.tree,
                     ((DiskModel.NAME, 360), (DiskModel.SIZE, 90), (DiskModel.USAGE, 180),
                      (DiskModel.CONTENTS, 110), (DiskModel.MODIFIED, 140)),
                     (DiskModel.SIZE, Qt.DescendingOrder),
                     self.tree_state)
        root_index = self.model.index_for(root)
        self.tree.expand(root_index)
        self.tree.setCurrentIndex(root_index)
        self._largest_stale = True
        self.scan_finished_at = datetime.datetime.now()
        self.error_count = sum(1 for _ in self._iter_errors(root))
        self.setWindowTitle(f"{safe(os.path.basename(root.name.rstrip(os.sep)) or root.name)} — Sequoia")
        self.sidebar.set_current(root.name)
        self.show_view()
        self.flash(f"Scanned {safe(root.name)}: {human_size(root.size)} in {root.count:,} items "
                   f"({time.monotonic() - self.scan_started:.1f} s)", 4000)

    @staticmethod
    def _iter_errors(root):
        stack = [root]
        while stack:
            n = stack.pop()
            if n.error:
                yield n
            stack.extend(c for c in n.children if c.children is not None)

    def show_in_tree(self, node):
        self.select_node(node)

    def collapse(self):
        self.tree.collapseAll()
        if self.model:
            self.tree.expand(self.model.index_for(self.model.root))

    def toggle_or_open(self, index):
        node = index.internalPointer()
        if not node.is_dir:
            self.open_path(node.path())

    def tree_context_menu(self, pos):
        if self.tree.indexAt(pos).isValid():
            nodes = [i.internalPointer() for i in self.tree.selectionModel().selectedRows(0)]
            self.context_menu(nodes, self.tree.viewport().mapToGlobal(pos))

    def files_context_menu(self, pos):
        if self.largest.view.indexAt(pos).isValid():
            self.context_menu(self.largest.selected_nodes(),
                              self.largest.view.viewport().mapToGlobal(pos), in_list=True)

    def context_menu(self, nodes, global_pos, in_list=False):
        if not nodes:
            return
        menu = QMenu(self)
        if len(nodes) == 1:
            node = nodes[0]
            path = node.path()
            menu.addAction(icon("document-open", "folder-open"), "Open",
                           lambda: self.open_path(path))
            if node.parent is not None:
                menu.addAction("Open Containing Folder",
                               lambda: self.open_path(os.path.dirname(path)))
            if in_list:
                menu.addAction(icon("go-jump"), "Show in Folder Tree",
                               lambda: self.show_in_tree(node))
            menu.addAction(icon("edit-copy"), "Copy Path",
                           lambda: QApplication.clipboard().setText(safe(path)))
            if node.is_dir and node.parent is not None:
                menu.addAction("Scan This Folder", lambda: self.start_scan(path))
        else:
            menu.addAction(icon("edit-copy"),
                           f"Copy {len(nodes)} Paths",
                           lambda: QApplication.clipboard().setText(
                               "\n".join(safe(n.path()) for n in nodes)))
        removable = top_level_nodes(nodes)
        if removable:
            menu.addSeparator()
            label = "Move to Trash" if len(removable) == 1 else f"Move {len(removable)} Items to Trash"
            menu.addAction(icon("user-trash"), label,
                           lambda: self.trash(removable))
            menu.addAction(icon("edit-delete"),
                           "Delete Permanently…", lambda: self.delete_permanently(removable))
        menu.exec_(global_pos)

    def open_path(self, path):
        QDesktopServices.openUrl(QUrl.fromLocalFile(path))

    def trash(self, nodes):
        total = sum(n.size for n in nodes)
        what = f"“{nodes[0].label()}”" if len(nodes) == 1 else f"{len(nodes)} items"
        answer = QMessageBox.question(self, "Move to Trash",
                                      f"Move {what} ({human_size(total)}) to the trash?")
        if answer == QMessageBox.Yes:
            self._remove_nodes(nodes, lambda p: [] if move_to_trash(p) else ["could not move to trash"],
                               "Move to Trash", "Moved {} item(s) to the trash")

    def delete_permanently(self, nodes):
        if ConfirmDeleteDialog(nodes, self).exec_() == QDialog.Accepted:
            self._remove_nodes(nodes, delete_path, "Delete Permanently",
                               "Permanently deleted {} item(s)")

    def _remove_nodes(self, nodes, action, title, done_msg):
        """Run action(path) -> list of errors on each node and update the views."""
        removed, failed = 0, []
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            for node in nodes:
                path = node.path()
                errors = action(path)
                if not errors or not os.path.lexists(path):
                    self.model.remove(node)
                    removed += 1
                else:
                    failed.append(f"{safe(path)}: {errors[0]}")
        finally:
            QApplication.restoreOverrideCursor()
        self.tree.viewport().update()
        self.error_count = sum(1 for _ in self._iter_errors(self.model.root))
        self.sidebar.refresh_usage()
        if self.views.currentWidget() is self.largest:
            self.largest.refresh()
        else:
            self._largest_stale = True
        if failed:
            QMessageBox.warning(self, title,
                                "Some items could not be removed (sizes shown may be out of "
                                "date until you rescan):\n\n" + "\n".join(failed[:20])
                                + ("\n…" if len(failed) > 20 else ""))
        if removed:
            self.update_status()
            self.flash(done_msg.format(removed))

    def _selected_in(self, view):
        if view is self.tree:
            return [i.internalPointer() for i in self.tree.selectionModel().selectedRows(0)]
        return self.largest.selected_nodes()

    def _shortcut_remove(self, view, permanent):
        if not self.model or self.scanner:
            return
        nodes = top_level_nodes(self._selected_in(view))
        if nodes:
            (self.delete_permanently if permanent else self.trash)(nodes)

    def closeEvent(self, event):
        cfg = settings()
        if self.model:
            self.tree_state = self.tree.header().saveState()
        if self.tree_state is not None:
            cfg.setValue("tree/header", self.tree_state)
        self.largest.save_settings(cfg)
        cfg.setValue("window/split", self.split.saveState())
        cfg.setValue("window/sidebar", self.act_sidebar.isChecked())
        cfg.setValue("window/view", self.current_view)
        cfg.setValue("window/geometry", self.saveGeometry())
        if self.scanner:
            self.scanner.cancel()
            self.scanner.wait()
        super().closeEvent(event)


def top_level_nodes(nodes):
    """Drop the scan root and anything inside another selected folder."""
    chosen = {id(n) for n in nodes if n.parent is not None}
    result = []
    for n in nodes:
        if n.parent is None:
            continue
        a = n.parent
        while a is not None and id(a) not in chosen:
            a = a.parent
        if a is None:
            result.append(n)
    return result


def delete_path(path):
    """Delete a file or a whole directory tree; return a list of error messages."""
    errors = []
    try:
        if os.path.isdir(path) and not os.path.islink(path):
            if sys.version_info >= (3, 12):
                shutil.rmtree(path, onexc=lambda fn, p, exc: errors.append(f"{safe(p)}: {exc}"))
            else:
                shutil.rmtree(path, onerror=lambda fn, p, ei: errors.append(f"{safe(p)}: {ei[1]}"))
        else:
            os.remove(path)
    except OSError as e:
        errors.append(str(e))
    return errors


def move_to_trash(path):
    if hasattr(QFile, "moveToTrash"):
        res = QFile.moveToTrash(path)
        ok = res[0] if isinstance(res, tuple) else bool(res)
        if ok:
            return True
    if shutil.which("gio"):
        return subprocess.run(["gio", "trash", path]).returncode == 0
    return False


def main(argv=None):
    from . import __version__, theme

    parser = argparse.ArgumentParser(prog="sequoia", description="Disk usage analyzer.")
    parser.add_argument("path", nargs="?", help="folder to scan right away")
    parser.add_argument("--install-desktop", action="store_true",
                        help="add Sequoia and its icon to your applications menu")
    parser.add_argument("--uninstall-desktop", action="store_true",
                        help="remove Sequoia from your applications menu")
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    argv = sys.argv if argv is None else argv
    args, qt_args = parser.parse_known_args(argv[1:])

    if args.install_desktop:
        desktop.install()
        return 0
    if args.uninstall_desktop:
        desktop.uninstall()
        return 0

    qt_argv = argv[:1] + qt_args
    if (qtpy.QT6 and os.environ.get("WAYLAND_DISPLAY")
            and not any(a.startswith("-platform") and not a.startswith("-platformtheme")
                        for a in qt_args)):
        # Native Wayland. As an argument it beats a QT_QPA_PLATFORM=xcb in the
        # environment without changing it for the apps Sequoia launches.
        qt_argv += ["-platform", "wayland;xcb"]
    if (qtpy.QT6 and "GNOME" in os.environ.get("XDG_CURRENT_DESKTOP", "")
            and os.environ.get("QT_QPA_PLATFORMTHEME", "gnome") == "gnome"
            and not any(a.startswith("-platformtheme") for a in qt_args)):
        # Qt's "gnome" theme reports a generic "Sans Serif 9" font, which the
        # Wayland title bar then uses; the GTK theme reports the real GNOME fonts.
        qt_argv += ["-platformtheme", "gtk3;gnome"]
    app = QApplication(qt_argv)
    from . import restore_environment
    restore_environment()
    app.setApplicationName("Sequoia")
    app.setDesktopFileName(desktop.APP_ID)
    app.setWindowIcon(QIcon.fromTheme(desktop.APP_ID, QIcon(desktop.data_path("sequoia.svg"))))
    theme.apply(app)
    win = MainWindow(args.path)
    win.show()
    return app.exec_()


if __name__ == "__main__":
    sys.exit(main())
