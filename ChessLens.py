#!/usr/bin/env python3

import os
import sys
from pathlib import Path

root = Path(__file__).resolve().parent
venv = root / ".venv"

if Path(sys.prefix).resolve() != venv.resolve():
    python = venv / "bin" / "python"
    os.execv(str(python), [str(python), __file__, *sys.argv[1:]])

if "--capture-helper" in sys.argv:
    os.environ["QT_QPA_PLATFORM"] = "wayland"
    os.environ["QT_MEDIA_BACKEND"] = "ffmpeg"

    import sys
    import time
    import struct

    from PySide6.QtCore import Qt, QTimer
    from PySide6.QtGui import QImage
    from PySide6.QtWidgets import QApplication
    from PySide6.QtMultimedia import (
        QScreenCapture,
        QMediaCaptureSession,
        QVideoSink
    )

    x, y, width, height = map(int, sys.argv[2:6])

    app = QApplication([])

    capture = QScreenCapture()
    session = QMediaCaptureSession()
    sink = QVideoSink()

    session.setScreenCapture(capture)
    session.setVideoSink(sink)


    def receive_frame(frame):
        if not frame.isValid():
            return

        started = time.perf_counter()

        image = frame.toImage()

        if image.isNull():
            return

        if x < 0 or y < 0 or x + width > image.width() or y + height > image.height():
            print("Selected region exceeds shared monitor", file=sys.stderr)
            app.quit()
            return

        image = image.copy(x, y, width, height)

        image = image.scaled(
            512, 512,
            Qt.IgnoreAspectRatio,
            Qt.SmoothTransformation
        )

        image = image.convertToFormat(
            QImage.Format.Format_BGR888
        )

        pixels = image.bits().tobytes()

        duration = (time.perf_counter() - started) * 1000

        try:
            sys.stdout.buffer.write(
                struct.pack("<f", duration) + pixels
            )
            sys.stdout.buffer.flush()
        except BrokenPipeError:
            app.quit()


    def capture_error(*args):
        print("Wayland capture error:", args, file=sys.stderr)
        app.quit()


    sink.videoFrameChanged.connect(receive_frame)
    capture.errorOccurred.connect(capture_error)

    QTimer.singleShot(0, lambda: capture.setActive(True))
    app.exec()

    raise SystemExit(0)

os.environ["QT_QPA_PLATFORM"] = "xcb"


import numpy as np

START_POSITION = (
    "rnbqkbnr" + "pppppppp" + "." * 32
    + "PPPPPPPP" + "RNBQKBNR"
)


def extract_features(frame):
    if frame.shape[:2] != (512, 512):
        raise ValueError("Expected a 512 x 512 board")

    tiles = (
        frame[:, :, :3].reshape(8, 64, 8, 64, 3)
        .transpose(0, 2, 1, 3, 4)
        .reshape(64, 64, 64, 3)
    )[:, 4:-4, 4:-4]

    b, g, r = np.moveaxis(tiles, -1, 0)

    chroma = (
        np.maximum(np.maximum(b, g), r)
        - np.minimum(np.minimum(b, g), r)
    )

    mask = np.clip(
        (25 - chroma.astype(np.float32)) / 12, 0, 1
    )

    gray = (b.astype(np.float32) + g + r) / 765

    features = np.stack([mask, gray * mask], axis=-1)
    features = features.reshape(64, 28, 2, 28, 2, 2)

    return features.mean(axis=(2, 4)).reshape(64, -1)



def oriented_calibration_features(frame):
    features = extract_features(frame)

    def brightness(rows):
        f = features[rows]
        return f[:, 1::2].sum() / max(f[:, ::2].sum(), 1)

    if brightness(slice(0, 8)) > brightness(slice(56, 64)) + 0.15:
        features = features[::-1].copy()

    return features


def remove_overlay_tints(frame):
    tiles = frame.reshape(
        8, 64, 8, 64, 3
    ).transpose(0, 2, 1, 3, 4)

    samples = np.concatenate([
        tiles[:, :, y:y+5, x:x+5].reshape(8, 8, -1, 3)
        for y in (6, 53)
        for x in (6, 53)
    ], axis=2)

    background = np.median(samples, axis=2)
    blue, green, red = np.moveaxis(background, -1, 0)

    magenta = (red - green) > 22
    cyan = ((blue - red) > 8) & ~magenta

    if not (cyan | magenta).any():
        return frame

    result = frame.copy()
    output = result.reshape(
        8, 64, 8, 64, 3
    ).transpose(0, 2, 1, 3, 4)

    alpha = 89 / 255

    for mask, colour in (
        (cyan, (255, 255, 0)),
        (magenta, (255, 0, 255)),
    ):
        if mask.any():
            output[mask] = np.clip(
                np.rint(
                    (output[mask].astype(np.float32)
                     - alpha * np.array(colour))
                    / (1 - alpha)
                ),
                0, 255
            ).astype(np.uint8)

    return result


def resolve_uncertain_square(tracker, placement, unknown):
    if unknown != 1:
        return placement, unknown

    def expand(fen):
        return "".join(
            "." * int(c) if c.isdigit() else c
            for c in fen if c != "/"
        )

    observed = expand(placement)
    matches = set()

    def check(board):
        fen = board.board_fen()
        candidate = expand(fen)

        if all(a == "?" or a == b
               for a, b in zip(observed, candidate)):
            matches.add(fen)

    board = tracker.board.copy()
    check(board)

    for move in list(board.legal_moves):
        board.push(move)
        check(board)
        board.pop()

    if len(matches) == 1:
        return matches.pop(), 0

    return placement, unknown


class BoardRecognizer:
    def __init__(self, frame):
        self._load_templates(oriented_calibration_features(frame))

    @classmethod
    def load(cls, path):
        instance = cls.__new__(cls)
        templates = np.load(path, allow_pickle=False)

        if templates.shape != (64, 1568):
            raise ValueError("Invalid calibration profile")

        if not np.isfinite(templates).all():
            raise ValueError("Invalid template values")

        instance._load_templates(templates)
        return instance

    def save(self, path):
        temporary = path.with_suffix(".tmp")

        with temporary.open("wb") as file:
            np.save(file, self.templates)

        temporary.replace(path)

    def _load_templates(self, templates):
        self.templates = templates
        labels = np.array(list(START_POSITION))
        occupied = labels != "."
        area = self.templates[:, ::2].mean(axis=1)

        if np.any(area[occupied] < 0.12) or np.any(area[~occupied] > 0.035):
            raise ValueError(
                "Calibration rejected: reset to the starting position "
                "with White at the bottom and select only the board."
            )

        self.pieces = self.templates[occupied]
        self.labels = labels[occupied]

        self.groups = [
            (piece, self.labels == piece)
            for piece in sorted(set(self.labels))
        ]

    def _read_screen_order(self, frame):
        result = []

        for feature in extract_features(frame):
            area = feature[::2].mean()

            if area < 0.025:
                result.append(".")
                continue

            if area < 0.10:
                result.append("?")
                continue

            distances = np.abs(
                self.pieces - feature
            ).mean(axis=1)

            scores = sorted(
                (float(distances[group].min()), piece)
                for piece, group in self.groups
            )

            if scores[0][0] > 0.12 or scores[1][0] - scores[0][0] < 0.018:
                result.append("?")
            else:
                result.append(scores[0][1])

        ranks = []

        for row in range(8):
            rank = ""
            empty = 0

            for piece in result[row * 8:(row + 1) * 8]:
                if piece == ".":
                    empty += 1
                else:
                    if empty:
                        rank += str(empty)
                        empty = 0

                    rank += piece

            if empty:
                rank += str(empty)

            ranks.append(rank)

        return "/".join(ranks), result.count("?")

    def read(self, frame):
        placement, unknown = self._read_screen_order(frame)

        expanded = "".join(
            "." * int(c) if c.isdigit() else c
            for c in placement if c != "/"
        )

        white_start = "rnbqkbnr" + "pppppppp" + "." * 32 + "PPPPPPPP" + "RNBQKBNR"
        black_start = white_start[::-1]

        indices = list(range(8)) + list(range(56, 64))

        white_score = sum(
            expanded[i] == white_start[i] for i in indices
        )
        black_score = sum(
            expanded[i] == black_start[i] for i in indices
        )

        if white_score >= 12 and white_score > black_score + 6:
            self.orientation = "White"
        elif black_score >= 12 and black_score > white_score + 6:
            self.orientation = "Black"

        if getattr(self, "orientation", None) == "Black":
            placement = placement[::-1]

        return placement, unknown



import chess


class PositionTracker:
    def __init__(self):
        self.board = chess.Board()
        self.synced = False

    def _observe_confirmed(self, placement, unknown=0):
        if unknown:
            return "Tracking: waiting for clear position"

        if placement == chess.Board().board_fen():
            self.board.reset()
            self.synced = True
            return self.describe()

        if not self.synced:
            return "Tracking: start from initial position"

        if placement == self.board.board_fen():
            return self.describe()

        candidates = []

        for move in list(self.board.legal_moves):
            trial = self.board.copy(stack=False)
            trial.push(move)

            if trial.board_fen() == placement:
                candidates.append([move])

        if not candidates:
            for first in list(self.board.legal_moves):
                trial = self.board.copy(stack=False)
                trial.push(first)

                for second in list(trial.legal_moves):
                    trial.push(second)

                    if trial.board_fen() == placement:
                        candidates.append([first, second])

                    trial.pop()

        if len(candidates) == 1:
            for move in candidates[0]:
                self.board.push(move)

            return self.describe()

        return "Tracking: position uncertain"

    def observe(self, placement, unknown=0):
        import time

        if unknown:
            self.pending_placement = None
            return "Tracking: waiting for clear position"

        # Allow initial synchronisation.
        if not self.synced:
            return self._observe_confirmed(placement, unknown)

        # An unchanged board is already validated.
        if placement == self.board.board_fen():
            self.pending_placement = None
            return self.describe()

        now = time.monotonic()

        # Wait for a new position to stabilise.
        if getattr(self, "pending_placement", None) != placement:
            self.pending_placement = placement
            self.pending_since = now
            self.pending_result = None
            return "Tracking: stabilising position"

        if now - self.pending_since < 0.080:
            return "Tracking: stabilising position"

        # Avoid repeating expensive searches for the same
        # uncertain position.
        if self.pending_result is not None:
            return self.pending_result

        result = self._observe_confirmed(placement, unknown)

        if result.startswith("Turn:"):
            self.pending_placement = None
            self.pending_result = None
            return result

        self.pending_result = (
            result
            + "\nObserved: " + placement
            + "\nTracked: " + self.board.board_fen()
        )

        return self.pending_result

    def describe(self):
        turn = "White" if self.board.turn else "Black"

        last = (
            self.board.peek().uci()
            if self.board.move_stack else "None"
        )

        return (
            f"Turn: {turn}\n"
            f"Last move: {last}\n"
            f"FEN: {self.board.fen()}"
        )



import os
import time
import threading

import chess
import chess.engine

from pathlib import Path


class PracticeEngine:
    def __init__(self, emit):
        self.emit = emit
        self.condition = threading.Condition()
        self.requested = None
        self.revision = 0
        self.closed = False

        self.thread = threading.Thread(
            target=self.run, daemon=True
        )
        self.thread.start()

    def submit(self, fen):
        with self.condition:
            if fen == self.requested:
                return

            self.requested = fen
            self.revision += 1

            self.emit(
                "Analysing..." if fen
                else "Analysis inactive or position uncertain"
            )

            self.condition.notify()

    def run(self):
        engine = None
        handled = 0

        try:
            while True:
                with self.condition:
                    self.condition.wait_for(
                        lambda: self.closed or self.revision != handled
                    )

                    if self.closed:
                        break

                    handled = self.revision
                    fen = self.requested

                if fen is None:
                    continue

                try:
                    board = chess.Board(fen)

                    if not board.is_valid():
                        raise ValueError("Invalid position")

                    if board.is_game_over():
                        result = "Game complete"

                    else:
                        if engine is None:
                            directory = Path(__file__).with_name("engine")

                            binary = next(
                                p for p in directory.rglob("stockfish*")
                                if p.is_file() and os.access(p, os.X_OK)
                            )

                            engine = chess.engine.SimpleEngine.popen_uci(
                                str(binary.resolve()), timeout=3
                            )

                            engine.configure({
                                "Threads": 2,
                                "Hash": 64
                            })

                        started = time.perf_counter()

                        info = engine.analyse(
                            board,
                            chess.engine.Limit(time=0.1)
                        )

                        elapsed = (
                            time.perf_counter() - started
                        ) * 1000

                        move = info["pv"][0]
                        score = info["score"].white()

                        if score.is_mate():
                            evaluation = f"Mate {score.mate()}"
                        else:
                            evaluation = f"{score.score() / 100:+.2f}"

                        result = (
                            f"Best move: {board.san(move)} ({move.uci()})\n"
                            f"Evaluation (White): {evaluation}\n"
                            f"Depth: {info.get('depth')}\n"
                            f"Engine time: {elapsed:.2f} ms"
                        )

                except Exception as error:
                    result = f"Engine error: {error}"

                with self.condition:
                    if not self.closed and handled == self.revision:
                        self.emit(result)

        finally:
            if engine is not None:
                try:
                    engine.quit()
                except Exception:
                    engine.close()

    def close(self):
        with self.condition:
            self.closed = True
            self.condition.notify()

        self.thread.join(timeout=5)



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
        next_calibration = 0.0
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
                    str(Path(__file__).resolve()), "--capture-helper",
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
                        last_frame = remove_overlay_tints(last_frame)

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

                    if self.calibration_requested.is_set() or (
                        recognizer is None and time.perf_counter() >= next_calibration
                    ):
                        next_calibration = time.perf_counter() + 1.0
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

                        orientation = getattr(recognizer, "orientation", None)

                        if orientation is None:
                            tracking = "Tracking: waiting for orientation"
                        else:
                            if not tracker.synced:
                                tracker.observe(chess.STARTING_BOARD_FEN, 0)

                            placement, unknown = resolve_uncertain_square(
                                tracker, placement, unknown
                            )

                            tracking = tracker.observe(placement, unknown)

                        current_fen = (
                            tracker.board.fen()
                            if tracking.startswith("Turn:")
                            and unknown == 0
                            and tracker.board.board_fen() == placement
                            else None
                        )
                        if orientation is None or tracker.board.turn != (orientation == "White"):
                            current_fen = None

                        tracking = "Player: " + (orientation or "Detecting") + "\n" + tracking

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
                        dirty = bool(unknown) or "Turn:" not in tracking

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



import sys

from PySide6.QtCore import Qt, QRect
from PySide6.QtGui import QColor, QPainter, QPen, QCursor
from PySide6.QtWidgets import (
    QApplication,
    QWidget,
    QPushButton,
    QVBoxLayout,
    QRubberBand,
    QLabel,
)


class Overlay(QWidget):
    def __init__(self, region):
        super().__init__()

        self.move = None

        self.setWindowFlags(
            Qt.FramelessWindowHint
            | Qt.WindowStaysOnTopHint
            | Qt.WindowTransparentForInput
            | Qt.WindowDoesNotAcceptFocus
            | Qt.X11BypassWindowManagerHint
        )

        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setGeometry(region)
        self.update_mask()

    def square_rect(self, square):
        col = ord(square[0]) - ord("a")
        row = 8 - int(square[1])

        if getattr(self, "player_black", False):
            col = 7 - col
            row = 7 - row

        x1 = round(col * self.width() / 8)
        x2 = round((col + 1) * self.width() / 8)
        y1 = round(row * self.height() / 8)
        y2 = round((row + 1) * self.height() / 8)

        return QRect(x1, y1, x2 - x1, y2 - y1)


    def set_orientation(self, black):
        if getattr(self, "player_black", False) != black:
            self.player_black = black
            self.set_move(None)
            self.update_mask()
            self.update()

    def ring(self, rect, thickness):
        from PySide6.QtGui import QRegion

        outer = QRegion(rect)
        inner = QRegion(
            rect.adjusted(
                thickness, thickness,
                -thickness, -thickness
            )
        )

        return outer.subtracted(inner)

    def original_highlight_regions(self):
        regions = [
            (self.ring(self.rect(), 3), QColor("#00ff88"))
        ]

        if self.move:
            thickness = max(
                2, int(min(self.width(), self.height()) * 2.5 / 512)
            )

            regions.append((
                self.ring(
                    self.square_rect(self.move[:2]),
                    thickness
                ),
                QColor("#00e5ff")
            ))

            regions.append((
                self.ring(
                    self.square_rect(self.move[2:4]),
                    thickness
                ),
                QColor("#00ff88")
            ))

        return regions

    def highlight_regions(self):
        from PySide6.QtGui import QRegion
        regions = self.original_highlight_regions()

        colours = [
            QColor(0, 255, 255, 89),
            QColor(255, 0, 255, 89)
        ]

        output = []

        for i, (region, colour) in enumerate(regions):
            if i == 0:
                output.append((region, colour))
            else:
                output.append((
                    QRegion(region.boundingRect()),
                    colours[(i - 1) % 2]
                ))

        return output

    def update_mask(self):
        from PySide6.QtGui import QRegion

        mask = QRegion()

        for region, color in self.highlight_regions():
            mask = mask.united(region)

        self.setMask(mask)

    def set_move(self, move):
        if self.move == move:
            return

        self.move = move
        self.update_mask()
        self.update()

    def resizeEvent(self, event):
        self.update_mask()
        super().resizeEvent(event)

    def paintEvent(self, event):
        painter = QPainter(self)

        painter.setCompositionMode(
            QPainter.CompositionMode.CompositionMode_Source
        )
        painter.fillRect(self.rect(), QColor(0, 0, 0, 0))

        painter.setCompositionMode(
            QPainter.CompositionMode.CompositionMode_SourceOver
        )

        for region, colour in self.highlight_regions():
            painter.save()
            painter.setClipRegion(region)
            painter.fillRect(region.boundingRect(), colour)
            painter.restore()

        painter.end()




class Selector(QWidget):
    def __init__(self, callback):
        super().__init__()

        self.callback = callback
        self.origin = None

        self.setWindowFlags(
            Qt.FramelessWindowHint
            | Qt.WindowStaysOnTopHint
            | Qt.Tool
        )

        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setCursor(Qt.CrossCursor)

        screen = QApplication.screenAt(QCursor.pos())
        self.setGeometry(screen.geometry())

        self.rubber_band = QRubberBand(
            QRubberBand.Shape.Rectangle, self
        )

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor(0, 0, 0, 100))

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            self.origin = event.position().toPoint()
            self.global_origin = event.globalPosition().toPoint()
            self.rubber_band.setGeometry(
                QRect(self.origin, self.origin)
            )
            self.rubber_band.show()

    def mouseMoveEvent(self, event):
        if self.origin is not None:
            self.rubber_band.setGeometry(
                QRect(
                    self.origin,
                    event.position().toPoint()
                ).normalized()
            )

    def mouseReleaseEvent(self, event):
        if self.origin is None:
            return

        region = QRect(self.global_origin, event.globalPosition().toPoint()).normalized()

        self.close()

        if region.width() > 20 and region.height() > 20:
            self.callback(region)
        else:
            self.callback(None)

    def keyPressEvent(self, event):
        if event.key() == Qt.Key_Escape:
            self.close()
            self.callback(None)





import asyncio
import uuid

from PySide6.QtCore import Qt, QTimer, QThread, Signal, QCoreApplication
from PySide6.QtNetwork import QLocalServer, QLocalSocket
from PySide6.QtWidgets import (
    QApplication, QWidget, QLabel,
    QPushButton, QVBoxLayout
)

SOCKET_NAME = f"chesslens-{os.getuid()}"


class GlobalShortcut(QThread):
    activated = Signal()
    status = Signal(str)

    def run(self):
        try:
            asyncio.run(self.register())
        except Exception as error:
            self.status.emit("Global shortcut unavailable")
            print("Shortcut:", error)

    async def register(self):
        from dbus_next import Message, Variant, MessageType
        from dbus_next.aio import MessageBus

        bus = await MessageBus().connect()

        interface = "org.freedesktop.portal.GlobalShortcuts"
        desktop = "org.freedesktop.portal.Desktop"
        path = "/org/freedesktop/portal/desktop"

        pending = {}
        session = None

        def handler(message):
            if message.message_type != MessageType.SIGNAL:
                return

            if message.interface == "org.freedesktop.portal.Request":
                future = pending.get(message.path)

                if future and not future.done():
                    future.set_result(message.body)

            elif (
                message.interface == interface
                and message.member == "Activated"
                and message.body[0] == session
                and message.body[1] == "toggle"
            ):
                self.activated.emit()

        bus.add_message_handler(handler)

        async def call(destination, object_path, iface, method, signature="", body=None):
            reply = await asyncio.wait_for(
                bus.call(Message(
                    destination=destination,
                    path=object_path,
                    interface=iface,
                    member=method,
                    signature=signature,
                    body=body or []
                )),
                timeout=6
            )

            if reply.message_type == MessageType.ERROR:
                raise RuntimeError(str(reply.body))

            return reply.body

        async def request(method, signature, args, options=None):
            token = "cl" + uuid.uuid4().hex
            sender = bus.unique_name[1:].replace(".", "_")

            handle = f"{path}/request/{sender}/{token}"

            future = asyncio.get_running_loop().create_future()
            pending[handle] = future

            params = dict(options or {})
            params["handle_token"] = Variant("s", token)

            response = await call(
                desktop, path, interface, method,
                signature, args + [params]
            )

            pending[response[0]] = future

            begun = time.monotonic()

            while not future.done():
                if self.isInterruptionRequested():
                    raise RuntimeError("Shortcut registration cancelled")

                if time.monotonic() - begun > 120:
                    raise RuntimeError("Shortcut registration timed out")

                await asyncio.sleep(0.1)

            code, results = future.result()

            if code != 0:
                raise RuntimeError("Shortcut request declined")

            return results

        try:
            for iface in [
                "org.freedesktop.portal.Request",
                interface
            ]:
                await call(
                    "org.freedesktop.DBus",
                    "/org/freedesktop/DBus",
                    "org.freedesktop.DBus",
                    "AddMatch", "s",
                    [f"type='signal',interface='{iface}'"]
                )

            results = await request(
                "CreateSession", "a{sv}", [],
                {
                    "session_handle_token": Variant(
                        "s", "cl" + uuid.uuid4().hex
                    )
                }
            )

            session = results["session_handle"].value

            results = await request(
                "BindShortcuts",
                "oa(sa{sv})sa{sv}",
                [
                    session,
                    [[
                        "toggle",
                        {
                            "description": Variant(
                                "s", "Toggle ChessLens practice analysis"
                            ),
                            "preferred_trigger": Variant(
                                "s", "CTRL+ALT+a"
                            )
                        }
                    ]],
                    ""
                ]
            )

            shortcuts = results.get("shortcuts")

            if shortcuts:
                for identity, info in shortcuts.value:
                    if identity == "toggle":
                        trigger = info.get("trigger_description")

                        if trigger and trigger.value:
                            self.status.emit(
                                "Global shortcut: " + trigger.value
                            )
                        else:
                            self.status.emit("Shortcut not assigned in KDE")
                        break
            else:
                self.status.emit("Shortcut not assigned in KDE")

            while not self.isInterruptionRequested():
                await asyncio.sleep(0.15)

        finally:
            bus.disconnect()


class ChessLens(QWidget):
    def __init__(self):
        super().__init__()

        self.overlay = None
        self.selector = None
        self.capture_worker = None
        self.region = None
        self.enabled = False
        self.closing = False

        self.setWindowTitle("ChessLens")
        self.setMinimumSize(400, 355)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 18, 20, 18)
        layout.setSpacing(10)

        title = QLabel("CHESSLENS")
        title.setObjectName("title")

        subtitle = QLabel("LOCAL PRACTICE ANALYSIS / V1.2")
        subtitle.setObjectName("subtle")

        self.status = QLabel("STANDBY — No region selected")
        self.status.setObjectName("status")

        self.capture_status = QLabel("Capture inactive")
        self.details = QLabel("Awaiting board")
        self.analysis_status = QLabel("Analysis disabled")
        self.analysis_status.setObjectName("analysis")

        for label in [
            self.capture_status,
            self.details,
            self.analysis_status
        ]:
            label.setWordWrap(True)

        self.select_button = QPushButton("Select Region")
        self.select_button.clicked.connect(self.select_region)

        self.analysis_button = QPushButton("Start Analysis")
        self.analysis_button.setObjectName("primary")
        self.analysis_button.setEnabled(False)
        self.analysis_button.clicked.connect(self.toggle_analysis)

        self.shortcut_status = QLabel("Registering Ctrl + Alt + A...")
        self.shortcut_status.setObjectName("subtle")

        for widget in [
            title, subtitle, self.status,
            self.capture_status, self.details,
            self.analysis_status, self.select_button,
            self.analysis_button, self.shortcut_status
        ]:
            layout.addWidget(widget)

        self.setStyleSheet("""
            QWidget {
                background: #111216;
                color: #e5e7eb;
                font-size: 12px;
            }

            QLabel#title {
                color: #ef4444;
                font-size: 25px;
                font-weight: 800;
                letter-spacing: 3px;
            }

            QLabel#subtle {
                color: #858b96;
                font-size: 10px;
            }

            QLabel#status {
                color: #fca5a5;
                padding: 7px;
                border: 1px solid #592525;
                background: #1f1417;
            }

            QLabel#analysis {
                background: #1a1c22;
                color: #86efac;
                border: 1px solid #30343b;
                padding: 10px;
                font-size: 13px;
            }

            QPushButton {
                background: #202229;
                color: #f3f4f6;
                border: 1px solid #444852;
                padding: 10px;
                font-weight: 600;
            }

            QPushButton:hover {
                border-color: #ef4444;
                background: #302025;
            }

            QPushButton#primary {
                background: #8b242b;
                border-color: #b93840;
            }

            QPushButton:disabled {
                color: #555760;
                background: #191a1e;
                border-color: #303138;
            }
        """)

        self.hotkey = GlobalShortcut()
        self.hotkey.activated.connect(self.toggle_analysis)
        self.hotkey.status.connect(self.shortcut_status.setText)

        QTimer.singleShot(0, self.hotkey.start)

        self.command_server = QLocalServer(self)
        self.command_server.setSocketOptions(
            QLocalServer.SocketOption.UserAccessOption
        )

        if self.command_server.listen(SOCKET_NAME):
            self.command_server.newConnection.connect(
                self.handle_local_connection
            )

    def handle_local_connection(self):
        while self.command_server.hasPendingConnections():
            socket = self.command_server.nextPendingConnection()

            def read_command(s=socket):
                if bytes(s.readAll()).strip() == b"toggle":
                    self.toggle_analysis()

                s.disconnectFromServer()

            socket.readyRead.connect(read_command)
            socket.disconnected.connect(socket.deleteLater)

            if socket.bytesAvailable():
                read_command()

    def select_region(self):
        self.stop_capture()

        if self.overlay:
            self.overlay.close()
            self.overlay = None

        self.region = None
        self.analysis_button.setEnabled(False)

        self.hide()
        self.selector = Selector(self.create_overlay)
        self.selector.show()
        self.selector.activateWindow()

    def create_overlay(self, region):
        self.show()

        if region is None:
            self.status.setText("STANDBY — No region selected")
            return

        self.region = QRect(region)
        self.overlay = Overlay(region)

        self.overlay.show()
        self.overlay.setGeometry(region)
        self.overlay.raise_()

        self.status.setText(
            f"READY — {region.width()} × {region.height()}"
        )

        self.capture_worker = CaptureWorker(region.getRect())

        self.capture_worker.report.connect(self.capture_report)
        self.capture_worker.board_report.connect(self.board_report)
        self.capture_worker.engine_report.connect(self.engine_report)
        self.capture_worker.finished.connect(self.capture_finished)

        self.capture_worker.start()
        self.analysis_button.setEnabled(True)

    def capture_report(self, message):
        if self.sender() is self.capture_worker:
            self.capture_status.setText(message)

    def board_report(self, message):

        for line in message.splitlines():
            if line.startswith("Player: "):
                colour = line.split(": ", 1)[1]
                if colour in ("White", "Black"):
                    if self.overlay is not None:
                        self.overlay.set_orientation(colour == "Black")
        if self.sender() is not self.capture_worker:
            return

        self.details.setToolTip(message)

        if message.startswith("Placement:"):
            lines = [
                line for line in message.splitlines()
                if line.startswith((
                    "Player:", "Recognition:", "Unknown squares:",
                    "Turn:", "Tracking:"
                ))
            ]

            self.details.setText("  |  ".join(lines))
        else:
            self.details.setText(message)

    def engine_report(self, message):
        import chess

        if self.sender() is not self.capture_worker:
            return

        if not self.enabled:
            return

        self.analysis_status.setText(message)
        move = None

        if message.startswith("Best move:"):
            try:
                line = message.splitlines()[0]
                candidate = chess.Move.from_uci(
                    line.rsplit("(", 1)[1].rstrip(")")
                )

                if candidate:
                    move = candidate.uci()
            except (IndexError, ValueError):
                pass

        if self.overlay:
            self.overlay.set_move(move)

    def toggle_analysis(self):
        if (
            not self.capture_worker
            or not self.capture_worker.isRunning()
            or self.closing
        ):
            return

        self.enabled = not self.enabled
        self.capture_worker.set_analysis_enabled(self.enabled)

        if self.enabled:
            self.overlay.show()
            self.overlay.setGeometry(self.region)
            self.overlay.raise_()

            self.analysis_button.setText("Stop Analysis")
            self.status.setText("ACTIVE — Practice analysis enabled")
            self.analysis_status.setText("Waiting for validated position...")

        else:
            self.overlay.set_move(None)
            self.overlay.hide()

            self.analysis_button.setText("Start Analysis")
            self.status.setText("PAUSED — Board tracking continues")
            self.analysis_status.setText("Analysis disabled")

    def capture_finished(self):
        if self.sender() is not self.capture_worker:
            return

        self.enabled = False
        self.analysis_button.setEnabled(False)
        self.analysis_button.setText("Start Analysis")
        self.status.setText("Capture stopped — Select region again")

        if self.overlay:
            self.overlay.set_move(None)
            self.overlay.hide()

    def stop_capture(self):
        self.enabled = False

        if self.capture_worker:
            self.capture_worker.set_analysis_enabled(False)
            self.capture_worker.requestInterruption()
            self.capture_worker.wait()
            self.capture_worker = None

        self.analysis_status.setText("Analysis disabled")
        self.analysis_button.setText("Start Analysis")

    def shutdown(self):
        if self.closing:
            return

        self.closing = True
        self.stop_capture()

        self.hotkey.requestInterruption()
        self.hotkey.wait(8000)

        self.command_server.close()

        if self.overlay:
            self.overlay.close()

    def closeEvent(self, event):
        self.shutdown()
        event.accept()
        QApplication.instance().quit()


if "--toggle" in sys.argv:
    app = QCoreApplication([])
    socket = QLocalSocket()
    socket.connectToServer(SOCKET_NAME)

    if socket.waitForConnected(800):
        socket.write(b"toggle")
        socket.flush()
        socket.waitForBytesWritten(800)
        socket.disconnectFromServer()
    else:
        print("ChessLens is not running")

    raise SystemExit(0)


app = QApplication(sys.argv)
app.setApplicationName("ChessLens")
app.setDesktopFileName("ChessLens")
app.setQuitOnLastWindowClosed(False)

window = ChessLens()
app.aboutToQuit.connect(window.shutdown)
window.show()

sys.exit(app.exec())
