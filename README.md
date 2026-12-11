# ChessLens

ChessLens analyses an offline chess board visible on your KDE desktop. It uses local screen capture, calibrated piece recognition and Stockfish. Use it for offline chess, position analysis and practice or bot games that explicitly permit assistance.

## Launch on KDE Wayland

Start **ChessLens** from the KDE application launcher or run `./ChessLens.py` from the project directory. The entry point uses the project’s `.venv` when present.

1. Open a new standard chess game at its starting position. Use a board theme with sufficiently saturated square colours and distinguishable light and dark pieces.
2. Choose **Select Region**, then drag roughly around the playable 8 × 8 board. A small margin is fine. Approve sharing the full monitor in KDE. ChessLens finds the checkerboard grid inside that area and uses the detected bounds for capture and highlights.
3. Keep the board still while ChessLens checks the orientation and calibrates. The profile is stored locally in `piece_templates.npy`. If you start on the Black side after White moved, ChessLens may identify a unique candidate. Confirm it only when the move list shows that it was the sole move.
4. Choose **Start Analysis** or press **Ctrl+Alt+A**. Click-through highlights appear during the detected player’s verified turn. Stopping analysis leaves board tracking active.
5. Keep the same selection between games. ChessLens clears the highlight at game over and waits for a verified opening. It keeps your analysis setting and follows a board that moves or changes size inside the selected area. Use **Select Region** again if it cannot locate the board there.

ChessLens remembers the last verified selection and offers it to KDE again on launch. KDE may ask for fresh sharing permission. The capture path supports a single monitor at 100% scaling. Resetting to a genuine starting position after a detected ending or an irreversible change begins the next game. Resignations, clock results, and agreed draws are outside the board pixels. If a position could simply be a legal return to the starting diagram, ChessLens preserves the observed history. Later diagrams need observed history to establish castling rights, en passant, and counters. ChessLens retains legal history through turns, castling-right changes, en passant and promotions, and stops recommending moves when a game ends.

## Install or repair the launch environment

Use the existing project environment or create one with `python -m venv .venv`, then run `.venv/bin/python -m pip install -r requirements.txt`. KDE needs an XWayland display, the ScreenCast and GlobalShortcuts desktop portals, and PipeWire. Stockfish 19 was tested. ChessLens uses the bundled executable when present, then searches `PATH`. Use `CHESSLENS_STOCKFISH=/absolute/path/to/stockfish ./ChessLens.py` for another installation.

The existing per-user `ChessLens.desktop` entry points at the project’s executable. On a fresh checkout, create `ChessLens.desktop` in the per-user applications directory under `${XDG_DATA_HOME:-$HOME/.local/share}` with these fields and the full checkout path. Keep the desktop-file basename `ChessLens` so the shortcut portal can identify the application.

```ini
[Desktop Entry]
Name=ChessLens
Exec=/absolute/path/to/ChessLens/ChessLens.py
Type=Application
Icon=applications-games
Terminal=false
Categories=Game;
```

If KDE assigns a different trigger, adjust it in KDE’s shortcut settings. `./ChessLens.py --toggle` also toggles an already running instance through a local user-only socket.

## Develop and test

```sh
.venv/bin/python -m unittest discover -s tests -v
.venv/bin/python tools/benchmark.py --baseline
.venv/bin/python tools/benchmark.py
```

The replay benchmark uses local ignored frame and calibration files. See [BENCHMARKS.md](BENCHMARKS.md) for inputs and measurement limits, [ARCHITECTURE.md](ARCHITECTURE.md) for the engineering audit and [DEVELOPMENT_ROADMAP.md](DEVELOPMENT_ROADMAP.md) for priorities.
