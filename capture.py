
import os
import sys
import time
import struct
import select
import subprocess

import cv2
import numpy as np

from pathlib import Path
from threading import Event
from PySide6.QtCore import QThread, Signal
from recognition import BoardRecognizer, extract_features
from tracker import PositionTracker
from practice_engine import PracticeEngine


class CaptureWorker(QThread):
    report = Signal(str)
    board_report = Signal(str)
    engine_report = Signal(str)

    def __init__(self, region):
        super().__init__()
        self.region = region
        self.calibration_requested = Event()
        self.analysis_enabled = Event()

    def set_analysis_enabled(self, enabled):
        if enabled:
            self.analysis_enabled.set()
        else:
            self.analysis_enabled.clear()

    def run(self):
        process = None
        recognizer = None
        profile = Path(__file__).with_name("piece_templates.npy")

        if profile.exists():
            try:
                recognizer = BoardRecognizer.load(profile)
                self.board_report.emit("Saved calibration loaded")
            except (ValueError, OSError) as error:
                self.board_report.emit(str(error))

        previous = None
        last_frame = None
        buffer = bytearray()

        packet_size = 4 + 512 * 512 * 3

        timings = []
        received = 0
        changed_frames = 0
        started = time.perf_counter()
        next_recognition = 0
        tracker = PositionTracker()
        current_fen = None
        analyzer = PracticeEngine(self.engine_report.emit)
        last_uncertain = None
        dirty = False

        try:
            environment = os.environ.copy()
            environment["QT_QPA_PLATFORM"] = "wayland"
            environment["QT_MEDIA_BACKEND"] = "ffmpeg"

            process = subprocess.Popen(
                [
                    sys.executable,
                    str(Path(__file__).with_name("wayland_capture.py")),
                    *map(str, self.region)
                ],
                stdout=subprocess.PIPE,
                env=environment
            )

            fd = process.stdout.fileno()

            self.report.emit("Waiting for screen sharing...")

            while not self.isInterruptionRequested():

                ready, _, _ = select.select([fd], [], [], 0.05)

                if ready:
                    chunk = os.read(fd, 1048576)

                    if not chunk:
                        self.report.emit("Capture stream closed")
                        break

                    buffer.extend(chunk)

                    count = len(buffer) // packet_size

                    if count:
                        offset = (count - 1) * packet_size

                        packet = bytes(
                            buffer[offset:offset + packet_size]
                        )

                        del buffer[:count * packet_size]

                        prep_ms = struct.unpack_from(
                            "<f", packet
                        )[0]

                        last_frame = np.frombuffer(
                            packet, dtype=np.uint8, offset=4
                        ).reshape(512, 512, 3)

                        timings.append(prep_ms)
                        received += count
                        dirty = dirty or previous is None

                        sample = (
                            last_frame.reshape(8, 64, 8, 64, 3)
                            .transpose(0, 2, 1, 3, 4)
                            [:, :, 4:-4:4, 4:-4:4, :]
                            .copy()
                        )

                        if previous is not None:
                            difference = np.abs(
                                sample.astype(np.int16)
                                - previous.astype(np.int16)
                            )

                            if np.any(difference > 15):
                                changed_frames += 1
                                dirty = True

                        previous = sample

                if last_frame is not None:

                    if self.calibration_requested.is_set():
                        self.calibration_requested.clear()

                        cv2.imwrite(
                            "calibration_debug.png", last_frame
                        )

                        try:
                            candidate = BoardRecognizer(last_frame)
                        except ValueError as error:
                            self.board_report.emit(str(error))
                            continue

                        variation = np.max(
                            np.ptp(candidate.templates, axis=0)
                        )

                        print("Template variation:", variation)

                        if variation > 0.05:
                            recognizer = candidate
                            try:
                                recognizer.save(profile)
                            except OSError as error:
                                print("Could not save calibration:", error)
                            dirty = True
                            self.board_report.emit(
                                "Calibration complete"
                            )
                        else:
                            self.board_report.emit(
                                "Calibration failed"
                            )

                    if recognizer and dirty and time.perf_counter() >= next_recognition:

                        begun = time.perf_counter()

                        placement, unknown = recognizer.read(
                            last_frame
                        )

                        duration = (
                            time.perf_counter() - begun
                        ) * 1000

                        tracking = tracker.observe(placement, unknown)

                        current_fen = (
                            tracker.board.fen()
                            if tracking.startswith("Turn:")
                            and unknown == 0
                            and tracker.board.board_fen() == placement
                            else None
                        )

                        self.board_report.emit(
                            f"Placement: {placement}\n"
                            f"Recognition: {duration:.2f} ms\n"
                            f"Unknown squares: {unknown}\n"
                            f"{tracking}"
                        )

                        if unknown and placement != last_uncertain:
                            last_uncertain = placement

                            cv2.imwrite("recognition_debug.png", last_frame)

                            features = extract_features(last_frame)
                            areas = features[:, ::2].mean(axis=1)

                            squares = []

                            for character in placement.replace("/", ""):
                                if character.isdigit():
                                    squares.extend(["."] * int(character))
                                else:
                                    squares.append(character)

                            for index, piece in enumerate(squares):
                                if piece == "?":
                                    square = chr(97 + index % 8) + str(8 - index // 8)
                                    print(f"Unknown {square}: foreground={areas[index]:.4f}")

                            print("Saved recognition_debug.png")

                        next_recognition = time.perf_counter() + (0.1 if unknown else 0.02)
                        dirty = bool(unknown)

                analyzer.submit(
                    current_fen
                    if self.analysis_enabled.is_set() and not dirty
                    else None
                )

                elapsed = time.perf_counter() - started

                if elapsed >= 1 and last_frame is not None:

                    average = (
                        np.mean(timings) if timings else 0
                    )

                    self.report.emit(
                        f"Wayland: {received / elapsed:.1f} FPS\n"
                        f"Frame prep: {average:.2f} ms\n"
                        f"Changed frames: {changed_frames}"
                    )

                    timings.clear()
                    received = 0
                    changed_frames = 0
                    started = time.perf_counter()

        except Exception as error:
            self.report.emit(f"Capture error: {error}")
            print(error)

        finally:
            analyzer.close()
            if process is not None:
                if process.poll() is None:
                    process.terminate()

                    try:
                        process.wait(timeout=2)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        process.wait()

                process.stdout.close()
