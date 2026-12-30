# macOS packaging (planned)

The UI is now Qt 6 (PySide6), which runs natively on macOS (Intel and Apple Silicon),
and the service layer already carries a `llama_panel.platform.darwin` adapter
(`~/Library` paths, `sysctl` / `system_profiler` probing, Metal build profile).

Planned for a later release: PyInstaller `.app` bundle (onedir), `.icns` icon, `.dmg`,
optional codesigning/notarization. No code changes to the UI should be required.
