"""Frame transport and orchestration for a single selected board."""
from pathlib import Path
import json
import math
import os
import select
import subprocess
import sys
from threading import Lock
import time

import chess
import numpy as np
from PySide6.QtCore import QThread, Signal

from game_review import GameReview, ReviewSelection, ReviewTracker
from practice_engine import PracticeEngine
from screen_moves import ScreenHistory
from recognition import (BoardRecognizer, Orientation, calibration_is_black,
                         remove_overlay_tints, screen_square, OVERLAY_BGR,
                         START_POSITION, to_placement)
from tracker import PositionTracker, SETTLE_SECONDS, Tracking, WHITE_OPENINGS
from wayland_capture import BOARD_PIXELS, HEADER, MAX_FRAME_AGE, PACKET_BYTES, REVIEW_BYTES

ROOT = Path(__file__).resolve().parent
PROFILE_PATH = ROOT / "piece_templates.npy"
START_PLACEMENTS = (chess.STARTING_BOARD_FEN, to_placement(START_POSITION[::-1]))


def analysis_fen(status, turn, black):
    if black is not None and turn == (not black) and not status.game_over:
        return status.fen
    return None


class FrameStream:
    def __init__(self, *, screen_review=False):
        self.buffer = bytearray()
        self.packet_size = PACKET_BYTES + (REVIEW_BYTES if screen_review else 0)
        self.review_data = b""

    def receive(self, chunk):
        """Decode the newest complete packet, preserving a partial tail."""
        self.buffer.extend(chunk)
        count = len(self.buffer) // self.packet_size
        if not count:
            return None, 0
        offset = (count - 1) * self.packet_size
        packet = bytes(self.buffer[offset:offset + PACKET_BYTES])
        self.review_data = bytes(self.buffer[offset + PACKET_BYTES:count * self.packet_size]).rstrip(b"\0")
        del self.buffer[:count * self.packet_size]
        timestamp, prep_ms, *bounds = HEADER.unpack_from(packet)
        frame = np.frombuffer(packet, dtype=np.uint8, offset=HEADER.size)
        return (timestamp, prep_ms, frame.reshape(BOARD_PIXELS, BOARD_PIXELS, 3), tuple(bounds)), count


class CaptureWorker(QThread):
    report = Signal(str)
    board_report = Signal(object, object, int)
    engine_report = Signal(object)
    capture_ended = Signal()
    board_bounds = Signal(object)

    def __init__(self, region, *, screen_review=False):
        super().__init__()
        self.region = region
        self.screen_review = screen_review
        self.analysis_enabled = False
        self.analyzer = None
        self.control = Lock()
        self.overlay_current = ()
        self.overlay_recent = {}
        self.opening_offer = None
        self.confirmed_opening = None
        self.review = None

    def set_review(self, selection):
        with self.control:
            self.review = selection
            if self.analyzer is not None:
                self.analyzer.submit(None)

    def set_analysis_enabled(self, enabled):
        with self.control:
            self.analysis_enabled = enabled
            if self.analyzer is not None:
                self.analyzer.set_enabled(enabled)

    def result_is_current(self, result):
        with self.control:
            return self.analyzer is not None and self.analyzer.is_current(result)

    def confirm_opening(self, move):
        with self.control:
            if move == self.opening_offer:
                self.confirmed_opening = move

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
            return tuple(dict.fromkeys((*self.overlay_current, *self.overlay_recent)))

    def run(self):
        process = None
        profile = PROFILE_PATH
        recognizer = None
        if profile.exists():
            try:
                recognizer = BoardRecognizer.load(profile)
            except (ValueError, OSError, EOFError) as error:
                self.report.emit(f"Saved calibration unavailable · {error}")

        stream = FrameStream(screen_review=self.screen_review)
        bot_context = False
        screen_data = b""
        screen_selection = None
        screen_history = None
        last_bot_positions = None
        bot_since = 0.0
        bot_checked = False
        screen_status = "Reading the on-screen move list"
        tracker = PositionTracker()
        orientation = Orientation()
        current_review = None
        review_tracker = None
        calibration_since = None
        pending_calibration = None
        next_calibration = 0.0
        save_recognizer = False
        last_timestamp = -float("inf")
        board_bounds = None
        clean_backgrounds = np.full((8, 8, 3), np.nan)
        background_bounds = None
        expired = False
        grid_missing_since = None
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
            with self.control:
                if status.opening_move != self.opening_offer:
                    self.opening_offer = status.opening_move
                    self.confirmed_opening = None
            details = (status, orientation.black, unknown)
            if details != last_status:
                last_status = details
                self.board_report.emit(*details)

        def invalidate(message):
            if review_tracker is not None:
                review_tracker.reset()
            return tracker.invalidate(message)

        try:
            process = subprocess.Popen(
                [sys.executable, str(ROOT / "ChessLens.py"), "--capture-helper", *map(str, self.region),
                 *(["--screen-review"] if self.screen_review else [])],
                stdout=subprocess.PIPE,
            )
            fd = process.stdout.fileno()
            self.report.emit("Share the selected monitor in KDE")
            publish(Tracking("Finding the 8 × 8 board inside the selected region"))

            while not self.isInterruptionRequested():
                ready, _, _ = select.select([fd], [], [], 0.025)
                now = time.monotonic()
                if not ready:
                    if board_bounds is not None and now - last_timestamp > MAX_FRAME_AGE and not expired:
                        expired = True
                        pending_calibration = None
                        analyzer.submit(None)
                        publish(invalidate("Capture stalled · waiting for fresh frames"))
                    if grid_missing_since is not None and now - grid_missing_since >= 4:
                        publish(Tracking("Board not located · adjust it in the saved area or Select Region"))
                    continue

                chunk = os.read(fd, 1_048_576)
                if not chunk:
                    break
                decoded, count = stream.receive(chunk)
                if decoded is None:
                    continue
                captured_at, prep_ms, frame, bounds = decoded
                received += count
                now = time.monotonic()
                age = now - captured_at
                if not math.isfinite(captured_at) or not 0 <= age <= MAX_FRAME_AGE or captured_at <= last_timestamp:
                    pending_calibration = None
                    analyzer.submit(None)
                    publish(invalidate("Waiting for fresh frames"))
                    continue

                last_timestamp = captured_at
                expired = False
                if not bounds[2] or not bounds[3]:
                    grid_missing_since = now
                    if board_bounds is not None:
                        board_bounds = None
                        self.board_bounds.emit(None)
                    pending_calibration = None
                    analyzer.submit(None)
                    publish(invalidate("Waiting for a clear 8 × 8 grid"))
                    continue
                if self.screen_review and stream.review_data != screen_data:
                    screen_data = stream.review_data
                    was_bot = bot_context
                    bot_context = screen_data[:1] in (b"*", b"@")
                    if was_bot != bot_context:
                        tracker = PositionTracker()
                        orientation = Orientation()
                        analyzer.submit(None)
                    screen_selection = None
                    screen_history = None
                    last_bot_positions = None
                    bot_checked = False
                    screen_status = "Reading the on-screen move list"
                    if screen_data[:1] in (b"+", b"*"):
                        try:
                            if screen_data.startswith(b"*"):
                                screen_history = ScreenHistory("*", json.loads(screen_data[1:]))
                            else:
                                screen_selection = ReviewSelection(GameReview(screen_data[1:].decode()), None)
                        except ValueError:
                            screen_status = "The move list could not be verified."
                    elif screen_data.startswith(b"@"):
                        screen_status = screen_data[1:].decode(errors="replace") or screen_status
                    elif screen_data:
                        screen_status = screen_data.decode(errors="replace")

                grid_missing_since = None
                if bounds != background_bounds:
                    background_bounds = bounds
                    clean_backgrounds.fill(np.nan)
                if bounds != board_bounds:
                    board_bounds = bounds
                    last_bot_positions = None
                    analyzer.submit(None)
                    invalidate("Waiting for the aligned board to settle")
                    pending_calibration = None
                    self.board_bounds.emit(bounds)

                started = time.perf_counter()
                frame = remove_overlay_tints(frame, self.visible_highlights(captured_at),
                                             clean_backgrounds=clean_backgrounds)
                squares = recognizer.scan(frame) if recognizer is not None else None
                with self.control:
                    manual_review = self.review
                if screen_history is not None and manual_review is None and squares is not None:
                    # Legal tracking covers normal play. Replay the sidebar when
                    # attaching mid-game or when the visible board has diverged.
                    if "?" in squares or recognizer.motion:
                        last_bot_positions = None
                    else:
                        placements = orientation.placements_for(squares)
                        if placements != last_bot_positions:
                            last_bot_positions = placements
                            bot_since = captured_at
                            bot_checked = False
                        elif not bot_checked and captured_at - bot_since >= SETTLE_SECONDS:
                            bot_checked = True
                            try:
                                pgn = screen_history.to_pgn(placements)
                                game = GameReview(pgn, bot_game=True)
                                board = game.board_at(len(game.moves))
                                matches = [i for i, placement in enumerate(placements)
                                           if placement == board.board_fen()]
                                if len(matches) == 1:
                                    tracker = PositionTracker()
                                    tracker.board = board
                                    tracker.synced = True
                                    tracker.pending = board.board_fen()
                                    tracker.pending_since = bot_since
                                    orientation.black = bool(matches[0])
                                    screen_history = None
                            except ValueError as error:
                                screen_status = str(error)

                requested_review = manual_review or screen_selection
                if requested_review is not current_review:
                    current_review = requested_review
                    review_tracker = ReviewTracker(current_review) if current_review else None
                    if not bot_context or manual_review is not None:
                        tracker = PositionTracker()
                        orientation = Orientation()
                    pending_calibration = None
                    analyzer.submit(None)
                    publish(Tracking("Review · waiting for the selected board" if current_review
                                     else "Waiting for the board"))

                opening_side = None
                new_game_visible = (tracker.can_start_new_game and squares is not None
                                    and orientation.opening_visible(squares, include_first_move=tracker.terminal is not None))
                if orientation.black is None or tracker.terminal is not None or new_game_visible:
                    try:
                        opening_side = calibration_is_black(frame)
                    except ValueError:
                        pass
                if orientation.black is None or tracker.terminal is not None:
                    # A saved profile that clearly sees a different position must
                    # not relabel that position as the starting board.
                    can_calibrate = squares is None or "?" in squares
                    if pending_calibration is not None:
                        placement, unknown = pending_calibration.read(frame)
                        opening = opening_side is True and placement[::-1] in WHITE_OPENINGS
                        if (not can_calibrate or unknown or pending_calibration.motion
                                or (placement not in START_PLACEMENTS and not opening)):
                            pending_calibration = None
                        elif captured_at - calibration_since >= SETTLE_SECONDS:
                            recognizer = pending_calibration
                            pending_calibration = None
                            squares = recognizer.scan(frame)
                            save_recognizer = True
                            new_game_visible = tracker.can_start_new_game
                    elif can_calibrate and opening_side is not None and captured_at >= next_calibration:
                        next_calibration = captured_at + 0.25
                        try:
                            pending_calibration = BoardRecognizer.calibrate(frame)
                            calibration_since = captured_at
                        except ValueError:
                            pass

                if squares is not None:
                    recognition_ms = (time.perf_counter() - started) * 1000
                    unknown = int((squares == "?").sum())
                    start_tracking = time.perf_counter()
                    if self.screen_review and review_tracker is None and not bot_context:
                        status = Tracking(screen_status)
                        fen = None
                        board = None
                    elif review_tracker is not None:
                        status, orientation.black = review_tracker.observe(
                            orientation.placements_for(squares), captured_at=captured_at,
                            motion=recognizer.motion
                        )
                        board = review_tracker.board
                        fen = status.fen if not status.game_over else None
                    else:
                        placement = orientation.canonical(squares, tracker.board.board_fen(),
                                                          opening_side=opening_side, new_game=new_game_visible)
                        with self.control:
                            confirmed_opening = self.confirmed_opening
                        status = (
                            tracker.observe(placement, unknown, captured_at=captured_at, motion=recognizer.motion,
                                            black=orientation.black is True, confirmed_opening=confirmed_opening)
                            if placement is not None and (not new_game_visible or opening_side is not None)
                            else invalidate(screen_status if bot_context else "Show a clear starting board to detect orientation")
                        )
                        if (bot_context and status.fen and not status.game_over and tracker.board.move_stack
                                and not status.message.startswith("Bot game")):
                            previous = tracker.board.copy(stack=1)
                            move = previous.pop()
                            turn = "White" if tracker.board.turn else "Black"
                            separator = "." if previous.turn else "..."
                            label = f"{previous.fullmove_number}{separator}{previous.san(move)}"
                            status = Tracking(f"Bot game · {label} · {turn} to move", status.fen)
                            tracker.result = status
                        fen = analysis_fen(status, tracker.board.turn, orientation.black)
                        board = tracker.board
                    tracking_ms = (time.perf_counter() - start_tracking) * 1000
                    with self.control:
                        if self.review is manual_review:
                            analyzer.submit(fen, board=board, fresh_until=captured_at + MAX_FRAME_AGE)
                    publish(status, unknown)
                    if save_recognizer and (self.screen_review or (status.fen and not status.game_over)):
                        save_recognizer = False
                        try:
                            recognizer.save(profile)
                        except OSError as error:
                            self.report.emit(f"Calibration usable for this session · {error}")
                    measurements.append((age * 1000, prep_ms, recognition_ms, tracking_ms))
                else:
                    if self.screen_review or review_tracker is not None:
                        publish(Tracking("Review · show the starting board to calibrate this theme"
                                         if review_tracker is not None else screen_status))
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
            analyzer.set_enabled(False)
            self.capture_ended.emit()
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
