# Sequoia

A disk usage analyzer written in Python and Qt, inspired by GNOME's Baobab.

- Sidebar with your places and drives (with how full each drive is): click one to scan it.
- **Folders** view: the scanned directory as a tree, with size, usage bar,
  item count and latest modification. The biggest items come first.
- **Largest Files** view: the biggest files anywhere in the scan, with their
  directory. You can filter the list and choose how many files it shows.
- Breadcrumb path bar and a status line with totals, selection and free space.
- Move to trash, or delete permanently after typing `delete` to confirm.
  Both work on multiple selected items.
- Follows the GNOME font, icon theme and dark mode (override with
  `SEQUOIA_THEME=dark|light`).
- Column widths, order and sorting, the sidebar and the window layout are
  remembered between runs.

## Install

```sh
pip install .                 # or: pipx install .
sequoia --install-desktop     # add Sequoia and its icon to the applications menu
```

Requires Python, [QtPy](https://github.com/spyder-ide/qtpy) and a Qt binding. `pip`
installs **PyQt6**, which is preferred: on Wayland Sequoia then runs natively, with a
GNOME-style title bar that follows your button layout. **PyQt5** works too (it runs
through XWayland); set `QT_API=pyqt5` to force a binding.

## Usage

```sh
sequoia                       # start on the list of locations
sequoia ~/Downloads           # scan a folder right away
python -m sequoia             # same, without the launcher script
```

| Key           | Action               |
|---------------|----------------------|
| Ctrl+O        | Scan a folder        |
| Ctrl+1 / 2    | Folders / Largest Files |
| Alt+Up        | Parent folder        |
| F9            | Show/hide sidebar    |
| F5 / Ctrl+R   | Rescan               |
| Delete        | Move to trash        |
| Shift+Delete  | Delete permanently   |

To remove it: `sequoia --uninstall-desktop`, then `pip uninstall sequoia-du`.

## License

Copyright © 2026 Danilo Tardioli (dantard@unizar.es)

Sequoia is free software: you can redistribute it and/or modify it under the
terms of the GNU General Public License as published by the Free Software
Foundation, either version 3 of the License, or (at your option) any later
version. It comes with ABSOLUTELY NO WARRANTY. See [LICENSE](LICENSE) for the
full text.
