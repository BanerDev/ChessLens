# ChessLens

ChessLens analyses an offline chess board visible on your KDE desktop. It uses local screen capture, calibrated piece recognition and Stockfish. Use it for offline chess, position analysis and practice or bot games that explicitly permit assistance.

## Launch on KDE Wayland

Start **ChessLens** from the KDE application launcher or run `./ChessLens.py` from the project directory. The entry point uses the project’s `.venv` when present.

1. Open a new standard chess game at its starting position. Use a board theme with sufficiently saturated square colours and distinguishable light and dark pieces.
2. Choose **Select Region**, then drag roughly around the playable 8 × 8 board. A small margin is fine. Approve sharing the full monitor in KDE. ChessLens finds the checkerboard grid inside that area and uses the detected bounds for capture and highlights.
3. Keep the board still while ChessLens checks the orientation and calibrates. The profile is stored locally in `piece_templates.npy`. If you start on the Black side after White moved, ChessLens may identify a unique candidate. Confirm it only when the move list shows that it was the sole move.
4. Choose **Start Analysis** or press **Ctrl+Alt+A**. Click-through highlights appear during the detected player’s verified turn. Stopping analysis leaves board tracking active.
5. Use **Select Region** again when starting a genuinely new game. During an ongoing game, tracking can recover from a temporary obstruction once it sees the last verified board or a unique legal continuation.

The capture path supports a single monitor at 100% scaling. A new selection establishes a new tracking session. Show the genuine starting position or use the checked one-move opening flow on Black’s side. Any later position needs observed history because pixels alone cannot establish castling rights, en passant or counters. ChessLens retains legal history through turns, castling-right changes, en passant and promotions, and stops recommending moves when a game ends.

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
