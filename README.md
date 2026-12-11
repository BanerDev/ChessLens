# ChessLens

ChessLens analyses an offline chess board visible on your KDE desktop. It uses local screen capture, calibrated piece recognition and Stockfish. Use it for offline chess, position analysis and practice or bot games that explicitly permit assistance.

## Launch on KDE Wayland

Start **ChessLens** from the KDE application launcher or run `./ChessLens.py` from the project directory. The entry point uses the project’s `.venv` when present.

1. Open a standard chess game in its initial position. Use a board theme with saturated square colours and distinguishable light and dark pieces.
2. Choose **Select Region**, then drag around the playable 8 × 8 board. Keep labels, margins and side panels outside the region. Approve sharing the same monitor in the KDE dialog.
3. Choose **Calibrate** on a clear starting board if you have no saved profile or changed themes. The calibration is saved locally in `piece_templates.npy`. ChessLens determines whether White or Black is at the bottom.
4. Choose **Start Analysis** or press **Ctrl+Alt+A** when KDE has assigned it. Click-through highlights appear when a verified position is on your turn. Stopping analysis leaves board tracking active.
5. Use **New Game** when the standard starting board is visible in a new game. When tracking pauses, show the last verified position or a uniquely reachable continuation. The next clear, stable observation can restore analysis automatically.

The capture path supports a single monitor at 100% scaling. The position tracker starts from a verified standard starting position, then retains side to move, castling rights, en passant, and move counters from history. For a practice position from a later point in a game, replay the preceding moves from the starting position. Engine output is suppressed until ChessLens can verify the board and the player’s turn.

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
