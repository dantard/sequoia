# Sequoia

A disk usage analyzer written in Python and PyQt5, inspired by GNOME's Baobab.

- **Folders** tab: the scanned directory as a tree, with size, usage bar,
  item count and latest modification. The biggest items come first.
- **Largest Files** tab: the biggest files anywhere in the scan, with their
  directory. You can filter the list and choose how many files it shows.
- Move to trash, or delete permanently after typing `delete` to confirm.
  Both work on multiple selected items.
- Column widths, order and sorting are remembered between runs.

## Install

```sh
pip install .                 # or: pipx install .
sequoia --install-desktop     # add Sequoia and its icon to the applications menu
```

## Usage

```sh
sequoia                       # start on the list of locations
sequoia ~/Downloads           # scan a folder right away
python -m sequoia             # same, without the launcher script
```

| Key           | Action               |
|---------------|----------------------|
| Ctrl+O        | Scan a folder        |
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
