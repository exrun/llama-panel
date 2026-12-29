# Security policy

## Reporting a vulnerability

Please report security issues privately via GitHub's "Report a vulnerability" (Security → Advisories) on this repository instead of opening a public issue. Include reproduction steps and affected versions. You can expect an initial response within a few days.

## Notes on local data

- The panel stores its configuration in a plain JSON file under the user's config directory (`~/.config/llama-panel/config.json` on Linux). Optional API keys entered in a preset (`--api-key`) are stored there in plain text; the file is created with owner-only permissions (`0600`). Do not sync or share this file.
- Logs under the state directory may contain model paths, server command lines and prompts processed by llama-server; review before sharing.
- The panel executes `llama-server` (and `git`, `cmake`, toolchains) from paths you configure. Only register repositories, binary directories and build tools you trust.
- The panel does not run privileged operations; package installation and system toolchains are left to the user.
