# macOS packaging (planned)

macOS is not a supported release target for v0.1 (the UI is GTK4 + libadwaita).
The service layer already carries a `llama_panel.platform.darwin` adapter
(Library paths, `sysctl`/`system_profiler` probing, Metal build profile).

Planned for a later release: PySide6 UI + PyInstaller `.app` bundle + `.dmg`.
See `docs/architecture.md` for the roadmap.
