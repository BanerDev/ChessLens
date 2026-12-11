# Development roadmap

1. **P0 — Position integrity (implemented).** Require an observed, stable starting board, then validate each transition against legal moves. Require fresh frame evidence, preserve game history, suppress unverified observations and discard invalidated engine results.
2. **P0 — Capture and recovery (implemented).** Track packet age and stream failure, separate board pixels from overlay highlights, retain the last verified board for recovery, and expose an explicit new-game action.
3. **P1 — Performance and lifecycle (implemented).** Cache unchanged squares, search legal paths with board-state keys, bound capture throughput, keep Stockfish warm and release the capture/shortcut processes during teardown.
4. **P1 — Regression coverage and compact UI (implemented).** Verify synthetic and local replay data, both orientations, chess rules, coordinate mapping and engine cancellation. Preserve the KDE launch and shortcut paths.
5. **P2 — Broader live qualification.** The first KDE run confirmed a warm board-to-overlay result, an empty XWayland input region and KDE shortcut registration. Expand validation to Black orientation, shortcut activation and multiple themes. Add multi-monitor and HiDPI support once capture metadata identifies the shared output unambiguously.
6. **P2 — Recognition corpus.** Record labelled sequences for additional board and piece themes, maintain privacy-safe fixtures, and use false-positive rates to tune calibration and confidence thresholds.
