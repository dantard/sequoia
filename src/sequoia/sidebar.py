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
"""Devices sidebar (Kraken/Nautilus look) with disk usage bars and folder trees."""
import os
import re
import shutil

from PyQt5.QtCore import QRectF, QSize, Qt, QTimer, pyqtSignal
from PyQt5.QtGui import QColor, QFont, QPainter, QPalette
from PyQt5.QtWidgets import QStyledItemDelegate, QTreeWidget, QTreeWidgetItem

from .theme import HOME, icon

PATH_ROLE = Qt.UserRole
USAGE_ROLE = Qt.UserRole + 1      # fraction of the device that is used, or None
SECTION_ROLE = Qt.UserRole + 2

PSEUDO_FS = {
    "proc", "sysfs", "devtmpfs", "devpts", "tmpfs", "securityfs", "cgroup", "cgroup2",
    "pstore", "efivarfs", "bpf", "autofs", "mqueue", "hugetlbfs", "debugfs", "tracefs",
    "fusectl", "configfs", "ramfs", "binfmt_misc", "squashfs", "overlay", "nsfs",
    "rpc_pipefs", "fuse.gvfsd-fuse", "fuse.portal", "fuse.snapfuse",
}


def list_mounts():
    """Real mounted filesystems: [(mount point, device)], one per device."""
    if not os.path.exists("/proc/mounts"):
        return [("/", "")]
    result, seen = [], set()
    with open("/proc/mounts") as f:
        for line in f:
            dev, mnt, fstype = line.split()[:3]
            mnt = re.sub(r"\\([0-7]{3})", lambda m: chr(int(m.group(1), 8)), mnt)
            if fstype in PSEUDO_FS or dev in seen:
                continue
            if mnt.startswith(("/proc", "/sys", "/dev", "/snap", "/boot", "/var/snap")) or \
                    (mnt.startswith("/run") and not mnt.startswith("/run/media")):
                continue
            seen.add(dev)
            result.append((mnt, dev))
    return result


def _human(n):
    for unit in ("bytes", "kB", "MB", "GB", "TB", "PB"):
        if n < 1000 or unit == "PB":
            return f"{n:.1f} {unit}" if unit != "bytes" else f"{n} bytes"
        n /= 1000


class _UsageDelegate(QStyledItemDelegate):
    """Device rows get a thin usage bar under their name, like Nautilus' disks."""
    BAR = 4

    def paint(self, painter, option, index):
        frac = index.data(USAGE_ROLE)
        if frac is None:
            return super().paint(painter, option, index)
        opt = option
        opt.rect = option.rect.adjusted(0, 0, 0, -(self.BAR + 3))
        super().paint(painter, opt, index)
        r = option.rect
        x0 = r.left() + option.decorationSize.width() + 12
        bar = QRectF(x0, r.bottom() + 1, max(10, r.right() - x0 - 10), self.BAR)
        pal = option.palette
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setPen(Qt.NoPen)
        track = QColor(pal.color(QPalette.Mid))
        track.setAlpha(110)
        painter.setBrush(track)
        painter.drawRoundedRect(bar, 2, 2)
        fill = QRectF(bar)
        fill.setWidth(max(2.0, bar.width() * frac))
        painter.setBrush(QColor("#e01b24") if frac > 0.9 else pal.color(QPalette.Highlight))
        painter.drawRoundedRect(fill, 2, 2)
        painter.restore()

    def sizeHint(self, option, index):
        s = super().sizeHint(option, index)
        if index.data(USAGE_ROLE) is not None:
            s.setHeight(s.height() + self.BAR + 3)
        return s


class Sidebar(QTreeWidget):
    """Mounted devices; each one opens into its folders. Clicking any entry scans it."""
    scanRequested = pyqtSignal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("sidebar")
        self.setHeaderHidden(True)
        self.setRootIsDecorated(False)          # no arrow on the section header
        self.setIndentation(14)
        self.setFrameShape(self.NoFrame)
        self.setIconSize(QSize(24, 24))
        self.setItemDelegate(_UsageDelegate(self))
        self.setExpandsOnDoubleClick(False)     # a click scans; the arrow opens
        self.setStyleSheet("QTreeWidget { background: transparent; }"
                           "QTreeWidget::item { padding: 4px 2px; }")
        self.setMinimumWidth(170)
        self.itemClicked.connect(self._clicked)
        self.itemExpanded.connect(self._populate)
        self._current = None
        self._sig = None
        self.rebuild()
        self.timer = QTimer(self)          # notice drives being (un)mounted
        self.timer.timeout.connect(self._poll)
        self.timer.start(4000)

    def _section(self, title):
        it = QTreeWidgetItem(self, [title])
        it.setFlags(Qt.ItemIsEnabled)
        it.setData(0, SECTION_ROLE, True)
        f = QFont(self.font())
        f.setBold(True)
        f.setPointSizeF(f.pointSizeF() * 0.85)
        it.setFont(0, f)
        it.setForeground(0, self.palette().placeholderText())
        return it

    def _entry(self, parent, label, path, ic, usage=None, tip=None):
        it = QTreeWidgetItem(parent, [label])
        it.setIcon(0, icon(*ic) if isinstance(ic, tuple) else icon(ic, "folder"))
        it.setData(0, PATH_ROLE, path)
        it.setData(0, USAGE_ROLE, usage)
        it.setToolTip(0, tip or path)
        # folders are listed only when opened (see _populate)
        it.setChildIndicatorPolicy(QTreeWidgetItem.ShowIndicator)
        return it

    @staticmethod
    def _device(mnt, dev):
        """(name, icons, usage fraction, tooltip) for a mount point, or None."""
        try:
            du = shutil.disk_usage(mnt)
        except OSError:
            return None
        if du.total == 0:
            return None
        if mnt == HOME:
            name, ic = "Home", ("user-home", "folder")
        elif mnt == "/":
            name, ic = "Computer", ("drive-harddisk-system", "computer", "drive-harddisk")
        else:
            name = os.path.basename(mnt.rstrip("/")) or mnt
            remote = not dev.startswith("/dev/")
            ic = ("folder-remote", "network-server", "drive-harddisk") if remote else \
                ("drive-harddisk", "drive-removable-media")
        tip = (f"{mnt}\n{_human(du.used)} used of {_human(du.total)} — "
               f"{_human(du.free)} free\nClick to scan, or open it to pick a folder")
        return name, ic, du.used / du.total, tip

    def _expanded_paths(self):
        out, stack = set(), [self.invisibleRootItem()]
        while stack:
            it = stack.pop()
            for i in range(it.childCount()):
                c = it.child(i)
                if c.isExpanded() and c.data(0, PATH_ROLE):
                    out.add(c.data(0, PATH_ROLE))
                stack.append(c)
        return out

    def rebuild(self):
        keep_open = self._expanded_paths()
        self.clear()
        devices = self._section("Devices")
        mounts = list_mounts()
        self._sig = [m for m, _ in mounts]
        # your home folder first, then the drives; the drive that only holds the
        # home folders (e.g. /home) is left out: "Home" covers it
        drives = [m for m in mounts
                  if m[0] == "/" or not (HOME + "/").startswith(m[0].rstrip("/") + "/")]
        for mnt, dev in [(HOME, "/dev/home")] + drives:
            info = self._device(mnt, dev)
            if info:
                name, ic, usage, tip = info
                self._entry(devices, name, mnt, ic, usage=usage, tip=tip)
        devices.setExpanded(True)
        self._reopen(self.invisibleRootItem(), keep_open)
        self.setCurrentItem(None)          # no focus highlight on the section header
        self.set_current(self._current)

    def _reopen(self, parent, paths):
        for i in range(parent.childCount()):
            c = parent.child(i)
            if c.data(0, PATH_ROLE) in paths:
                c.setExpanded(True)        # populates it
                self._reopen(c, paths)
            elif c.data(0, SECTION_ROLE):
                self._reopen(c, paths)

    def _populate(self, item):
        """List a folder's subfolders the first time it is opened."""
        path = item.data(0, PATH_ROLE)
        if not path or item.data(0, Qt.UserRole + 3):
            return
        item.setData(0, Qt.UserRole + 3, True)
        try:
            with os.scandir(path) as it:
                names = sorted((e.name for e in it
                                if not e.name.startswith(".") and _is_real_dir(e)),
                               key=str.lower)
        except OSError:
            names = []
        for name in names:
            child = self._entry(item, _safe(name), os.path.join(path, name), "folder")
            child.setIcon(0, icon("folder"))
        if not names:
            item.setChildIndicatorPolicy(QTreeWidgetItem.DontShowIndicatorWhenChildless)

    def _poll(self):
        if [m for m, _ in list_mounts()] != self._sig:
            self.rebuild()

    def refresh_usage(self):
        """Disk usage changes after deleting: update the device bars in place."""
        sec = self.topLevelItem(0)
        mounts = dict(list_mounts())
        for i in range(sec.childCount() if sec else 0):
            it = sec.child(i)
            path = it.data(0, PATH_ROLE)
            info = self._device(path, "/dev/home" if path == HOME else mounts.get(path, ""))
            if info:
                it.setData(0, USAGE_ROLE, info[2])
                it.setToolTip(0, info[3])

    def set_current(self, path):
        """Open the sidebar down to the folder being analyzed and select it."""
        self._current = path
        self.clearSelection()
        if not path:
            return
        item = self._reveal(path)
        if item is not None:
            item.setSelected(True)
            self.scrollToItem(item)

    def _child_for(self, item, path):
        for i in range(item.childCount()):
            if item.child(i).data(0, PATH_ROLE) == path:
                return item.child(i)
        return None

    def _reveal(self, path):
        """Expand from the closest entry (Home or a drive) down to *path*."""
        sec = self.topLevelItem(0)
        best = None
        for i in range(sec.childCount() if sec else 0):
            it = sec.child(i)
            p = it.data(0, PATH_ROLE)
            if _within(path, p) and (best is None or len(p) > len(best.data(0, PATH_ROLE))):
                best = it
        if best is None:
            return None
        item, cur = best, best.data(0, PATH_ROLE)
        rel = os.path.relpath(path, cur)
        if rel == ".":
            return item
        for part in rel.split(os.sep):
            item.setExpanded(True)                     # lists its subfolders
            cur = os.path.join(cur, part)
            child = self._child_for(item, cur)
            if child is None:                          # hidden folder: not listed
                child = self._entry(item, _safe(part), cur, "folder")
                child.setIcon(0, icon("folder"))
                item.setChildIndicatorPolicy(QTreeWidgetItem.ShowIndicator)
            item = child
        return item

    def _clicked(self, item, _col):
        path = item.data(0, PATH_ROLE)
        if path:
            self.scanRequested.emit(path)
        else:
            self.set_current(self._current)   # section headers aren't scan targets


def _within(child, parent):
    child, parent = os.path.normpath(child), os.path.normpath(parent)
    return child == parent or child.startswith(parent.rstrip(os.sep) + os.sep)


def _is_real_dir(entry):
    try:
        return entry.is_dir(follow_symlinks=False)
    except OSError:
        return False


def _safe(s):
    try:
        s.encode("utf-8")
        return s
    except UnicodeEncodeError:
        return s.encode("utf-8", "surrogateescape").decode("utf-8", "replace")
