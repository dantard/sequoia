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
"""GNOME-like look (same as Kraken): Fusion, system font, icon theme, dark mode."""
import os
import shutil
import subprocess

from PyQt5.QtCore import QPointF, Qt
from PyQt5.QtGui import QColor, QFont, QIcon, QPainter, QPalette, QPen, QPixmap, QPolygonF
from PyQt5.QtWidgets import QApplication, QStyle, QStyleFactory

HOME = os.path.expanduser("~")
DATA_HOME = os.environ.get("XDG_DATA_HOME") or os.path.join(HOME, ".local", "share")

STYLE = """
#pane { border: 1px solid palette(mid); border-radius: 5px; background: palette(base); }
#paneHeader { background: palette(window); border-top-left-radius: 5px;
              border-top-right-radius: 5px; }
#paneStatus { color: palette(mid); }
#emptyTitle { color: palette(mid); font-size: 17pt; font-weight: bold; }
#emptyHint { color: palette(mid); }
#crumbs { border: 1px solid palette(mid); border-radius: 4px; background: palette(base); }
#crumbs QToolButton { padding: 1px 4px; border-radius: 3px; }
#crumbs QToolButton:checked { background: palette(button); }
#crumbSep { color: palette(mid); padding: 0 1px; }
#filterBar { background: palette(window); }
"""


def gsettings(schema, key):
    if not shutil.which("gsettings"):
        return None
    try:
        out = subprocess.run(["gsettings", "get", schema, key], capture_output=True,
                             text=True, timeout=2).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return None
    return out.strip("'") or None


# ---------------------------------------------------------------------- icons
_STD_FALLBACKS = {
    "go-up": QStyle.SP_ArrowUp,
    "user-home": QStyle.SP_DirHomeIcon,
    "folder": QStyle.SP_DirIcon,
    "folder-open": QStyle.SP_DirOpenIcon,
    "drive-harddisk": QStyle.SP_DriveHDIcon,
    "computer": QStyle.SP_ComputerIcon,
    "user-trash": QStyle.SP_TrashIcon,
    "edit-delete": QStyle.SP_DialogDiscardButton,
    "view-refresh": QStyle.SP_BrowserReload,
    "text-x-generic": QStyle.SP_FileIcon,
    "edit-copy": QStyle.SP_FileIcon,
    "dialog-warning": QStyle.SP_MessageBoxWarning,
    "help-about": QStyle.SP_MessageBoxInformation,
    "go-jump": QStyle.SP_ArrowRight,
}
_tinted = {}


def _recolored(name):
    """Symbolic icons are dark glyphs: tint them with the palette's text color."""
    pal = QApplication.palette()
    color = pal.color(QPalette.WindowText)
    key = (name, color.rgba())
    if key in _tinted:
        return _tinted[key]
    src = QIcon.fromTheme(name)
    out = QIcon()
    disabled = pal.color(QPalette.Disabled, QPalette.WindowText)
    for size in (16, 18, 22, 24, 32, 48):
        for mode, c in ((QIcon.Normal, color), (QIcon.Disabled, disabled)):
            pm = src.pixmap(size, size)
            if pm.isNull():
                continue
            pm = QPixmap(pm)
            p = QPainter(pm)
            p.setCompositionMode(QPainter.CompositionMode_SourceIn)
            p.fillRect(pm.rect(), c)
            p.end()
            out.addPixmap(pm, mode)
    _tinted[key] = out
    return out


def icon(*names):
    """First themed icon among *names* (symbolic ones tinted), else a style fallback."""
    for name in names:
        if name and QIcon.hasThemeIcon(name):
            return _recolored(name) if name.endswith("-symbolic") else QIcon.fromTheme(name)
    for name in names:
        if name and not name.endswith("-symbolic") and QIcon.hasThemeIcon(name + "-symbolic"):
            return _recolored(name + "-symbolic")
    for name in names:
        base = name.replace("-symbolic", "") if name else name
        if base in _STD_FALLBACKS:
            return QApplication.style().standardIcon(_STD_FALLBACKS[base])
    return QIcon()


def chevron_icon(outward):
    """Two stacked chevrons: pointing apart (expand) or together (collapse)."""
    out = QIcon()
    pal = QApplication.palette()
    for mode, color in ((QIcon.Normal, pal.color(QPalette.WindowText)),
                        (QIcon.Disabled, pal.color(QPalette.Disabled, QPalette.WindowText))):
        for size in (16, 18, 22, 24, 32, 48):
            pm = QPixmap(size, size)
            pm.fill(Qt.transparent)
            p = QPainter(pm)
            p.setRenderHint(QPainter.Antialiasing)
            p.setPen(QPen(color, max(1.5, size / 11), Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
            left, mid, right = size * 0.24, size * 0.5, size * 0.76
            rows = ((0.42, 0.18), (0.58, 0.82)) if outward else ((0.16, 0.40), (0.84, 0.60))
            for base, tip in rows:
                p.drawPolyline(QPolygonF([QPointF(left, size * base), QPointF(mid, size * tip),
                                          QPointF(right, size * base)]))
            p.end()
            out.addPixmap(pm, mode)
    return out


def setup_icon_theme():
    """Qt often doesn't pick up the GNOME icon theme: read it from gsettings."""
    paths = list(QIcon.themeSearchPaths())
    xdg = (os.environ.get("XDG_DATA_DIRS") or "/usr/local/share:/usr/share").split(":")
    for d in [os.path.join(DATA_HOME, "icons"), os.path.join(HOME, ".icons")] + \
            [os.path.join(x, "icons") for x in xdg if x] + ["/usr/share/icons",
                                                           "/usr/share/pixmaps"]:
        if os.path.isdir(d) and d not in paths:
            paths.append(d)
    QIcon.setThemeSearchPaths(paths)
    QIcon.setFallbackThemeName("Adwaita")
    theme = gsettings("org.gnome.desktop.interface", "icon-theme")
    if theme and (os.path.isdir(f"/usr/share/icons/{theme}")
                  or os.path.isdir(os.path.join(DATA_HOME, "icons", theme))):
        QIcon.setThemeName(theme)
    elif QIcon.themeName() in ("", "hicolor"):
        QIcon.setThemeName("Adwaita")


# ---------------------------------------------------------------- font/colors
def system_font():
    """The GNOME interface font (Qt alone falls back to a tiny 'Sans Serif 9')."""
    spec = gsettings("org.gnome.desktop.interface", "font-name") or ""
    try:
        scale = float(gsettings("org.gnome.desktop.interface", "text-scaling-factor") or 1)
    except ValueError:
        scale = 1.0
    f = QFont()
    family, _, size = spec.rpartition(" ")
    try:
        f.setPointSizeF(float(size) * scale)
        f.setFamily(family)
    except ValueError:
        f.setPointSizeF(11)
    return f


def wants_dark():
    env = os.environ.get("SEQUOIA_THEME")
    if env:
        return env == "dark"
    scheme = gsettings("org.gnome.desktop.interface", "color-scheme") or ""
    gtk = gsettings("org.gnome.desktop.interface", "gtk-theme") or ""
    return scheme == "prefer-dark" or gtk.lower().endswith("-dark")


def dark_palette():
    p = QPalette()
    base, window, text = QColor("#1e1e1e"), QColor("#2b2b2b"), QColor("#e8e8e8")
    for role, c in ((QPalette.Window, window), (QPalette.WindowText, text),
                    (QPalette.Base, base), (QPalette.AlternateBase, QColor("#282828")),
                    (QPalette.ToolTipBase, QColor("#353535")), (QPalette.ToolTipText, text),
                    (QPalette.Text, text), (QPalette.Button, QColor("#353535")),
                    (QPalette.ButtonText, text), (QPalette.BrightText, QColor("#ff5555")),
                    (QPalette.Light, QColor("#4a4a4a")), (QPalette.Midlight, QColor("#3c3c3c")),
                    (QPalette.Mid, QColor("#6e6e6e")), (QPalette.Dark, QColor("#1a1a1a")),
                    (QPalette.Shadow, QColor("#000000")), (QPalette.Highlight, QColor("#3584e4")),
                    (QPalette.HighlightedText, QColor("#ffffff")), (QPalette.Link, QColor("#78aeed")),
                    (QPalette.PlaceholderText, QColor("#8a8a8a"))):
        p.setColor(role, c)
    for role in (QPalette.WindowText, QPalette.Text, QPalette.ButtonText):
        p.setColor(QPalette.Disabled, role, QColor("#7a7a7a"))
    return p


def _stronger_stripes(app, amount=0.045):
    pal = app.palette()
    base, text = pal.color(QPalette.Base), pal.color(QPalette.Text)
    mix = lambda a, b: round(a * (1 - amount) + b * amount)
    pal.setColor(QPalette.AlternateBase, QColor(mix(base.red(), text.red()),
                                                mix(base.green(), text.green()),
                                                mix(base.blue(), text.blue())))
    app.setPalette(pal)


def apply(app):
    """Style the whole application like Kraken / GNOME."""
    if "Fusion" in QStyleFactory.keys() and app.style().objectName().lower() in ("fusion", "windows"):
        app.setStyle("Fusion")
        if wants_dark():
            app.setPalette(dark_palette())
    _stronger_stripes(app)
    setup_icon_theme()
    app.setFont(system_font())
