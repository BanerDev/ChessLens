from pathlib import Path
import json
import os
from queue import Queue
from threading import Event
import time
import unittest

import chess
import chess.engine
import cv2
import numpy as np

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QRect
from PySide6.QtWidgets import QApplication

from capture import FrameStream
from desktop import Overlay, square_rect
from practice_engine import EngineResult, PracticeEngine, validated_board, validated_result
from recognition import (BoardRecognizer, Orientation, OVERLAY_ALPHA, OVERLAY_BGR,
                         calibration_is_black, remove_overlay_tints)
from tracker import PositionTracker, matching_path
from wayland_capture import FRAME_BYTES, HEADER


def synthetic_board(board, *, black=False):
    canvas = np.empty((512, 512, 3), dtype=np.uint8)
    for row in range(8):
        for column in range(8):
            tile = canvas[row * 64:(row + 1) * 64, column * 64:(column + 1) * 64]
            tile[:] = (135, 205, 220) if (row + column) % 2 else (54, 109, 146)
            file, rank = (7 - column, row) if black else (column, 7 - row)
            piece = board.piece_at(chess.square(file, rank))
            if piece:
                shade = 230 if piece.color else 33
                # Three independently spaced marks give each piece type its own silhouette.
                for bit in range(3):
                    x = 8 + bit * 16
                    y = 9 if piece.piece_type & (1 << bit) else 34
                    tile[y:y + 21, x:x + 13] = shade
    return canvas


class CaptureTests(unittest.TestCase):
    def test_transport_retains_partial_packet_and_uses_latest(self):
        def packet(timestamp, value):
            return HEADER.pack(timestamp, 2.5) + bytes([value]) * FRAME_BYTES
        stream = FrameStream()
        old, new, tail = packet(1, 13), packet(2, 42), packet(3, 28)
        self.assertEqual(stream.receive(old[:45]), (None, 0))
        decoded, count = stream.receive(old[45:] + new + tail[:100])
        self.assertEqual(count, 2)
        self.assertEqual(decoded[:2], (2, 2.5))
        self.assertTrue((decoded[2] == 42).all())
        decoded, count = stream.receive(tail[100:])
        self.assertEqual(count, 1)
        self.assertEqual(decoded[0], 3)


class RecognitionTests(unittest.TestCase):
    def test_orientation_and_incremental_recognition(self):
        board = chess.Board()
        for black in (False, True):
            with self.subTest(black=black):
                frame = synthetic_board(board, black=black)
                self.assertEqual(calibration_is_black(frame), black)
                recognizer = BoardRecognizer(frame, black=black)
                orientation = Orientation()
                observed = orientation.canonical(recognizer.scan(frame), board.board_fen())
                self.assertEqual(observed, chess.STARTING_BOARD_FEN)
                self.assertEqual(orientation.black, black)
                moved = board.copy()
                moved.push_uci("e2e4")
                new_image = synthetic_board(moved, black=black)
                observed = orientation.canonical(recognizer.scan(new_image), board.board_fen())
                self.assertEqual(observed, moved.board_fen())
                np.testing.assert_array_equal(recognizer.scan(new_image), recognizer.scan(new_image.copy()))

    def test_unknown_orientation_requires_exact_reference(self):
        board = chess.Board()
        recognizer = BoardRecognizer(synthetic_board(board))
        board.push_uci("e2e4")
        orientation = Orientation()
        self.assertIsNone(orientation.canonical(recognizer.scan(synthetic_board(board)), chess.STARTING_BOARD_FEN))

    def test_overlay_does_not_change_placement(self):
        board = chess.Board()
        clean = synthetic_board(board)
        recognizer = BoardRecognizer(clean)
        expected = ((6, 4, OVERLAY_BGR[0]), (4, 4, OVERLAY_BGR[1]))
        for alpha in (0.025, 0.12, OVERLAY_ALPHA / 255):
            with self.subTest(alpha=alpha):
                tinted = clean.copy()
                for row, column, colour in expected:
                    tile = tinted[row * 64:(row + 1) * 64, column * 64:(column + 1) * 64]
                    tile[:] = np.rint(tile * (1 - alpha) + np.array(colour) * alpha)
                self.assertEqual(recognizer.read(remove_overlay_tints(tinted, expected)), (board.board_fen(), 0))
                self.assertFalse(recognizer.motion)
        self.assertIs(remove_overlay_tints(clean, expected), clean)

    def test_rejects_bad_calibration(self):
        with self.assertRaises(ValueError):
            BoardRecognizer(np.zeros((512, 512, 3), dtype=np.uint8))

    @unittest.skipUnless(Path("calibration_debug.png").is_file() and Path("piece_templates.npy").is_file(),
                         "optional local recorded baseline frame/profile")
    def test_recorded_starting_position_with_existing_profile(self):
        recognizer = BoardRecognizer.load(Path("piece_templates.npy"))
        frame = cv2.imread("calibration_debug.png")
        self.assertEqual(recognizer.read(frame), (chess.STARTING_BOARD_FEN, 0))


class TrackingTests(unittest.TestCase):
    def setUp(self):
        self.tracker = PositionTracker()
        self.start = chess.STARTING_BOARD_FEN
        self.assertIsNone(self.tracker.observe(self.start, captured_at=1).fen)
        self.assertIsNotNone(self.tracker.observe(self.start, captured_at=1.1).fen)

    def test_zero_unknown_can_be_illegal_then_recover(self):
        illegal = "rnbqkbnr/pppppppp/8/8/4P3/5N2/PPPP1PPP/RNBQKB1R"
        self.tracker.observe(illegal, captured_at=2)
        self.assertIsNone(self.tracker.observe(illegal, captured_at=2.1).fen)
        self.assertEqual(self.tracker.board.fen(), chess.STARTING_FEN)
        board = chess.Board()
        board.push_uci("e2e4")
        placement = board.board_fen()
        self.assertIsNone(self.tracker.observe(placement, captured_at=3).fen)
        self.assertIsNone(self.tracker.observe(placement, captured_at=3).fen)
        self.assertEqual(self.tracker.observe(placement, captured_at=3.1).fen, board.fen())

    def test_unknown_and_stall_invalidate(self):
        self.assertIsNone(self.tracker.observe(self.start, unknown=1, captured_at=2).fen)
        self.assertIsNone(self.tracker.observe(self.start, captured_at=2.1).fen)
        self.assertIsNotNone(self.tracker.observe(self.start, captured_at=2.2).fen)
        self.tracker.invalidate("Stalled")
        self.assertIsNone(self.tracker.observe(self.start, captured_at=2.2).fen)
        self.assertIsNone(self.tracker.observe(self.start, captured_at=2.3).fen)
        self.assertIsNotNone(self.tracker.observe(self.start, captured_at=2.4).fen)

    def test_motion_breaks_confirmation_even_with_zero_unknown(self):
        board = chess.Board()
        board.push_uci("e2e4")
        moved = board.board_fen()
        self.tracker.observe(moved, captured_at=2)
        self.assertIsNone(self.tracker.observe(moved, captured_at=2.1, motion=True).fen)
        self.assertIsNone(self.tracker.observe(moved, captured_at=2.2).fen)
        self.assertEqual(self.tracker.observe(moved, captured_at=2.3).fen, board.fen())

    def test_requires_observed_start(self):
        board = chess.Board()
        board.push_uci("e2e4")
        tracker = PositionTracker()
        self.assertIsNone(tracker.observe(board.board_fen(), captured_at=1).fen)
        self.assertIsNone(tracker.observe(board.board_fen(), captured_at=2).fen)

    def test_preserves_history_when_pieces_return_to_start(self):
        board = chess.Board()
        for timestamp, move in enumerate(("g1f3", "g8f6", "f3g1", "f6g8"), 3):
            board.push_uci(move)
            self.tracker.observe(board.board_fen(), captured_at=timestamp)
            result = self.tracker.observe(board.board_fen(), captured_at=timestamp + 0.1)
            self.assertEqual(result.fen, board.fen())
        self.assertEqual(board.board_fen(), self.start)
        self.assertEqual(len(self.tracker.board.move_stack), 4)

    def test_recovers_two_unique_missed_plies(self):
        board = chess.Board()
        board.push_uci("e2e4")
        board.push_uci("d7d5")
        self.tracker.observe(board.board_fen(), captured_at=2)
        self.assertEqual(self.tracker.observe(board.board_fen(), captured_at=2.1).fen, board.fen())

    def test_ambiguous_missed_promotions_are_rejected(self):
        board = chess.Board("1r6/P7/4k3/8/8/8/8/4K3 w - - 0 1")
        expected = board.copy()
        expected.push_uci("a7a8q")
        expected.push_uci("b8a8")
        self.assertIsNone(matching_path(board, expected.board_fen()))
        self.tracker.board = board
        self.tracker.observe(expected.board_fen(), captured_at=2)
        self.assertIsNone(self.tracker.observe(expected.board_fen(), captured_at=2.1).fen)

    def test_rule_fixtures(self):
        fixture = Path(__file__).parent / "fixtures/practice_positions.json"
        for case in json.loads(fixture.read_text()):
            with self.subTest(case=case["name"]):
                board = validated_board(case["fen"])
                expected = validated_board(case["expected"])
                move = chess.Move.from_uci(case["move"])
                self.assertEqual(matching_path(board, expected.board_fen()), (move,))
                self.tracker.board = board
                self.tracker.observe(expected.board_fen(), captured_at=2)
                self.assertEqual(self.tracker.observe(expected.board_fen(), captured_at=2.1).fen, case["expected"])
                self.tracker = PositionTracker()
                self.tracker.synced = True


class EngineTests(unittest.TestCase):
    def test_fen_validation(self):
        self.assertTrue(validated_board(chess.STARTING_FEN).is_valid())
        for fen in (chess.STARTING_BOARD_FEN, "8/8/8/8/8/8/8/8 w - - 0 1", "garbage"):
            with self.subTest(fen=fen), self.assertRaises(ValueError):
                validated_board(fen)

    def test_rejects_illegal_or_empty_engine_analysis(self):
        for variation in ([], [chess.Move.from_uci("e2e5")]):
            with self.assertRaises(ValueError):
                validated_result(chess.Board(), {"pv": variation}, 1, 10)

    def test_persistent_engine_discards_replaced_and_disabled_results(self):
        started = Event()
        release = Event()
        reports = Queue()
        instances = []

        class Engine:
            def __init__(self):
                instances.append(self)
                self.calls = 0

            def analyse(self, board, limit):
                self.calls += 1
                if self.calls == 1:
                    started.set()
                    release.wait(2)
                return {"pv": [next(iter(board.legal_moves))], "score": chess.engine.PovScore(chess.engine.Cp(45), chess.WHITE)}

            def quit(self):
                pass

        analyzer = PracticeEngine(reports.put, engine_factory=Engine)
        try:
            future = time.monotonic() + 5
            analyzer.set_enabled(True)
            analyzer.submit(chess.STARTING_FEN, fresh_until=future)
            initial = reports.get(timeout=2)
            self.assertTrue(started.wait(2))
            board = chess.Board()
            board.push_uci("d2d4")
            analyzer.submit(board.fen(), fresh_until=future)
            replacement = reports.get(timeout=2)
            release.set()
            result = reports.get(timeout=2)
            self.assertEqual(result.revision, replacement.revision)
            self.assertTrue(analyzer.is_current(result))
            self.assertFalse(analyzer.is_current(initial))
            self.assertEqual(len(instances), 1)
            self.assertEqual(instances[0].calls, 2)
            analyzer.set_enabled(False)
            analyzer.set_enabled(True)
            self.assertFalse(analyzer.is_current(result))
            stale = EngineResult(analyzer.revision, "old", "d2d4")
            analyzer.submit(None, fresh_until=time.monotonic() - 1)
            self.assertFalse(analyzer.is_current(stale))
        finally:
            release.set()
            analyzer.close()


class OverlayTests(unittest.TestCase):
    def test_square_rect_covers_all_pixels(self):
        self.assertEqual(square_rect("a8", 515, 517), QRect(0, 0, 64, 65))
        self.assertEqual(square_rect("h1", 515, 517, black=True), QRect(0, 0, 64, 65))
        self.assertEqual(square_rect("a8", 515, 517, black=True).bottomRight(), QRect(0, 0, 515, 517).bottomRight())
        area = sum(square_rect(chess.square_name(square), 515, 517).width()
                   * square_rect(chess.square_name(square), 515, 517).height()
                   for square in chess.SQUARES)
        self.assertEqual(area, 515 * 517)

    def test_full_square_highlights_clear_on_orientation_change(self):
        app = QApplication.instance() or QApplication([])
        overlay = Overlay(QRect(40, 40, 512, 512))
        overlay.set_move("e2e4")
        image = overlay.grab().toImage()
        self.assertEqual(image.pixelColor(287, 420).alpha(), OVERLAY_ALPHA)
        self.assertEqual(image.pixelColor(289, 356).alpha(), 0)
        overlay.set_orientation(True)
        self.assertIsNone(overlay.move)
        self.assertFalse(overlay.isVisible())
        overlay.close()
        app.processEvents()


if __name__ == "__main__":
    unittest.main()
