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
"""Sequoia — a disk usage analyzer in PyQt5, inspired by GNOME Baobab."""
import argparse
import datetime
import heapq
import os
import re
import shutil
import stat
import subprocess
import sys
import time

from PyQt5.QtCore import (QAbstractItemModel, QAbstractTableModel, QFile, QModelIndex,
                          QPointF, QRectF, QSettings, QSize, QSortFilterProxyModel, Qt, QThread, QUrl,
                          QTimer, pyqtSignal)
from PyQt5.QtGui import (QColor, QDesktopServices, QIcon, QKeySequence, QPainter, QPalette,
                         QPen, QPixmap, QPolygonF)
from PyQt5.QtWidgets import (QAbstractItemView, QAction, QApplication, QDialog, QDialogButtonBox, QFileDialog, QFileIconProvider,
                             QHBoxLayout, QHeaderView, QLabel, QLayout, QLineEdit, QListWidget,
                             QListWidgetItem, QMainWindow, QMenu, QMessageBox, QPlainTextEdit, QSizePolicy,
                             QProgressBar, QPushButton, QSpinBox, QStackedWidget, QStyle,
                             QStyledItemDelegate, QTabWidget, QTreeView, QVBoxLayout,
                             QWidget)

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


def chevron_icon(outward):
    """Two stacked chevrons: pointing apart (expand) or together (collapse)."""
    icon = QIcon()
    color = QApplication.palette().color(QPalette.WindowText)
    for size in (16, 22, 24, 32, 48, 64):
        pm = QPixmap(size, size)
        pm.fill(Qt.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(QPen(color, max(1.5, size / 11), Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        left, mid, right = size * 0.22, size * 0.5, size * 0.78
        if outward:
            rows = ((0.42, 0.16), (0.58, 0.84))     # (base y, tip y) as fractions
        else:
            rows = ((0.14, 0.40), (0.86, 0.60))
        for base, tip in rows:
            p.drawPolyline(QPolygonF([QPointF(left, size * base), QPointF(mid, size * tip),
                                      QPointF(right, size * base)]))
        p.end()
        icon.addPixmap(pm)
    return icon


def theme_icon(name, fallback):
    return QIcon.fromTheme(name, QApplication.style().standardIcon(fallback))


# -------------------------------------------------------------------- data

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
    progress = pyqtSignal(object, object, str)   # items, bytes, current dir
    done = pyqtSignal(object)                     # root Node, or None if cancelled
    failed = pyqtSignal(str)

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
        self.warn_icon = theme_icon("dialog-warning", QStyle.SP_MessageBoxWarning)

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
            return int(Qt.AlignRight | Qt.AlignVCenter)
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
            return int(Qt.AlignRight | Qt.AlignVCenter)
        elif role == Qt.ToolTipRole:
            return safe(n.path())
        return None


class FilesProxy(QSortFilterProxyModel):
    """Sorts by raw values and filters on file name or directory."""

    def filterAcceptsRow(self, row, parent):
        text = self.filterRegExp().pattern().lower()
        if not text:
            return True
        n = self.sourceModel().files[row]
        return text in n.name.lower() or text in safe(n.parent.path()).lower()


class LargestFilesPage(QWidget):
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
        self.filter.textChanged.connect(self.proxy.setFilterFixedString)
        self.summary = QLabel()

        top = QHBoxLayout()
        top.addWidget(QLabel("Show top"))
        top.addWidget(self.limit)
        top.addWidget(QLabel("files"))
        top.addSpacing(12)
        top.addWidget(self.filter, 1)
        top.setContentsMargins(6, 0, 6, 0)

        self.view = QTreeView()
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
                     ((LargestFilesModel.NAME, 260), (LargestFilesModel.SIZE, 90),
                      (LargestFilesModel.SHARE, 90), (LargestFilesModel.DIRECTORY, 380),
                      (LargestFilesModel.MODIFIED, 145)),
                     (LargestFilesModel.SIZE, Qt.DescendingOrder),
                     cfg.value("largest/header"))
        self.limit.blockSignals(True)
        self.limit.setValue(int(cfg.value("largest/limit", 100)))
        self.limit.blockSignals(False)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 6, 0, 0)
        lay.addLayout(top)
        lay.addWidget(self.view)
        self.summary.setContentsMargins(6, 0, 6, 4)
        lay.addWidget(self.summary)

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
        text = f"{len(self.model.files):,} files — {human_size(total)} ({share:.1f}% of total)"
        sel = self.selected_nodes()
        if sel:
            text += f"   ·   {len(sel):,} selected — {human_size(sum(n.size for n in sel))}"
        self.summary.setText(text)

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


# ------------------------------------------------------------------- pages

PSEUDO_FS = {
    "proc", "sysfs", "devtmpfs", "devpts", "tmpfs", "securityfs", "cgroup", "cgroup2",
    "pstore", "efivarfs", "bpf", "autofs", "mqueue", "hugetlbfs", "debugfs", "tracefs",
    "fusectl", "configfs", "ramfs", "binfmt_misc", "squashfs", "overlay", "nsfs",
    "rpc_pipefs", "fuse.gvfsd-fuse", "fuse.portal", "fuse.snapfuse",
}


def list_mounts():
    if not os.path.exists("/proc/mounts"):
        return ["/"]
    result, seen = [], set()
    with open("/proc/mounts") as f:
        for line in f:
            dev, mnt, fstype = line.split()[:3]
            mnt = re.sub(r"\\([0-7]{3})", lambda m: chr(int(m.group(1), 8)), mnt)
            if fstype in PSEUDO_FS or dev in seen:
                continue
            if mnt.startswith(("/proc", "/sys", "/dev", "/snap", "/boot/efi")) or \
                    (mnt.startswith("/run") and not mnt.startswith("/run/media")):
                continue
            seen.add(dev)
            result.append(mnt)
    return result


class LocationsPage(QWidget):
    scanRequested = pyqtSignal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        title = QLabel("<h2>Locations</h2>Select a location to analyze its disk usage.")
        self.list = QListWidget()
        self.list.setSpacing(2)
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.list.itemActivated.connect(lambda it: self.scanRequested.emit(it.data(Qt.UserRole)))
        self.list.itemClicked.connect(lambda it: self.scanRequested.emit(it.data(Qt.UserRole)))
        lay = QVBoxLayout(self)
        lay.setContentsMargins(24, 16, 24, 24)
        lay.addWidget(title)
        lay.addWidget(self.list)
        self.refresh()

    def refresh(self):
        self.list.clear()
        home = os.path.expanduser("~")
        entries = [("Home Folder", home, "user-home", QStyle.SP_DirHomeIcon)]
        for mnt in list_mounts():
            name = "Computer" if mnt == "/" else os.path.basename(mnt) or mnt
            entries.append((name, mnt, "drive-harddisk", QStyle.SP_DriveHDIcon))
        for name, path, icon, fallback in entries:
            try:
                du = shutil.disk_usage(path)
            except OSError:
                continue
            if du.total == 0:
                continue
            self._add(name, path, theme_icon(icon, fallback), du)

    def _add(self, name, path, icon, du):
        w = QWidget()
        icon_lbl = QLabel()
        icon_lbl.setPixmap(icon.pixmap(40, 40))
        text = QLabel(f"<b>{safe(name)}</b><br><small>{safe(path)} — "
                      f"{human_size(du.used)} of {human_size(du.total)} used, "
                      f"{human_size(du.free)} free</small>")
        text.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)  # never push the bar off-screen
        bar = QProgressBar()
        bar.setRange(0, 1000)
        bar.setValue(int(du.used / du.total * 1000))
        bar.setTextVisible(False)
        bar.setFixedWidth(160)
        bar.setFixedHeight(10)
        row = QHBoxLayout(w)
        row.setContentsMargins(8, 6, 8, 6)
        row.addWidget(icon_lbl)
        row.addWidget(text, 1)
        row.addWidget(bar)
        item = QListWidgetItem()
        item.setData(Qt.UserRole, path)
        item.setSizeHint(QSize(0, w.sizeHint().height()))
        self.list.addItem(item)
        self.list.setItemWidget(item, w)


class ScanningDialog(QDialog):
    """Floating progress window shown while a scan runs."""
    cancelRequested = pyqtSignal()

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
        icon = QLabel()
        icon.setPixmap(theme_icon("dialog-warning", QStyle.SP_MessageBoxWarning).pixmap(40, 40))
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
        top.addWidget(icon, 0, Qt.AlignTop)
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

        icon = QLabel()
        icon.setPixmap(QIcon(desktop.data_path("sequoia.svg")).pixmap(112, 112))
        icon.setAlignment(Qt.AlignCenter)
        title = QLabel(f"<h2 style='margin-bottom:0'>Sequoia</h2>Version {__version__}")
        title.setAlignment(Qt.AlignCenter)
        about = QLabel("A disk usage analyzer: see what takes up space on your drives, "
                       "folder by folder, and find the biggest files.")
        about.setWordWrap(True)
        about.setAlignment(Qt.AlignCenter)
        notice = QLabel(
            f"<p>{__copyright__}</p>"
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
        for w in (icon, title, about, notice):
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
        self.setWindowTitle("Sequoia — Disk Usage Analyzer")
        self.resize(1000, 680)
        self.scanner = None
        self.model = None
        self.scan_path = None
        self.scan_started = 0.0
        self.scan_finished_at = None
        cfg = settings()
        self.tree_state = cfg.value("tree/header")
        geometry = cfg.value("window/geometry")

        # pages
        self.locations = LocationsPage()
        self.locations.scanRequested.connect(self.start_scan)
        self.scanning = ScanningDialog(self)
        self.scanning.cancelRequested.connect(self.cancel_scan)
        self.tree = QTreeView()
        self.tree.setUniformRowHeights(True)
        self.tree.setAlternatingRowColors(True)
        self.tree.setSortingEnabled(True)
        self.tree.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.tree.setItemDelegateForColumn(DiskModel.USAGE, UsageDelegate(self.tree))
        self.tree.setContextMenuPolicy(Qt.CustomContextMenu)
        self.tree.customContextMenuRequested.connect(self.tree_context_menu)
        self.tree.doubleClicked.connect(self.toggle_or_open)

        self.largest = LargestFilesPage()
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

        self.results = QTabWidget()
        self.results.setDocumentMode(True)
        self.results.addTab(self.tree, theme_icon("folder", QStyle.SP_DirIcon), "Folders")
        self.results.addTab(self.largest, theme_icon("text-x-generic", QStyle.SP_FileIcon), "Largest Files")
        self.results.currentChanged.connect(self.tab_changed)

        # header showing the analyzed directory
        self.header_icon = QLabel()
        self.header_icon.setPixmap(theme_icon("folder", QStyle.SP_DirIcon).pixmap(36, 36))
        self.header_path = QLabel()
        self.header_path.setTextInteractionFlags(Qt.TextSelectableByMouse)
        font = self.header_path.font()
        font.setPointSizeF(font.pointSizeF() * 1.25)
        font.setBold(True)
        self.header_path.setFont(font)
        self.header_info = QLabel()
        self.header_info.setStyleSheet("color: palette(dark);")
        text_col = QVBoxLayout()
        text_col.setSpacing(1)
        text_col.addWidget(self.header_path)
        text_col.addWidget(self.header_info)
        header = QHBoxLayout()
        header.setContentsMargins(10, 8, 10, 6)
        header.addWidget(self.header_icon)
        header.addLayout(text_col, 1)

        self.results_page = QWidget()
        page_lay = QVBoxLayout(self.results_page)
        page_lay.setContentsMargins(0, 0, 0, 0)
        page_lay.setSpacing(0)
        page_lay.addLayout(header)
        page_lay.addWidget(self.results)

        self.stack = QStackedWidget()
        for page in (self.locations, self.results_page):
            self.stack.addWidget(page)
        self.setCentralWidget(self.stack)

        # toolbar
        tb = self.addToolBar("Main")
        tb.setMovable(False)
        tb.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        self.act_locations = QAction(theme_icon("go-home", QStyle.SP_DirHomeIcon), "Locations", self)
        self.act_locations.triggered.connect(self.show_locations)
        self.act_open = QAction(theme_icon("folder-open", QStyle.SP_DirOpenIcon), "Scan Folder…", self)
        self.act_open.setShortcut(QKeySequence.Open)
        self.act_open.triggered.connect(self.choose_folder)
        self.act_rescan = QAction(theme_icon("view-refresh", QStyle.SP_BrowserReload), "Rescan", self)
        self.act_rescan.setShortcuts([QKeySequence.Refresh, QKeySequence("Ctrl+R")])
        self.act_rescan.triggered.connect(lambda: self.scan_path and self.start_scan(self.scan_path))
        self.act_rescan.setEnabled(False)
        self.act_expand = QAction(chevron_icon(True), "Expand All", self)
        self.act_expand.triggered.connect(lambda: self.tree.expandToDepth(2))
        self.act_collapse = QAction(chevron_icon(False), "Collapse", self)
        self.act_collapse.triggered.connect(self.collapse)
        for a in (self.act_locations, self.act_open, self.act_rescan):
            tb.addAction(a)
        tb.addSeparator()
        tb.addAction(self.act_expand)
        tb.addAction(self.act_collapse)
        spacer = QWidget()
        spacer.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        tb.addWidget(spacer)
        self.act_about = QAction(theme_icon("help-about", QStyle.SP_MessageBoxInformation), "About", self)
        self.act_about.setShortcut(QKeySequence.HelpContents)
        self.act_about.triggered.connect(lambda: AboutDialog(self).exec_())
        tb.addAction(self.act_about)
        self.addAction(QAction(self, shortcut=QKeySequence.Quit, triggered=self.close))

        if geometry is not None:
            self.restoreGeometry(geometry)
        self.show_locations()
        if initial_path:
            # Wait until the main window is on screen before scanning.
            QTimer.singleShot(0, lambda: self.start_scan(initial_path))

    # navigation
    def show_locations(self):
        if self.scanner:
            return
        self.locations.refresh()
        self.stack.setCurrentWidget(self.locations)
        self.update_actions()

    def update_actions(self):
        on_tree = (self.stack.currentWidget() is self.results_page
                   and self.results.currentWidget() is self.tree)
        scanning = self.scanner is not None
        self.act_rescan.setEnabled(bool(self.scan_path) and not scanning)
        self.act_open.setEnabled(not scanning)
        self.act_locations.setEnabled(not scanning)
        self.act_expand.setEnabled(on_tree)
        self.act_collapse.setEnabled(on_tree)

    def choose_folder(self):
        path = QFileDialog.getExistingDirectory(self, "Select Folder to Scan",
                                                self.scan_path or os.path.expanduser("~"))
        if path:
            self.start_scan(path)

    # scanning
    def start_scan(self, path):
        if self.scanner:
            return
        self.scan_path = os.path.abspath(os.path.expanduser(path))
        self.scanner = Scanner(self.scan_path)
        self.scanner.progress.connect(self.scanning.update_progress)
        self.scanner.done.connect(self.scan_done)
        self.scanner.failed.connect(self.scan_failed)
        self.scanning.start(self.scan_path)
        self.stack.setEnabled(False)       # no clicks behind the (delayed) dialog
        self.scan_started = time.monotonic()
        self.statusBar().showMessage(f"Scanning {safe(self.scan_path)}…")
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
        self.stack.setEnabled(True)

    def scan_failed(self, msg):
        self._finish_scanner()
        QMessageBox.critical(self, "Scan Failed", msg)
        self.statusBar().clearMessage()
        self.update_actions()

    def scan_done(self, root):
        self._finish_scanner()
        if root is None:
            self.statusBar().showMessage("Scan cancelled", 4000)
            self.update_actions()
            return

        old = self.model
        if old:
            self.tree_state = self.tree.header().saveState()
        self.model = DiskModel(root, self)
        self.tree.setSortingEnabled(False)  # setup_header sorts once afterwards
        self.tree.setModel(self.model)
        if old:
            old.deleteLater()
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
        self.update_header()
        self.stack.setCurrentWidget(self.results_page)
        self.tab_changed()

        elapsed = time.monotonic() - self.scan_started
        errors = sum(1 for _ in self._iter_errors(root))
        msg = (f"{safe(root.name)}: {human_size(root.size)} in {root.count:,} items "
               f"(scanned in {elapsed:.1f} s)")
        if errors:
            msg += f" — {errors:,} folders could not be read"
        self.statusBar().showMessage(msg)
        self.update_actions()

    @staticmethod
    def _iter_errors(root):
        stack = [root]
        while stack:
            n = stack.pop()
            if n.error:
                yield n
            stack.extend(c for c in n.children if c.children is not None)

    # results interaction
    def update_header(self):
        if not self.model:
            return
        root = self.model.root
        self.header_path.setText(safe(root.name))
        self.header_path.setToolTip(safe(root.name))
        info = (f"{human_size(root.size)} · {root.count:,} items · "
                f"scanned {self.scan_finished_at:%Y-%m-%d %H:%M}")
        errors = sum(1 for _ in self._iter_errors(root))
        if errors:
            info += f" · {errors:,} folders could not be read"
        self.header_info.setText(info)

    def tab_changed(self, *_):
        if self.results.currentWidget() is self.largest:
            if self._largest_stale and self.model:
                self.largest.set_root(self.model.root)
                self._largest_stale = False
            self.largest.view.setFocus()
        else:
            self.tree.setFocus()
        self.update_actions()

    def show_in_tree(self, node):
        index = self.model.index_for(node)
        self.results.setCurrentWidget(self.tree)
        self.tree.scrollTo(index, QTreeView.PositionAtCenter)
        self.tree.setCurrentIndex(index)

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
            menu.addAction(theme_icon("document-open", QStyle.SP_DirOpenIcon), "Open",
                           lambda: self.open_path(path))
            if node.parent is not None:
                menu.addAction("Open Containing Folder",
                               lambda: self.open_path(os.path.dirname(path)))
            if in_list:
                menu.addAction(theme_icon("go-jump", QStyle.SP_ArrowRight), "Show in Folder Tree",
                               lambda: self.show_in_tree(node))
            menu.addAction(theme_icon("edit-copy", QStyle.SP_FileIcon), "Copy Path",
                           lambda: QApplication.clipboard().setText(safe(path)))
            if node.is_dir and node.parent is not None:
                menu.addAction("Scan This Folder", lambda: self.start_scan(path))
        else:
            menu.addAction(theme_icon("edit-copy", QStyle.SP_FileIcon),
                           f"Copy {len(nodes)} Paths",
                           lambda: QApplication.clipboard().setText(
                               "\n".join(safe(n.path()) for n in nodes)))
        removable = top_level_nodes(nodes)
        if removable:
            menu.addSeparator()
            label = "Move to Trash" if len(removable) == 1 else f"Move {len(removable)} Items to Trash"
            menu.addAction(theme_icon("user-trash", QStyle.SP_TrashIcon), label,
                           lambda: self.trash(removable))
            menu.addAction(theme_icon("edit-delete", QStyle.SP_DialogDiscardButton),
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
        self.update_header()
        if self.results.currentWidget() is self.largest:
            self.largest.refresh()
        else:
            self._largest_stale = True
        if failed:
            QMessageBox.warning(self, title,
                                "Some items could not be removed (sizes shown may be out of "
                                "date until you rescan):\n\n" + "\n".join(failed[:20])
                                + ("\n…" if len(failed) > 20 else ""))
        if removed:
            self.statusBar().showMessage(done_msg.format(removed), 5000)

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


def stronger_row_stripes(app, amount=0.07):
    """Make alternating rows clearly visible in both light and dark themes."""
    pal = app.palette()
    base, text = pal.color(QPalette.Base), pal.color(QPalette.Text)
    mix = lambda a, b: round(a * (1 - amount) + b * amount)
    pal.setColor(QPalette.AlternateBase, QColor(mix(base.red(), text.red()),
                                                mix(base.green(), text.green()),
                                                mix(base.blue(), text.blue())))
    app.setPalette(pal)


def main(argv=None):
    from . import __version__, desktop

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

    app = QApplication(argv[:1] + qt_args)
    app.setApplicationName("Sequoia")
    app.setDesktopFileName(desktop.APP_ID)
    app.setWindowIcon(QIcon.fromTheme(desktop.APP_ID, QIcon(desktop.data_path("sequoia.svg"))))
    stronger_row_stripes(app)
    win = MainWindow(args.path)
    win.show()
    return app.exec_()


if __name__ == "__main__":
    sys.exit(main())
