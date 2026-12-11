"""Frame transport and orchestration for a single selected board."""
from pathlib import Path
import math
import os
import select
import subprocess
import sys
from threading import Lock
import time

import numpy as np
from PySide6.QtCore import QThread, Signal

from practice_engine import PracticeEngine
from recognition import (BoardRecognizer, Orientation, calibration_is_black,
                         remove_overlay_tints, screen_square, OVERLAY_BGR,
                         START_POSITION, to_placement)
from tracker import PositionTracker, SETTLE_SECONDS, Tracking
from wayland_capture import BOARD_PIXELS, HEADER, MAX_FRAME_AGE, PACKET_BYTES

ROOT = Path(__file__).resolve().parent


class FrameStream:
    def __init__(self):
        self.buffer = bytearray()

    def receive(self, chunk):
        """Decode the newest complete packet, preserving a partial tail."""
        self.buffer.extend(chunk)
        count = len(self.buffer) // PACKET_BYTES
        if not count:
            return None, 0
        offset = (count - 1) * PACKET_BYTES
        packet = bytes(self.buffer[offset:offset + PACKET_BYTES])
        del self.buffer[:count * PACKET_BYTES]
        timestamp, prep_ms = HEADER.unpack_from(packet)
        frame = np.frombuffer(packet, dtype=np.uint8, offset=HEADER.size)
        return (timestamp, prep_ms, frame.reshape(BOARD_PIXELS, BOARD_PIXELS, 3)), count


class CaptureWorker(QThread):
    report = Signal(str)
    board_report = Signal(object, object, int)
    engine_report = Signal(object)

    def __init__(self, region):
        super().__init__()
        self.region = region
        self.pending_reset = None
        self.analysis_enabled = False
        self.analyzer = None
        self.control = Lock()
        self.overlay_current = ()
        self.overlay_recent = {}

    def set_analysis_enabled(self, enabled):
        with self.control:
            self.analysis_enabled = enabled
            if self.analyzer is not None:
                self.analyzer.set_enabled(enabled)

    def result_is_current(self, result):
        with self.control:
            return self.analyzer is not None and self.analyzer.is_current(result)

    def reset_position(self, *, calibrate=False):
        with self.control:
            if self.analyzer is not None:
                self.analyzer.submit(None)
            self.pending_reset = calibrate

    def set_overlay_move(self, move, black):
        with self.control:
            until = time.monotonic() + MAX_FRAME_AGE + 0.35
            for highlight in self.overlay_current:
                self.overlay_recent[highlight] = until
            self.overlay_current = (
                tuple((*screen_square(square, black), colour)
                      for square, colour in zip((move[:2], move[2:4]), OVERLAY_BGR))
                if move else ()
            )

    def visible_highlights(self, captured_at):
        with self.control:
            self.overlay_recent = {
                highlight: until for highlight, until in self.overlay_recent.items()
                if captured_at <= until
            }
            current_tiles = {highlight[:2] for highlight in self.overlay_current}
            recent = tuple(highlight for highlight in self.overlay_recent
                           if highlight[:2] not in current_tiles)
            return self.overlay_current + recent

    def run(self):
        process = None
        profile = ROOT / "piece_templates.npy"
        recognizer = None
        if profile.exists():
            try:
                recognizer = BoardRecognizer.load(profile)
            except (ValueError, OSError, EOFError) as error:
                self.report.emit(f"Saved calibration unavailable · {error}")

        stream = FrameStream()
        tracker = PositionTracker()
        orientation = Orientation()
        calibration_since = None
        calibration = False
        pending_calibration = None
        last_timestamp = -float("inf")
        expired = False
        last_status = None
        last_stats = time.monotonic()
        measurements = []
        received = 0
        analyzer = PracticeEngine(self.engine_report.emit)
        with self.control:
            self.analyzer = analyzer
            analyzer.set_enabled(self.analysis_enabled)

        def publish(status, unknown=0):
            nonlocal last_status
            details = (status, orientation.black, unknown)
            if details != last_status:
                last_status = details
                self.board_report.emit(*details)

        try:
            process = subprocess.Popen(
                [sys.executable, str(ROOT / "ChessLens.py"), "--capture-helper", *map(str, self.region)],
                stdout=subprocess.PIPE,
            )
            fd = process.stdout.fileno()
            self.report.emit("Share the selected monitor in KDE")
            publish(Tracking("Show the starting board" if recognizer else "Show the starting board, then select Calibrate"))

            while not self.isInterruptionRequested():
                ready, _, _ = select.select([fd], [], [], 0.025)
                now = time.monotonic()
                with self.control:
                    reset, self.pending_reset = self.pending_reset, None
                if reset is not None:
                    calibration = reset
                    tracker = PositionTracker()
                    orientation = Orientation()
                    last_status = None
                    pending_calibration = None
                    calibration_since = None
                    publish(Tracking("Calibrating starting board…" if calibration else "Show the starting board"))

                if not ready:
                    if last_timestamp != -float("inf") and now - last_timestamp > MAX_FRAME_AGE and not expired:
                        expired = True
                        analyzer.submit(None)
                        publish(tracker.invalidate("Capture stalled · waiting for fresh frames"))
                    continue

                chunk = os.read(fd, 1_048_576)
                if not chunk:
                    break
                decoded, count = stream.receive(chunk)
                if decoded is None:
                    continue
                captured_at, prep_ms, frame = decoded
                received += count
                now = time.monotonic()
                age = now - captured_at
                if not math.isfinite(captured_at) or not 0 <= age <= MAX_FRAME_AGE or captured_at <= last_timestamp:
                    analyzer.submit(None)
                    publish(tracker.invalidate("Waiting for fresh frames"))
                    continue

                last_timestamp = captured_at
                expired = False
                started = time.perf_counter()
                frame = remove_overlay_tints(frame, self.visible_highlights(captured_at))

                if calibration:
                    # The user confirms this is a standard starting board. Colour
                    # distinguishes which side is at the top before labels exist.
                    if pending_calibration is None:
                        try:
                            pending_calibration = BoardRecognizer(frame, black=calibration_is_black(frame))
                            calibration_since = captured_at
                        except ValueError as error:
                            publish(Tracking(str(error)))
                    else:
                        placement, unknown = pending_calibration.read(frame)
                        if (unknown or pending_calibration.motion or placement not in
                                (to_placement(START_POSITION), to_placement(START_POSITION[::-1]))):
                            pending_calibration = None
                        elif captured_at - calibration_since >= SETTLE_SECONDS:
                            recognizer = pending_calibration
                            calibration = False
                            try:
                                recognizer.save(profile)
                            except OSError as error:
                                self.report.emit(f"Calibration usable for this session · {error}")

                if recognizer is not None and not calibration:
                    squares = recognizer.scan(frame)
                    recognition_ms = (time.perf_counter() - started) * 1000
                    unknown = int((squares == "?").sum())
                    placement = orientation.canonical(squares, tracker.board.board_fen())
                    start_tracking = time.perf_counter()
                    status = (
                        tracker.observe(placement, unknown, captured_at=captured_at, motion=recognizer.motion)
                        if placement is not None else tracker.invalidate("Show a clear starting board to detect orientation")
                    )
                    tracking_ms = (time.perf_counter() - start_tracking) * 1000
                    fen = status.fen if tracker.board.turn == (orientation.black is False) else None
                    # Do not submit a request while a GUI reset is queued.
                    with self.control:
                        if self.pending_reset is None:
                            analyzer.submit(fen, fresh_until=captured_at + MAX_FRAME_AGE)
                    publish(status, unknown)
                    measurements.append((age * 1000, prep_ms, recognition_ms, tracking_ms))
                else:
                    measurements.append((age * 1000, prep_ms, 0, 0))

                elapsed = now - last_stats
                if elapsed >= 1:
                    age_ms, prep, recog, tracking = np.mean(measurements, axis=0)
                    self.report.emit(
                        f"{received / elapsed:.1f} FPS · prep {prep:.1f} ms · delivery {age_ms:.1f} ms\n"
                        f"Recognition {recog:.1f} ms · tracking {tracking:.1f} ms"
                    )
                    measurements.clear()
                    received = 0
                    last_stats = now
        except (OSError, ValueError) as error:
            self.report.emit(f"Capture error · {error}")
        finally:
            if process is not None:
                if process.poll() is None:
                    process.terminate()
                try:
                    status = process.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    process.kill()
                    status = process.wait()
                process.stdout.close()
                if not self.isInterruptionRequested():
                    self.report.emit(f"Screen sharing ended · helper exit {status}")
            with self.control:
                self.analyzer = None
            analyzer.close()
