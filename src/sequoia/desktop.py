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
"""Add Sequoia to (or remove it from) the user's applications menu.

pip cannot install .desktop files or icons, so `sequoia --install-desktop`
copies them into the XDG data directory (normally ~/.local/share).
"""
import os
import shutil
import subprocess
import sys
from importlib import resources
from pathlib import Path

APP_ID = "sequoia"


def data_path(name):
    return str(resources.files("sequoia") / "data" / name)


def _data_home():
    return Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share")


def _targets():
    home = _data_home()
    return (home / "applications" / f"{APP_ID}.desktop",
            home / "icons" / "hicolor" / "scalable" / "apps" / f"{APP_ID}.svg")


def _exec_command():
    """Absolute command that starts this installation of Sequoia."""
    script = os.path.abspath(sys.argv[0])
    if os.path.basename(script) == APP_ID and os.access(script, os.X_OK):
        cmd = [script]
    else:
        found = shutil.which(APP_ID)
        cmd = [found] if found else [sys.executable, "-m", APP_ID]
    return " ".join(f'"{c}"' if " " in c else c for c in cmd)


def _refresh_caches():
    home = _data_home()
    for cmd in (["update-desktop-database", str(home / "applications")],
                ["gtk-update-icon-cache", "-f", "-t", str(home / "icons" / "hicolor")]):
        if shutil.which(cmd[0]):
            subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def install():
    desktop_file, icon_file = _targets()
    desktop_file.parent.mkdir(parents=True, exist_ok=True)
    icon_file.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(data_path("sequoia.svg"), icon_file)
    template = Path(data_path("sequoia.desktop")).read_text()
    desktop_file.write_text(template.replace("@EXEC@", _exec_command()))
    desktop_file.chmod(0o755)
    _refresh_caches()
    print(f"Installed {desktop_file}")
    print(f"Installed {icon_file}")


def uninstall():
    for path in _targets():
        if path.exists():
            path.unlink()
            print(f"Removed {path}")
    _refresh_caches()
