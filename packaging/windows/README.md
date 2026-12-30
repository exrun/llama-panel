# Windows packaging

Artifacts are built on a Windows machine (or the `windows-latest` GitHub runner):

1. Install Python 3.12 and the build dependencies:

   ```powershell
   python -m pip install "PySide6-Essentials>=6.6" pyinstaller
   ```

2. Build the portable bundle, run the offscreen selftest and create the zip:

   ```powershell
   pwsh packaging\windows\build.ps1
   ```

   Output: `dist\llama-panel\` (onedir bundle) and `dist\llama-panel-<version>-windows-x64.zip`.

3. Optional installer ([Inno Setup](https://jrsoftware.org/isinfo.php) 6, `choco install innosetup`):

   ```powershell
   & "C:\Program Files (x86)\Inno Setup 6\ISCC.exe" packaging\windows\llama-panel.iss
   ```

   Output: `dist\llama-panel-<version>-windows-x64-setup.exe` (per-user install, optional desktop shortcut).

The bundle is self-contained (Python + Qt); end users do not need Python installed. The binaries are not code-signed, so SmartScreen may ask for confirmation on first launch.

Files:

- `build.ps1` — PyInstaller build + selftest + zip
- `llama-panel.iss` — Inno Setup script
- `llama-panel.ico` — application icon
- `version_info.txt` — Windows version resource for `llama-panel.exe`
