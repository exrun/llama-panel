# Windows packaging (planned)

Windows is not a supported release target for v0.1 (the UI is GTK4 + libadwaita).
The service layer already carries a `llama_panel.platform.windows` adapter
(paths, process control, hardware probing) so a future port only needs:

1. a UI toolkit that ships well on Windows (PySide6 is the planned direction), and
2. packaging via PyInstaller + an Inno Setup installer.

See `docs/architecture.md` for the roadmap.
