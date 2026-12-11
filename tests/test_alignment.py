"""Geometry and opening regressions, with an opt-in real capture replay."""
import os
from pathlib import Path
import unittest

import chess
import cv2
import numpy as np

from board_alignment import find_board, grid_intact
from desktop import square_rect
from recognition import BoardRecognizer, Orientation, calibration_is_black
from tracker import PositionTracker
from test_chesslens import synthetic_board


def checkerboard(size):
    axis = np.minimum(np.arange(size) * 8 // size, 7)
    light = (axis[:, None] + axis[None, :]) % 2 == 0
    return np.where(light[:, :, None], (208, 236, 235), (82, 149, 115)).astype(np.uint8)


class AlignmentTests(unittest.TestCase):
    def test_rough_native_alignment_at_multiple_sizes(self):
        for size in (352, 512, 799, 1216, 1217):
            with self.subTest(size=size):
                frame = np.full((size + 130, size + 122, 3), 39, dtype=np.uint8)
                x, y = 48, 51
                frame[y:y + size, x:x + size] = checkerboard(size)
                bounds = find_board(frame, (x + 14, y - 16, size - 30, size + 39))
                self.assertIsNotNone(bounds)
                left, top, width, height = bounds
                self.assertLessEqual(abs(left - x), 1)
                self.assertLessEqual(abs(top - y), 1)
                self.assertLessEqual(abs(left + width - x - size), 1)
                self.assertLessEqual(abs(top + height - y - size), 1)
                self.assertTrue(grid_intact(frame, bounds))
                shifted = np.roll(frame, 12, axis=1)
                self.assertFalse(grid_intact(shifted, bounds))
                for black in (False, True):
                    for square in chess.SQUARES:
                        rect = square_rect(chess.square_name(square), width, height, black=black)
                        col, rank = chess.square_file(square), chess.square_rank(square)
                        col, row = (7 - col, rank) if black else (col, 7 - rank)
                        for edge, expected in (
                            (left + rect.left(), x + col * size / 8),
                            (top + rect.top(), y + row * size / 8),
                            (left + rect.right() + 1, x + (col + 1) * size / 8),
                            (top + rect.bottom() + 1, y + (row + 1) * size / 8),
                        ):
                            self.assertLessEqual(abs(edge - expected), 1.6)

    def test_wider_search_reacquires_a_resized_board_elsewhere_in_the_area(self):
        frame = np.full((650, 750, 3), 33, dtype=np.uint8)
        old = 20, 24, 560, 560
        resized = 323, 241, 368, 368
        x, y, w, h = resized
        frame[y:y + h, x:x + w] = checkerboard(w)
        self.assertFalse(grid_intact(frame, old))
        self.assertIsNone(find_board(frame, old))
        self.assertEqual(find_board(frame, old, wider=True), resized)

    def test_no_grid_is_not_promoted_to_board(self):
        uniform = np.full((520, 520, 3), 90, dtype=np.uint8)
        self.assertIsNone(find_board(uniform, (10, 10, 500, 500)))
        stripes = checkerboard(520)
        stripes[:] = stripes[0]
        self.assertIsNone(find_board(stripes, (10, 10, 500, 500)))
        rectangle = cv2.resize(checkerboard(512), (524, 512), interpolation=cv2.INTER_NEAREST)
        self.assertIsNone(find_board(rectangle, (0, 0, 524, 512)))

    @unittest.skipUnless(os.environ.get("CHESSLENS_BLACK_CAPTURE"), "optional board-only native capture")
    def test_real_black_board_after_d4(self):
        frame = cv2.imread(str(Path(os.environ["CHESSLENS_BLACK_CAPTURE"])))
        height, width = frame.shape[:2]
        bounds = find_board(frame, (0, 0, width, height))
        self.assertEqual(bounds, (10, 8, 1216, 1216))
        x, y, w, h = bounds
        board_pixels = cv2.resize(frame[y:y + h, x:x + w], (512, 512), interpolation=cv2.INTER_AREA)
        assert_black_opening(self, board_pixels, "d2d4")
        legacy = BoardRecognizer.load(Path("piece_templates.npy"))
        self.assertGreater(legacy.read(cv2.resize(frame, (512, 512)))[1], 0)
        self.assertEqual(legacy.read(board_pixels)[1], 0)


def assert_black_opening(case, frame, uci):
    board = chess.Board()
    board.push_uci(uci)
    recognizer = BoardRecognizer.calibrate(frame)
    orientation = Orientation()
    placement = orientation.canonical(recognizer.scan(frame), chess.STARTING_BOARD_FEN,
                                      opening_side=calibration_is_black(frame))
    case.assertTrue(orientation.black)
    case.assertEqual(placement, board.board_fen())
    tracker = PositionTracker()
    pending = tracker.observe(placement, captured_at=1, black=True)
    offer = tracker.observe(placement, captured_at=1.1, black=True)
    denied = tracker.observe(placement, captured_at=1.2, black=True, confirmed_opening="a2a4")
    case.assertIsNone(pending.fen)
    case.assertIsNone(offer.fen)
    case.assertIsNone(denied.fen)
    case.assertEqual(offer.opening_move, uci)
    case.assertFalse(tracker.board.move_stack)
    result = tracker.observe(placement, captured_at=1.3, black=True, confirmed_opening=uci)
    case.assertEqual(result.fen, board.fen(en_passant="fen"))
    case.assertEqual(tracker.board.move_stack, board.move_stack)


class OpeningTests(unittest.TestCase):
    def test_white_pawn_and_knight_openings_from_black_view(self):
        for uci in ("d2d4", "e2e3", "g1f3", "b1c3"):
            with self.subTest(uci=uci):
                board = chess.Board()
                board.push_uci(uci)
                assert_black_opening(self, synthetic_board(board, black=True), uci)

    def test_conflicting_orientation_evidence_never_defaults_to_white(self):
        recognizer = BoardRecognizer.calibrate(synthetic_board(chess.Board()))
        squares = recognizer.scan(synthetic_board(chess.Board(), black=True))
        self.assertIsNone(Orientation().canonical(squares, chess.STARTING_BOARD_FEN, opening_side=False))
        self.assertIsNone(Orientation().canonical(squares, chess.STARTING_BOARD_FEN, opening_side=None))

    def test_second_ply_cannot_bootstrap_missing_history(self):
        board = chess.Board()
        board.push_uci("d2d4")
        board.push_uci("d7d5")
        tracker = PositionTracker()
        for timestamp in (1, 2):
            self.assertIsNone(tracker.observe(board.board_fen(), captured_at=timestamp, black=True).fen)
        self.assertFalse(tracker.board.move_stack)
