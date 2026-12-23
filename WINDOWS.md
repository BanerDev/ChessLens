# Porting ChessLens to Windows

The desktop app currently targets KDE on Linux. Start with the completed-game reader. It exercises real chess logic without needing screen access, Qt, OCR or an engine.

## First test in PowerShell

From the repository root with Python 3.12 installed and the Python launcher available, run

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install "python-chess>=1.999"
.\.venv\Scripts\python.exe -m unittest discover -s tests -p "test_game_review.py" -v
```

Look for `OK`. Read [test_game_review.py](tests/test_game_review.py) alongside [game_review.py](game_review.py) and [tracker.py](tracker.py). Try loading a finished PGN and displaying the FEN for a selected ply. Keep the full legal history. Identical piece layouts can have different castling rights or different players to move.

## Bring up the desktop in stages

Install the remaining shared dependencies in the same environment.

```powershell
.\.venv\Scripts\python.exe -m pip install "numpy>=2.0" "opencv-python>=4.10" "PySide6>=6.8"
```

1. **Open the window.** Keep [ChessLens.py](ChessLens.py) as the entry point. On Windows, let Qt choose its native platform and use the environment's Scripts directory. Isolate [shortcuts.py](shortcuts.py) before importing [desktop.py](desktop.py). Its module-level `os.getuid()` and KDE portal registration are Linux-specific. Start with an in-window shortcut and defer global registration and single-instance toggling.
2. **Test with a static board.** Feed a local image of a standard starting position through [board_alignment.py](board_alignment.py) and [recognition.py](recognition.py). Check both orientations and all four board corners against `desktop.square_rect`. Generate a fresh calibration for the theme. Keep calibration in a writable per-user directory.
3. **Connect capture.** Separate the packet constants from [wayland_capture.py](wayland_capture.py). Prototype a native Windows capture source or try Qt's QScreenCapture without the Wayland settings. In [capture.py](capture.py), replace the pipe polling via `select.select` with a reader thread and a bounded queue. Preserve the existing FrameStream format if keeping the helper process. Test partial packets, stale frames and capture loss. Clear old highlights whenever the position becomes uncertain.
4. **Check scaling.** Start with one screen at 100%. Verify the overlay is click-through and that its tint does not alter recognition. Before supporting higher scaling, map capture pixels to Qt coordinates and repeat at 125% and 150%.
5. **Add analysis and OCR last.** Set `$env:CHESSLENS_STOCKFISH` to the full path of a separately installed Windows Stockfish executable. See [practice_engine.py](practice_engine.py). For screen review, install Tesseract with English data on PATH and check [screen_moves.py](screen_moves.py). Preserve completed-game and permitted bot checks. Use offline boards and explicitly permitted practice only.

Run the full suite after adapting the desktop imports.

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

Some tests skip without local screenshots or calibration. Use synthetic inputs first and verify real capture, monitor scaling and overlay placement on Windows separately. See [ARCHITECTURE.md](ARCHITECTURE.md) for the Linux design and [BENCHMARKS.md](BENCHMARKS.md) for measurement limits.
