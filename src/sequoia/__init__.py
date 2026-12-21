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
import importlib.util as _ilu
import os as _os

# Qt binding, via qtpy. Prefer PyQt6 (native Wayland, GNOME-style title bar);
# fall back to PyQt5 or PySide6. QT_API in the environment overrides the choice.
_ENV_SET = []  # variables Sequoia sets only for itself (dropped again for launched apps)
if "QT_API" not in _os.environ:
    for _api, _mod in (("pyqt6", "PyQt6"), ("pyqt5", "PyQt5"), ("pyside6", "PySide6")):
        if _ilu.find_spec(_mod) is not None:
            _os.environ["QT_API"] = _api
            _ENV_SET.append("QT_API")
            break
if (_os.environ.get("QT_API", "").endswith("6") and "QT_WAYLAND_DECORATION" not in _os.environ
        and "GNOME" in _os.environ.get("XDG_CURRENT_DESKTOP", "")):
    # Adwaita title bar (follows GNOME's button layout); Qt falls back to its
    # default decoration if this Qt build lacks the plugin.
    _os.environ["QT_WAYLAND_DECORATION"] = "adwaita"
    _ENV_SET.append("QT_WAYLAND_DECORATION")


def restore_environment():
    """Drop the variables set above, once Qt has read them, so apps launched
    from Sequoia (which inherit its environment) are not affected."""
    for name in _ENV_SET:
        _os.environ.pop(name, None)
    _ENV_SET.clear()


__version__ = "0.1.0"
__author__ = "Danilo Tardioli <dantard@unizar.es>"
__copyright__ = "Copyright © 2026 Danilo Tardioli (dantard@unizar.es)"
__license__ = "GPL-3.0-or-later"
