# ChessLens development

- Use `ChessLens.py` as the single desktop entry point. Its private capture-helper argument launches the Wayland child. Keep the KDE launcher and XWayland overlay compatible.
- Use offline boards and permitted practice only. Keep input control, automated play, competitive assistance and anti-cheat work outside the application.
- Treat pixels as piece-placement observations. Derive move-state metadata from a confirmed start and legal history. Invalidate analysis on stale, incomplete, ambiguous or illegal observations and validate results again in the GUI.
- Keep runtime state local. Leave virtual environments, Stockfish downloads, screenshots, recordings, credentials and calibration profiles outside Git.
- Run `.venv/bin/python -m unittest discover -s tests -v` with changes. Benchmark comparable inputs with `tools/benchmark.py`, and label live, replay and proxy metrics accurately.
- Record user-facing changes in CHANGELOG.md. Update the architecture and benchmark notes where behavior or measurement scope changes.
