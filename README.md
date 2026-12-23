# ChessLens

ChessLens analyses an offline chess board visible on your KDE desktop. It uses local screen capture, calibrated piece recognition and Stockfish. Use it for offline chess, position analysis and practice or bot games that explicitly permit assistance.

**Developing on Windows?** Start with the [Windows porting guide](WINDOWS.md). The desktop app currently targets Linux with KDE.

## Scan a Chess.com review or bot game

1. Open **Play Bots** with the browser address and move list visible, or open a finished game with the move list visible from move 1 through the result. Dismiss any popup covering the board.
2. Click **Start Analysis** and share the full monitor when KDE prompts. ChessLens minimizes its controls, finds the grid, reads the move list and checks the reconstructed position against the board.
3. Use **Ctrl+Alt+A** to toggle analysis. If history is ambiguous, try the PGN fallback below.

Screen review runs Tesseract locally and needs its English or Afrikaans language data. It requires a readable two-column move list and a saved calibration for the board theme. To calibrate a new theme, briefly show its standard starting board. The scanner checks for the Chess.com computer-game address and the Play Bots heading before using an unfinished move list. It verifies the latest bot-game position against the board and shows a move on the player’s turn. After verification, the first move can scroll out of view. ChessLens follows the board through a premove and reply if their legal sequence is unique. If it misses more moves and cannot verify the position, it waits for a matching move list or a verified new start. Other screen reviews require a completed-game result. [Chess.com Fair Play Policy](https://www.chess.com/legal/fair-play)

## Practice using a selected region on KDE Wayland

Start **ChessLens** from the KDE application launcher or run `./ChessLens.py` from the project directory. The entry point uses the project’s `.venv` when present.

1. Open a new standard chess game at its starting position. Use a board theme with sufficiently saturated square colours and distinguishable light and dark pieces.
2. Choose **Select Region**, then drag roughly around the playable 8 × 8 board. A small margin is fine. Approve sharing the full monitor in KDE. ChessLens finds the checkerboard grid inside that area and uses the detected bounds for capture and highlights.
3. Keep the board still while ChessLens checks the orientation and calibrates. The profile is stored locally in `piece_templates.npy`. If you start on the Black side after White moved, ChessLens may identify a unique candidate. Confirm it only when the move list shows that it was the sole move.
4. Choose **Start Analysis** or press **Ctrl+Alt+A**. Click-through highlights appear during the detected player’s verified turn. Stopping analysis leaves board tracking active.
5. Keep the same selection between games. ChessLens clears the highlight at game over and waits for a verified opening. It keeps your analysis setting and follows a board that moves or changes size inside the selected area. Use **Select Region** again if it cannot locate the board there.

ChessLens remembers the last verified manual selection. Starting analysis from a newly opened window defaults to full-monitor screen review. KDE may ask for fresh sharing permission. The capture path supports a single monitor at 100% scaling. Resetting to a genuine starting position after a detected ending or an irreversible change begins the next game. Resignations, clock results, and agreed draws are outside the board pixels. If a position could simply be a legal return to the starting diagram, ChessLens preserves the observed history. Later diagrams need observed history to establish castling rights, en passant, and counters. ChessLens retains legal history through turns, castling-right changes, en passant and promotions, and stops recommending moves when a game ends.

## Review from a PGN when the list is unreadable or incomplete

1. Open the finished game’s Analysis board, close any result popup that covers the board, and use **Share → PGN → Download**. [Chess.com PGN export instructions](https://support.chess.com/en/articles/8705305-how-do-i-get-a-pgn-of-my-game)
2. In ChessLens, press **Ctrl+O** and open the downloaded PGN. Choose automatic matching or select the exact move. Use an exact move when the same piece placement appears more than once.
3. Display the position on the review board and choose **Start Analysis**. ChessLens replays the PGN from its supplied starting position, matches all pieces in either orientation, and uses the FEN and move history for the matched point. You can step through the recorded game while using automatic matching.
4. Press **Esc** in ChessLens to leave review mode.

Use the same board and piece theme as your saved calibration. If the theme has no saved calibration, show the standard starting board briefly, then return to the review position. This workflow uses an explicitly imported completed-game record. Chess.com prohibits engine assistance during games against other users. [Chess.com Fair Play Policy](https://www.chess.com/legal/fair-play)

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
