# Contributing to atproxy GUI

Thanks for your interest in improving atproxy GUI!

## Reporting issues

Please open an issue at:
https://github.com/Reza8181/atproxy-gui/issues

Include:

- Device model and Android version
- Root manager (KernelSU / Magisk / other) and version
- App version (shown in **About / Support**)
- Steps to reproduce and the relevant lines from the in-app log area

## Pull requests

1. Fork the repository and create a feature branch.
2. Keep changes focused and consistent with the existing Kivy style.
3. Comment new code and avoid adding hardcoded personal paths or secrets.
4. Test on a rooted ARM64 device when possible (or at least run
   `python main.py` on desktop for UI changes).
5. Describe what you changed and how you tested it.

## Development notes

- `main.py` — Kivy `App` with su/atproxy/iptables logic and logging.
- `atproxy.kv` — declarative portrait UI layout.
- `bin/atproxy` — bundled ARM64 atproxy binary (do not modify; updates come
  from https://github.com/tonghuaroot/atproxy).
- Build with Buildozer in WSL2 Ubuntu: see README.md.

By contributing, you agree that your contributions are licensed under the
MIT License (see LICENSE).