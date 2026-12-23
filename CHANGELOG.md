# Changelog

## Unreleased · v1.0 stability repair

- Added a [Windows porting guide](WINDOWS.md) with a standalone PGN test and a map of desktop dependencies.
- Keep verified Play Bots history when the sidebar scrolls or changes. Reconcile a premove and reply seen together when the legal sequence is unique. Refresh engine analysis when capture resumes on the same position after its previous result expired.
- Start Analysis defaults to full-monitor review. It reads completed-game move lists and verified Chess.com Play Bots pages locally, and checks the reconstructed position against the board before requesting analysis. OCR rank alternatives are checked against the rendered digits and ruled out by legal replay.

- Refine rough selections against the native 8 × 8 grid before recognition. Share those bounds with the click-through overlay.
- Require initial orientation to agree with visible piece colours. Allow Black to attach after a unique first White move once the user verifies the actual move list.
- Distinguish foreground movement from board background changes. Continue to suppress analysis while the board or history is uncertain.
- Added native-size alignment and opening regressions, including an opt-in replay of the user’s captured Black-side board.
- Remember the verified selection across restarts. Detect a verified new game in the same capture session, release completed move history, and preserve the analysis toggle. Recover a shifted or resized grid within the saved area.
- Remove ChessLens’s highlight tint over a practice board’s last-move colour without losing the underlying piece or restarting analysis.

- Review a completed game at a matched or explicitly selected PGN ply. Recover side to move, castling rights, en passant eligibility, counters and the move stack from the exported record.

## v1.0 · 2026-12-11

- Reduced the interface to Select Region and Start/Stop Analysis. Calibration runs automatically on the initial board when a usable saved profile is unavailable.
- Retained complete game history through both orientations and passed it to Stockfish. Recorded six-field FEN, displayed checks and terminal results, and suppressed recommendations after capture loss.
- Reduced steady-frame recognition work and limited OpenCV to one worker thread for board-sized operations.
- Verified full-game replays in both orientations, every square mapping, all castlings and promotions, en passant, captures, terminal states and the KDE launch and shortcut paths.

## 2026-12-11

- Preserved the original application under the `baseline` Git tag and recorded the engineering audit and benchmark baseline.
- Consolidated desktop launch, capture, recognition, tracking, engine processing and shortcut handling into one entry point and distinct modules.
- Required a verified starting position, distinct fresh observations and unique legal move history. Added capture expiry, motion handling, bounded recovery and explicit new-game reset.
- Added calibrated tile caching, guarded full-square overlay highlights and request-revision checks for persistent Stockfish.
- Updated the compact dark-red interface and preserved the KDE launcher, screen selector, automatic orientation and Ctrl+Alt+A.
- Added automated regression tests, an offline position fixture and replay benchmarks.
