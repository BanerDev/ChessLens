# Benchmarks

## Baseline

Measured on 11 December 2026 on Arch Linux, Intel i5-10400F, Qt 6.12.1, NumPy 2.5.5, OpenCV 5.1.0 and bundled Stockfish 19 (2 threads, 64 MiB hash, requested 100 ms search). Replay used the existing local 512 × 512 calibration image and profile. Overlay measurements use an offscreen Qt raster widget. The replay only exercises the parent Python process.

Run from the project root with `.venv/bin/python tools/benchmark.py --baseline`. The benchmark reads the original implementation from the `baseline` Git tag. The ignored local image and profile can be supplied explicitly with `--frame` and `--profile`.

| Stage | Baseline median | Baseline p95 |
| --- | ---: | ---: |
| QImage crop, smooth scale, BGR conversion and byte copy | 0.998 ms | 1.165 ms |
| Overlay tint preprocessing | 0.097 ms | 0.117 ms |
| Full recognition | 15.297 ms | 15.708 ms |
| Tracking from initial board through two plies | 14.789 ms | 15.457 ms |
| Offscreen overlay raster | 0.151 ms | 0.159 ms |
| Warm Stockfish response | 101.038 ms | 101.541 ms |
| Serial offline stage proxy | 133.038 ms | 133.623 ms |

The idle parent process used 0.4% of one core and 155.5 MiB RSS. The 30 Hz replay achieved 29.9 iterations/s at 46.1% of one core and 160.3 MiB RSS. Parent peak RSS across the complete benchmark was 358.1 MiB.

Native capture FPS, source-to-callback latency, compositor paint latency, integrated idle and active CPU/RSS, and physical screen-to-overlay latency require a live KDE capture session. Replay throughput and the serial stage proxy measure local computations and exclude compositor delivery and the real-time settling window.

## Final paired replay

The final harness added an explicit 15% opacity tint fixture, an unchanged-frame run, and a two-changed-tile run. Both implementations used the same frame, profile, machine and Stockfish configuration. Each cell shows median / p95.

| Stage | Baseline | Final |
| --- | ---: | ---: |
| QImage crop, scale, conversion and copy | 0.893 / 1.063 ms | 0.933 / 1.125 ms |
| Tint preprocessing at 15% captured opacity | 0.274 / 0.345 ms | 0.298 / 0.354 ms |
| Full recognition on the clean frame | 15.635 / 16.906 ms | 3.682 / 4.611 ms |
| Steady frame recognition | 15.491 / 15.638 ms | 0.239 / 0.338 ms |
| Recognition with two changed tiles | 15.335 / 15.710 ms | 0.642 / 0.813 ms |
| Tracking from the starting board through two plies | 14.572 / 17.521 ms | 2.659 / 3.060 ms |
| Offscreen overlay raster | 0.161 / 0.181 ms | 0.073 / 0.083 ms |
| Warm Stockfish response | 100.993 / 101.575 ms | 101.231 / 102.416 ms |
| Serial offline stage proxy | 133.139 / 136.501 ms | 111.434 / 114.966 ms |

Both 30 Hz steady-frame replays ran at 29.9 iterations/s. CPU fell from 51.9% to 1.6% of one core. Parent RSS was 161.9 MiB at baseline and 165.6 MiB after the changes. Idle CPU was 0.4% on both and RSS was 155.6 MiB at baseline and 155.5 MiB after the changes. Replay CPU excludes the capture helper and Stockfish.

## Live KDE smoke benchmark

The portal shared HDMI-A-1 at 2560 × 1440, 144 Hz and 100% scaling. The test drew the locally recorded starting-board image into a 512 × 512 offline Qt window, then scripted `e2e4` and `e7e5` by swapping the corresponding rendered tiles. No interactive chess client was involved. The run used real PipeWire frames, the region selector and the normal Stockfish/overlay path.

The diagnostic run reproduced changing classifications and zero-unknown uncertainty as the application’s own highlight faded in. The dark and light board backgrounds blended with the highlight at fractional opacity. In the live verification after the fix, the board tracked both moves and the replacement highlight held through the end of the run.

| Live measurement | Observed |
| --- | ---: |
| Delivered frames after startup | 24.9–25.7 FPS |
| Frame preparation, one-second means | 5.9–6.9 ms |
| Qt frame callback through parent delivery, one-second means | 6.4–7.5 ms |
| Recognition including active tint removal, one-second means | 0.7–0.9 ms |
| Tracking, one-second means | 0.0–0.2 ms |
| Warm Stockfish search seen in the UI | 101 ms |
| Warm highlight paint handler, one sample | 0.05 ms |
| Fixture board paint to warm highlight paint, one sample | 295.9 ms |

CPU samples are percentages of one core. The idle main process was about 1% CPU and 163 MiB RSS. In steady capture with a visible move, the UI was about 5–7% CPU and 176 MiB RSS. The Qt capture helper was about 19–20% CPU and 493 MiB RSS. Stockfish was idle between requests and used about 333 MiB RSS after warm-up. In the 0.85 s sampling interval that included the second search, the UI/helper/engine used 9%, 19% and 22% of a core respectively. Each RSS is per process and can include shared pages. The harness’s offline Qt fixture was part of the UI process.

The live figures are from a short verification run on one theme. Paint timestamps exclude display scanout. Callback timing excludes source-to-callback delay. The board-to-highlight value includes the compositor, fresh-frame settling and the engine search. The untouched baseline was benchmarked through offline replay.

## v1.0 stability pass

The same 30 Hz replay compared v1.0 with the prior audited version. The release recognizer skips exact repeats, uses a packed pixel comparison and runs OpenCV with one worker thread. No capture or engine setting changed.

| Stage | Prior median | v1.0 median | v1.0 p95 |
| --- | ---: | ---: | ---: |
| Full recognition | 3.682 ms | 3.826 ms | 4.197 ms |
| Steady frame recognition | 0.239 ms | 0.106 ms | 0.126 ms |
| Recognition with two changed tiles | 0.642 ms | 0.514 ms | 0.576 ms |
| Tracking from the starting board through two plies | 2.659 ms | 2.738 ms | 2.977 ms |
| Warm Stockfish response | 101.231 ms | 100.927 ms | 101.663 ms |

The v1.0 replay sustained 29.9 iterations/s at 0.9% of one core and 165.0 MiB RSS. The previous steady-frame run used 1.6% and 165.6 MiB. Idle replay-process CPU remained 0.4%. Replay excludes PipeWire and Stockfish resource usage.

A second live KDE run used the offline board from Black’s perspective with a fresh calibration path. The two physical Ctrl+Alt+A presses started and stopped analysis. ChessLens tracked `e2e4` and `e7e5`, showed a response only on Black’s turn, and removed the highlight during White’s turn and after stopping. The capture worker shut down cleanly. Delivered capture remained near 25 FPS. This smoke run preceded the last OpenCV tuning. The final performance figures above come from offline replay.

## Post-v1.0 KDE alignment validation

The user’s Black-side board at the starting position after `1.d4` was captured through KDE ScreenCast on HDMI-A-1, at 2560 × 1440, 144 Hz and 100% scaling. The native checkerboard was 1216 × 1216 pixels at desktop coordinates (513, 151). Resizing the unrefined diagnostic rectangle to 512 × 512 produced 14–15 unknown squares under the saved v1.0 recognizer. Cropping to the checkerboard first reduced that count to zero. v1.0 still did not identify the orientation because its initial reference only accepted the unchanged starting diagram.

In the live repair test, the user selected a different rough rectangle. ChessLens recovered the same board bounds, indicated Black, and waited for confirmation of the one-move history. After confirmation it painted `g8f6` using 152-pixel cells. The user confirmed that both highlights landed on the correct squares. ChessLens tracked the practice game through `9...Nbd7`. When something covered the board or it left the selected region, recommendations stopped.

A separate offline board renderer used the piece appearance from the user’s capture and displayed a 1216 × 1216 board on the same KDE desktop. The capture, alignment, recognition, tracking and overlay path verified 73 positions across a complete castling-and-capture game in each orientation, an en passant sequence, and an underpromotion with capture. Native geometry matched the renderer throughout the successful run. An earlier run identified a near-square false match during portal startup. Aspect checks and agreement across two probes were added before the successful run.

The alignment regression also covers sizes 352, 512, 799, 1216 and 1217, checking all 64 squares in both orientations. The optional board-only fixture runs with `CHESSLENS_BLACK_CAPTURE=/path/to/capture.png .venv/bin/python -m unittest discover -s tests -v`. The user’s image remains outside Git.

## Consecutive games in one KDE capture session

A live replay on HDMI-A-1 used the practice-board appearance from the earlier capture. ChessLens completed a White-view game and a Black-view game, a total of 13 verified positions, with one screen-sharing approval and one capture worker. Both games reached checkmate and cleared the overlay. The board moved from (700, 165) to (1010, 320) and shrank from 896 × 896 to 640 × 640 inside the same saved selection. Before the second game's first move, analysis was paused. It was re-enabled on Black's turn from the already verified FEN. The automated control-window test checks the same path, temporary grid loss and recovery, and reuses one engine. Separate tests reopen the saved selection from Qt settings.

## Mid-game highlight regression

A live Black-side practice trace reproduced repeated loss of the recommendation after `Kxd8` was highlighted. The destination was already coloured by the practice board's last-move marker. The previous tint correction used only the standard checkerboard colour and left the ChessLens overlay in the recognition input, making the queen on d8 look absent or uncertain. The correction now estimates opacity using the last unobscured background of that square, and applies the inverse transform to the current frame.

An offline replay used 77 verified positions from that live trace and the previously captured piece appearance. Across 114 frames with highlights rendered at three fade levels, the previous processing misread 24 and the corrected processing misread zero. A separate complete-game replay in both orientations deliberately overlapped ChessLens highlights with last-move colours. It reduced misreads from 39 to zero across 45 overlap frames.

## Bot tracking repair

The offline fixture benchmark measured 2.66 ms median and 2.87 ms p95 for tracking the start and two plies. Warm Stockfish response was 100.98 ms median. The steady-frame replay sustained 29.9 iterations/s at a 30 Hz target. These measurements exclude live Wayland capture and sidebar OCR.
