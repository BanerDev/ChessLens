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
