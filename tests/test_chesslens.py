from pathlib import Path
import json
import os
from queue import Queue
from tempfile import TemporaryDirectory
from threading import Event
from unittest.mock import patch
import time
import unittest

import chess
import chess.engine
import cv2
import numpy as np

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QRect
from PySide6.QtWidgets import QApplication, QPushButton

from capture import FrameStream, analysis_fen
from desktop import ChessLens, Overlay, square_rect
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
            return HEADER.pack(timestamp, 2.5, 55, 74, 1217, 1217) + bytes([value]) * FRAME_BYTES
        stream = FrameStream()
        old, new, tail = packet(1, 13), packet(2, 42), packet(3, 28)
        self.assertEqual(stream.receive(old[:45]), (None, 0))
        decoded, count = stream.receive(old[45:] + new + tail[:100])
        self.assertEqual(count, 2)
        self.assertEqual(decoded[:2], (2, 2.5))
        self.assertTrue((decoded[2] == 42).all())
        self.assertEqual(decoded[3], (55, 74, 1217, 1217))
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
                observed = orientation.canonical(recognizer.scan(frame), board.board_fen(), opening_side=black)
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

    def test_overlay_over_site_move_colours_preserves_the_current_piece(self):
        board = chess.Board()
        board.push_san("e4")
        board.push_san("d5")
        clean = synthetic_board(board)
        recognizer = BoardRecognizer(synthetic_board(chess.Board()))
        tile = clean[192:256, 192:256]
        tile[(tile == tile[0, 0]).all(axis=2)] = (70, 190, 200)
        expected = ((4, 4, OVERLAY_BGR[0]), (3, 3, OVERLAY_BGR[1]))
        backgrounds = np.full((8, 8, 3), np.nan)
        self.assertIs(remove_overlay_tints(clean, clean_backgrounds=backgrounds), clean)
        tinted = clean.copy()
        for row, column, colour in expected:
            tile = tinted[row * 64:(row + 1) * 64, column * 64:(column + 1) * 64]
            tile[:] = np.rint(tile * 0.7 + np.array(colour) * 0.3)

        self.assertNotEqual(recognizer.read(remove_overlay_tints(tinted, expected))[0], board.board_fen())
        corrected = remove_overlay_tints(tinted, expected, clean_backgrounds=backgrounds)
        self.assertEqual(recognizer.read(corrected), (board.board_fen(), 0))
        self.assertLessEqual(cv2.absdiff(corrected, clean).max(), 1)

        # Current pixels must still reflect a physical move, even while the
        # previous recommendation is visible for a few capture frames.
        board.push_san("exd5")
        after = synthetic_board(board)
        for row, column, colour in expected:
            tile = after[row * 64:(row + 1) * 64, column * 64:(column + 1) * 64]
            tile[:] = np.rint(tile * 0.7 + np.array(colour) * 0.3)
        corrected = remove_overlay_tints(after, expected, clean_backgrounds=backgrounds)
        self.assertEqual(recognizer.read(corrected), (board.board_fen(), 0))

    def test_fading_previous_highlight_on_a_reused_square(self):
        clean = synthetic_board(chess.Board())
        tinted = clean.copy()
        tile = tinted[384:448, 256:320]
        tile[:] = np.rint(tile * 0.8 + 0.2 * np.array(OVERLAY_BGR[1]))
        both = ((6, 4, OVERLAY_BGR[0]), (6, 4, OVERLAY_BGR[1]))
        corrected = remove_overlay_tints(tinted, both)
        self.assertLessEqual(cv2.absdiff(corrected, clean).max(), 1)

    def test_rejects_bad_calibration(self):
        with self.assertRaises(ValueError):
            BoardRecognizer(np.zeros((512, 512, 3), dtype=np.uint8))

    def test_rejects_archive_disguised_as_calibration_profile(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "piece_templates.npy"
            with path.open("wb") as stream:
                np.savez(stream, unrelated=np.array([1]))
            with self.assertRaises(ValueError):
                BoardRecognizer.load(path)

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
        self.assertEqual(self.tracker.observe(placement, captured_at=3.1).fen, board.fen(en_passant="fen"))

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
        self.assertEqual(self.tracker.observe(moved, captured_at=2.3).fen, board.fen(en_passant="fen"))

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
            self.assertEqual(result.fen, board.fen(en_passant="fen"))
        self.assertEqual(board.board_fen(), self.start)
        self.assertEqual(len(self.tracker.board.move_stack), 4)

    def test_recovers_two_unique_missed_plies(self):
        board = chess.Board()
        board.push_uci("e2e4")
        board.push_uci("d7d5")
        self.tracker.observe(board.board_fen(), captured_at=2)
        self.assertEqual(self.tracker.observe(board.board_fen(), captured_at=2.1).fen, board.fen(en_passant="fen"))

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


class ReleasePracticeTests(unittest.TestCase):
    def tracked_transition(self, initial, uci):
        tracker = PositionTracker()
        tracker.board = initial.copy()
        tracker.synced = True
        expected = initial.copy()
        expected.push_uci(uci)
        self.assertIsNone(tracker.observe(expected.board_fen(), captured_at=1).fen)
        result = tracker.observe(expected.board_fen(), captured_at=1.1)
        self.assertEqual(result.fen, expected.fen(en_passant="fen"))
        return tracker, result

    def test_complete_offline_games_in_both_orientations(self):
        fixtures = (Path(__file__).parent / "fixtures/complete_games.txt").read_text().splitlines()
        for game in (line for line in fixtures if line and not line.startswith("#")):
            for black in (False, True):
                with self.subTest(game=game, black=black):
                    board = chess.Board()
                    tracker = PositionTracker()
                    opening_frame = synthetic_board(board, black=black)
                    recognizer = BoardRecognizer.calibrate(opening_frame)
                    orientation = Orientation()
                    timestamp = 1.0
                    for san in (None, *game.split()):
                        if san is not None:
                            board.push_san(san)
                        frame = synthetic_board(board, black=black)
                        for offset in (0.0, 0.04, 0.14):
                            squares = recognizer.scan(frame)
                            placement = orientation.canonical(squares, tracker.board.board_fen(), opening_side=black)
                            result = tracker.observe(placement, motion=recognizer.motion,
                                                     captured_at=timestamp + offset)
                        timestamp += 0.2
                        self.assertEqual(orientation.black, black)
                        self.assertEqual(result.fen, board.fen(en_passant="fen"))
                        self.assertEqual(tracker.board.move_stack, [] if board.is_game_over() else board.move_stack)
                        expected = result.fen if board.turn != black and not board.is_game_over() else None
                        self.assertEqual(analysis_fen(result, tracker.board.turn, orientation.black), expected)
                    self.assertTrue(board.is_checkmate())
                    self.assertTrue(result.game_over)
                    self.assertIn("Checkmate", result.message)

    def test_all_castlings_and_permanent_loss_of_rights(self):
        for color in ("w", "b"):
            rank = "1" if color == "w" else "8"
            opponent = "8" if color == "w" else "1"
            rights = ("K", "Q") if color == "w" else ("k", "q")
            fen = f"r3k2r/8/8/8/8/8/8/R3K2R {color} KQkq - 0 1"
            for destination in ("g", "c"):
                tracker, _ = self.tracked_transition(chess.Board(fen), f"e{rank}{destination}{rank}")
                self.assertTrue(tracker.board.is_castling(tracker.board.pop()))
            for start, end, lost in (("e", "f", rights), ("a", "b", rights[1:]), ("h", "g", rights[:1])):
                with self.subTest(color=color, moved=start):
                    board = chess.Board(fen)
                    tracker = PositionTracker()
                    tracker.board = board.copy()
                    tracker.synced = True
                    moves = (f"{start}{rank}{end}{rank}", f"e{opponent}d{opponent}",
                             f"{end}{rank}{start}{rank}", f"d{opponent}e{opponent}")
                    for stamp, move in enumerate(moves, 2):
                        board.push_uci(move)
                        tracker.observe(board.board_fen(), captured_at=stamp)
                        result = tracker.observe(board.board_fen(), captured_at=stamp + 0.1)
                        self.assertEqual(result.fen, board.fen(en_passant="fen"))
                    self.assertEqual(board.board_fen(), fen.split()[0])
                    for right in lost:
                        self.assertNotIn(right, result.fen.split()[2])
                    self.assertEqual(result.fen.split()[4:], ["4", "3"])

    def test_all_promotions_for_each_color(self):
        for fen, squares in (("4k3/P7/8/8/8/8/8/4K3 w - - 0 1", "a7a8"),
                             ("4k3/8/8/8/8/8/7p/4K3 b - - 0 1", "h2h1")):
            for promotion in "qrbn":
                with self.subTest(squares=squares, promotion=promotion):
                    tracker, _ = self.tracked_transition(chess.Board(fen), squares + promotion)
                    self.assertEqual(tracker.board.piece_at(chess.parse_square(squares[2:])).symbol().lower(),
                                     promotion)

    def test_en_passant_target_expires_for_each_color(self):
        for fen, push, capture in (("4k3/3p4/8/4P3/8/8/8/4K3 b - - 0 2", "d7d5", "e5d6"),
                                   ("4k3/8/8/8/4p3/8/3P4/4K3 w - - 0 2", "d2d4", "e4d3")):
            with self.subTest(push=push):
                tracker, result = self.tracked_transition(chess.Board(fen), push)
                self.assertEqual(result.fen.split()[3], capture[2:])
                self.assertTrue(tracker.board.has_legal_en_passant())
                taken, _ = self.tracked_transition(tracker.board, capture)
                self.assertIsNone(taken.board.piece_at(chess.parse_square(push[2:])))
                king_move = "e1f1" if tracker.board.turn else "e8f8"
                declined, result = self.tracked_transition(tracker.board, king_move)
                self.assertFalse(declined.board.has_legal_en_passant())
                self.assertEqual(result.fen.split()[3:5], ["-", "1"])

    def test_stalemate_is_terminal(self):
        board = chess.Board("7k/5K2/8/6Q1/8/8/8/8 w - - 0 1")
        tracker, result = self.tracked_transition(board, "g5g6")
        self.assertTrue(tracker.board.is_stalemate())
        self.assertTrue(result.game_over)
        self.assertEqual(result.message, "Stalemate · Draw")
        self.assertIsNone(analysis_fen(result, chess.BLACK, True))

    def test_detects_a_board_flip_without_resetting_history(self):
        board = chess.Board()
        tracker = PositionTracker()
        recognizer = BoardRecognizer.calibrate(synthetic_board(board))
        orientation = Orientation()
        for timestamp, move in ((1, None), (2, "e2e4"), (3, "e7e5")):
            if move:
                board.push_uci(move)
            black = timestamp == 3
            frame = synthetic_board(board, black=black)
            if black:
                before = tracker.board
                placement = orientation.canonical(recognizer.scan(synthetic_board(before, black=True)), before.board_fen(), opening_side=True)
                self.assertEqual(placement, before.board_fen())
            for offset in (0.0, 0.04, 0.14):
                squares = recognizer.scan(frame)
                placement = orientation.canonical(squares, tracker.board.board_fen(), opening_side=black)
                result = tracker.observe(placement, captured_at=timestamp + offset, motion=recognizer.motion)
            self.assertEqual(result.fen, board.fen(en_passant="fen"))
            self.assertEqual(orientation.black, black)
        self.assertEqual(tracker.board.move_stack, board.move_stack)
        self.assertIsNone(analysis_fen(result, chess.WHITE, True))

    def test_partial_occlusion_clears_and_then_recovers(self):
        board = chess.Board()
        for black in (False, True):
            tracker = PositionTracker()
            recognizer = BoardRecognizer.calibrate(synthetic_board(board, black=black))
            orientation = Orientation()
            clean = synthetic_board(board, black=black)
            obstructed = clean.copy()
            obstructed[93:180, 120:220] = (180, 180, 180)
            times = ((1, clean), (1.1, clean), (2, obstructed), (2.1, obstructed),
                     (3, clean), (3.1, clean), (3.21, clean))
            results = []
            for stamp, frame in times:
                squares = recognizer.scan(frame)
                placement = orientation.canonical(squares, tracker.board.board_fen(), opening_side=black)
                status = tracker.observe(placement, int((squares == "?").sum()),
                                         captured_at=stamp, motion=recognizer.motion)
                results.append(status.fen)
            self.assertEqual(results, [None, chess.STARTING_FEN, None, None, None, None, chess.STARTING_FEN])

    def test_same_occupancy_with_misplaced_piece_pairs_rejects_calibration(self):
        frame = synthetic_board(chess.Board())
        frame[0:64, 0:64], frame[0:64, 128:192] = (
            frame[0:64, 128:192].copy(), frame[0:64, 0:64].copy())
        with self.assertRaises(ValueError):
            BoardRecognizer.calibrate(frame)

    def test_every_overlay_square_in_both_orientations(self):
        for black in (False, True):
            mapped = set()
            for square in chess.SQUARES:
                file, rank = chess.square_file(square), chess.square_rank(square)
                x, y = (7 - file, rank) if black else (file, 7 - rank)
                rect = square_rect(chess.square_name(square), 512, 512, black=black)
                self.assertEqual(rect, QRect(x * 64, y * 64, 64, 64))
                mapped.add(rect.getRect())
            self.assertEqual(len(mapped), 64)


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

    def test_engine_receives_an_independent_move_history(self):
        reports = Queue()
        started = Event()
        release = Event()
        received = []

        class Engine:
            def analyse(self, board, limit):
                started.set()
                release.wait(2)
                received.extend(board.move_stack)
                return {"pv": [next(iter(board.legal_moves))],
                        "score": chess.engine.PovScore(chess.engine.Cp(0), chess.WHITE)}

            def quit(self):
                pass

        analyzer = PracticeEngine(reports.put, engine_factory=Engine)
        try:
            board = chess.Board()
            first = board.push_uci("e2e4")
            analyzer.set_enabled(True)
            analyzer.submit(board.fen(en_passant="fen"), board=board,
                            fresh_until=time.monotonic() + 5)
            self.assertIsNone(reports.get(timeout=2).move)
            self.assertTrue(started.wait(2))
            board.push_uci("e7e5")
            release.set()
            self.assertIsNotNone(reports.get(timeout=2).move)
            self.assertEqual(received, [first])
        finally:
            release.set()
            analyzer.close()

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
            analyzer.submit(board.fen(), fresh_until=time.monotonic() - 1)
            self.assertFalse(analyzer.is_current(result))
            analyzer.submit(board.fen(), fresh_until=future)
            refreshed = reports.get(timeout=2)
            self.assertGreater(refreshed.revision, result.revision)
            self.assertTrue(analyzer.is_current(reports.get(timeout=2)))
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
    def test_two_main_controls(self):
        app = QApplication.instance() or QApplication([])
        with patch("desktop.GlobalShortcut.start"):
            window = ChessLens()
            self.assertCountEqual([button.text() for button in window.findChildren(QPushButton)],
                                  ["Select Region", "Start Analysis"])
            window.close()
        app.processEvents()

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
