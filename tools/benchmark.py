"""Repeatable offline benchmark. Run with the project's Python environment."""
import argparse
import os
from pathlib import Path
import resource
import statistics
import subprocess
import sys
import time
from types import ModuleType

import chess
import chess.engine
import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ["QT_QPA_PLATFORM"] = "offscreen"

from PySide6.QtCore import QRect, Qt
from PySide6.QtGui import QImage
from PySide6.QtWidgets import QApplication


def load_application(baseline):
    if baseline:
        source = subprocess.check_output(
            ["git", "show", "baseline:ChessLens.py"], cwd=ROOT, text=True
        )
        module = ModuleType("baseline")
        module.__file__ = str(ROOT / "ChessLens.py")
        start = source.index("import numpy as np\n")
        end = source.index('\nif "--toggle" in sys.argv:')
        exec(compile(source[start:end], module.__file__, "exec"), module.__dict__)
        return module

    import desktop
    import recognition
    import tracker
    cv2.setNumThreads(1)
    module = ModuleType("head")
    module.Overlay = desktop.Overlay
    module.BoardRecognizer = recognition.BoardRecognizer
    module.PositionTracker = tracker.PositionTracker
    module.remove_overlay_tints = recognition.remove_overlay_tints
    return module


def timed(label, operation, repetitions):
    values = []
    for _ in range(repetitions):
        start = time.perf_counter_ns()
        operation()
        values.append((time.perf_counter_ns() - start) / 1e6)
    p95 = statistics.quantiles(values, n=100, method="inclusive")[94]
    print(f"{label}: median {statistics.median(values):.3f} ms, p95 {p95:.3f} ms")


def utilisation(label, operation, seconds=2.0):
    start = time.monotonic()
    cpu = time.process_time()
    count = 0
    while time.monotonic() - start < seconds:
        operation()
        count += 1
    elapsed = time.monotonic() - start
    cpu_pct = 100 * (time.process_time() - cpu) / elapsed
    resident = int(Path("/proc/self/statm").read_text().split()[1]) * os.sysconf("SC_PAGE_SIZE")
    print(f"{label}: {cpu_pct:.1f}% of one core, {resident / 2**20:.1f} MiB RSS, {count / elapsed:.1f} iterations/s")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", action="store_true")
    parser.add_argument("--frame", type=Path, default=ROOT / "calibration_debug.png")
    parser.add_argument("--profile", type=Path, default=ROOT / "piece_templates.npy")
    parser.add_argument("--stockfish", type=Path, default=ROOT / "engine/stockfish/stockfish-linux-x86-64-universal")
    args = parser.parse_args()
    if args.baseline:
        app = QApplication([])
        module = load_application(True)
    else:
        module = load_application(False)
        app = QApplication([])
    frame = cv2.imread(str(args.frame))
    if frame is None:
        parser.error("supply an offline 512×512 calibration fixture with --frame")
    recognizer = module.BoardRecognizer.load(args.profile)
    overlay = module.Overlay(QRect(0, 0, 512, 512))
    overlay.set_move("e2e4")
    overlay.show()
    app.processEvents()
    image = QImage(2560, 1440, QImage.Format.Format_RGB32)
    image.fill(Qt.GlobalColor.black)
    board = chess.Board()
    board.push_uci("e2e4")
    board.push_uci("e7e5")
    placement = board.board_fen()

    def prepare():
        return image.copy(80, 80, 900, 900).scaled(
            512, 512, Qt.AspectRatioMode.IgnoreAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        ).convertToFormat(QImage.Format.Format_BGR888).bits().tobytes()

    def track():
        tracker = module.PositionTracker()
        if args.baseline:
            tracker._observe_confirmed(chess.STARTING_BOARD_FEN)
            return tracker._observe_confirmed(placement)
        tracker.observe(chess.STARTING_BOARD_FEN, captured_at=1.0)
        tracker.observe(chess.STARTING_BOARD_FEN, captured_at=1.1)
        tracker.observe(placement, captured_at=1.2)
        return tracker.observe(placement, captured_at=1.3)

    def process():
        return recognizer.read(module.remove_overlay_tints(frame))

    print(f"Fixture placement: {process()}")
    utilisation("Idle Qt process", lambda: (app.processEvents(), time.sleep(0.01)))
    timed("Qt crop/scale/convert/copy", prepare, 200)
    tinted = frame.copy()
    highlights = ((6, 4, (255, 255, 0)), (4, 4, (255, 0, 255)))
    for row, column, colour in highlights:
        tile = tinted[row * 64:(row + 1) * 64, column * 64:(column + 1) * 64]
        tile[:] = np.rint(tile * 0.85 + np.array(colour) * 0.15)

    def tint():
        return (module.remove_overlay_tints(tinted) if args.baseline
                else module.remove_overlay_tints(tinted, highlights))

    timed("Overlay tint preprocessing (15% alpha)", tint, 200)
    def full_recognition():
        if not args.baseline:
            recognizer.previous = None
        return process()

    timed("Recognition including tint (full)", full_recognition, 150)
    timed("Recognition including tint (steady frame)", process, 150)
    changed = frame.copy()
    changed[256:320, 256:320] = frame[384:448, 256:320]
    changed[384:448, 256:320] = frame[256:320, 256:320]

    def changed_squares():
        recognizer.read(frame)
        started = time.perf_counter_ns()
        recognizer.read(changed)
        return (time.perf_counter_ns() - started) / 1e6

    incremental = [changed_squares() for _ in range(150)]
    print(f"Recognition (two changed tiles): median {statistics.median(incremental):.3f} ms, "
          f"p95 {statistics.quantiles(incremental, n=100, method='inclusive')[94]:.3f} ms")
    timed("Tracking (initial + two plies)", track, 150)
    timed("Offscreen overlay render", overlay.grab, 150)
    utilisation("Replay at a 30 Hz target", lambda: (
        (started := time.perf_counter()), process(),
        time.sleep(max(0, 1 / 30 - (time.perf_counter() - started))),
    ))
    engine = chess.engine.SimpleEngine.popen_uci(str(args.stockfish), timeout=3)
    try:
        engine.configure({"Threads": 2, "Hash": 64})
        search = lambda: engine.analyse(board, chess.engine.Limit(time=0.1))
        search()
        timed("Warm Stockfish response", search, 15)
        timed("Offline pipeline (stage proxy, no settling or desktop capture)",
              lambda: (prepare(), full_recognition(), track(), search(), overlay.grab()), 15)
    finally:
        engine.quit()
    print(f"Parent peak RSS: {resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024:.1f} MiB")


if __name__ == "__main__":
    main()
