# Architecture and engineering audit

## Runtime

| Component | Responsibility |
| --- | --- |
| `ChessLens.py` | Single launch dispatch into the Qt desktop or private capture child. |
| `desktop.py` | Qt main thread. Owns the region selector, controls, click-through overlay and result consumption. Uses XWayland to position the overlay. |
| `wayland_capture.py` | Separate Qt process using native Wayland, FFmpeg, the KDE ScreenCast portal and PipeWire. Searches a padded native-pixel crop using `board_alignment.py`. Sends each 512 × 512 BGR board with the confirmed native rectangle and a timestamp. |
| `capture.py` | QThread that drains capture packets, keeps the latest complete frame and owns calibration, orientation and tracking state. |
| `recognition.py` | Compensates capture-visible highlight colours, extracts per-tile foreground features and classifies changed squares against the local profile. Resolves orientation against a confirmed placement. |
| `tracker.py` | Confirms settled observations using fresh frames and legal chess history. Searches one- and two-ply continuations and accepts a unique path. |
| `practice_engine.py` | Condition-driven thread managing a persistent Stockfish UCI child. Validates FEN, validates the returned move and versions every analysis request. |
| `shortcuts.py` | Registers a host identity and the global shortcut on the same session D-Bus connection. The local socket provides an alternate toggle entry. |

Wayland screen selection is controlled by the KDE portal. The helper requires the captured raster dimensions to match the single 100%-scale screen reported by XWayland. Grid bounds are inferred from seven internal transitions in each direction and checked against alternating tile colours. Two capture probes must agree before the native rectangle is published. Both the recognizer crop and XWayland overlay use this rectangle. If the grid moves or changes size, capture can search the rest of the saved area while keeping the existing move history. The GUI stores only the verified rough selection and monitor identity in Qt settings. On restart it reopens capture for that area through the KDE portal, with a fresh tracker. The Qt ScreenCast API requires PipeWire, and the crop coordinates correspond to the output explicitly shared there. [Qt Multimedia on Linux](https://doc.qt.io/qt-6.8/qtmultimedia-linux.html)

## Original implementation findings

| Area | Finding and evidence |
| --- | --- |
| Project layout | KDE launched the monolithic `ChessLens.py`. The parallel `main.py` and similarly named helper files were older implementations. Historical stage files and the vendor Stockfish tree were separate from the active application. |
| Capture and timestamps | The receiver decoded the latest complete packet but could repeatedly recognise the same retained frame between reads. A replay confirmed a move after waiting 90 ms and submitting the same capture again. A running process with stalled frame delivery could keep an old result visible. |
| Tracker and FEN | Zero unknown squares meant all squares had received labels. Legal validation could still reject the placement. Orientation heuristics seeded a synthetic starting observation, and the one-unknown resolver could fill a missing square from a legal path. A placement matching the starting diagram reset tracked metadata even when a game had legally returned to it. |
| Tracking costs | The two-ply loop serialised every trial board to a FEN placement string. The change detector compared subsampled adjacent frames, allowing gradual motion below the per-frame threshold to evade detection. |
| Orientation and calibration | Approximate back-rank matches could change orientation mid-game. Calibration derived labels from occupancy and did not require an explicit user assertion that the board was at the standard starting position. Local debug screenshots could be written inside the frame loop. |
| Overlay | Full-square cyan and magenta fills were included in captured pixels. Their inverse transform guessed from absolute channel thresholds. The visual pipeline could classify a tinted tile confidently but incorrectly. A live replay reproduced this when KWin faded the overlay through opacities below the nominal 35%. The new worker uses the GUI’s current and recently cleared highlight squares and estimates each captured tint from the tile background. |
| Engine and worker races | Stockfish was already persistent. The engine thread checked a condition revision before emitting text, while the GUI accepted queued text without a matching request identity. Stop, reselection or restarting analysis could therefore race delivery. |
| Region geometry | The selector supplied global logical coordinates while the helper expected a physical crop within the chosen screen. One 100%-scaled output makes that mapping explicit. |
| Cleanup | Region changes waited for the capture thread inside the UI event loop. The worker joined the engine before shutting down the capture process. The shortcut thread retained completed D-Bus requests. |

## Position and result integrity

A calibration profile is local data. ChessLens automatically reuses a compatible saved profile or checks a candidate calibration at the start of a capture. A replacement needs a standard initial board, distinct light and dark pieces, compatible foreground coverage, and confirmation on fresh, settled frames. Duplicate-piece classes are cross-checked against other starting squares before the profile is written atomically. Start each session on a genuine initial position. Pixel observations alone cannot distinguish a new game from a later return to the opening diagram. For Black after White’s first move, the tracker can offer a unique matching legal move from the initial position. It stays unverified until the user checks the actual move list. Initial orientation also needs independent visual evidence from the colours of the two back ranks.

Two or more fresh observations spanning at least 80 ms are required to confirm a changed or previously invalidated position. Significant foreground movement within a tile restarts confirmation. This uses the calibrated foreground feature, so changes confined to a square’s background do not by themselves unsettle the tracked position. An expired frame, uncertain labels, an illegal transition or multiple matching paths suppresses analysis. Recovery retains the previous verified board. The bounded two-ply search covers at most one missed intermediate position. A terminal position freezes the verified FEN and outcome while the tracker releases the completed move stack. The same capture worker then waits for a stable starting board and checks orientation again. An apparent opening reset is also accepted from an active game if an earlier pawn move or capture makes a legal return to the initial placement impossible. A reversible return preserves move history. Board pixels alone do not identify resignations, time forfeits or agreed draws.

The engine receives a complete FEN and an independent copy of the verified move stack on the detected player’s turn. FEN records an en passant target after a verified double pawn push and legality remains governed by python-chess. Terminal positions are displayed without a recommendation. The result carries its request revision and the GUI checks that it is still current. The 350 ms frame deadline gates late results. Stopping, resetting or changing position invalidates pending work. An XDG host registry call associates the desktop file with the same connection used to register Ctrl+Alt+A. [XDG Desktop Portal Registry](https://flatpak.github.io/xdg-desktop-portal/docs/doc-org.freedesktop.host.portal.Registry.html)

## Completed-game review

`game_review.py` indexes legal mainline positions from one explicitly imported completed PGN. The capture worker matches an unobstructed, settled piece placement in either orientation. A repeated placement requires an exact ply because the same diagram can have different castling rights, side to move, or counters. Stockfish receives the reconstructed board and move stack for the selected point. While a file is open, recommendations stay confined to positions in that file. Leaving review resets practice tracking to require fresh evidence.

## Remaining constraints

The pixel classifier is limited to calibrated themes, known pieces and square-aligned crops. Clock, move-list, and arbitrary diagram import are outside the current capture pipeline. Perspective distortion, display scaling and multiple shared outputs require explicit geometry support. Two-ply recovery is intentionally bounded. A long gap may require returning to a previously verified board or resetting at the next game. Capture age is timed from Qt’s callback, and does not include compositor-to-callback or monitor scanout.

In full-monitor bot practice, the capture helper fingerprints the address and Play Bots heading separately from the move panel. Each frame carries the current page evidence. A verified move-list replay seeds the legal tracker. The tracker can follow a unique one- or two-ply change while sidebar OCR is pending or the first row has scrolled out of view. Loss of page evidence clears the bot session.
