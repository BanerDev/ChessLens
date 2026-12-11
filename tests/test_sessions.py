"""Consecutive practice games through one capture worker and control window."""
from functools import partial
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import patch

import chess
import cv2

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QRect, QSettings
from PySide6.QtWidgets import QApplication

import capture
from desktop import ChessLens, saved_region, supported_screen
from game_review import GameReview
from practice_engine import PracticeEngine
from recognition import BoardRecognizer
from test_chesslens import synthetic_board
from tracker import PositionTracker
from wayland_capture import HEADER


class SessionTests(unittest.TestCase):
    def test_nonterminal_new_start_requires_an_irreversible_change(self):
        tracker = PositionTracker()
        starting = chess.STARTING_BOARD_FEN
        tracker.observe(starting, captured_at=1)
        tracker.observe(starting, captured_at=1.1)
        moved = chess.Board()
        moved.push_uci("d2d4")
        tracker.observe(moved.board_fen(), captured_at=2)
        tracker.observe(moved.board_fen(), captured_at=2.1)
        self.assertTrue(tracker.can_start_new_game)
        self.assertIsNone(tracker.observe(starting, captured_at=3).fen)
        self.assertEqual(tracker.observe(starting, captured_at=3.1).fen, chess.STARTING_FEN)
        self.assertFalse(tracker.board.move_stack)

    def test_terminal_repetition_remains_terminal_after_history_is_released(self):
        tracker = PositionTracker()
        board = chess.Board()
        tracker.observe(board.board_fen(), captured_at=1)
        tracker.observe(board.board_fen(), captured_at=1.1)
        for stamp, uci in enumerate(("g1f3", "g8f6", "f3g1", "f6g8") * 4, 2):
            board.push_uci(uci)
            tracker.observe(board.board_fen(), captured_at=stamp)
            result = tracker.observe(board.board_fen(), captured_at=stamp + 0.1)
        self.assertTrue(result.game_over)
        self.assertIn("Fivefold", result.message)
        self.assertFalse(tracker.board.move_stack)
        tracker.invalidate("Temporary obstruction")
        stable = tracker.observe(board.board_fen(), captured_at=30)
        self.assertEqual(stable, result)

    def test_saved_region_survives_reopening_settings(self):
        app = QApplication.instance() or QApplication([])
        screen = supported_screen()
        region = QRect(31, 36, 420, 420)
        with TemporaryDirectory() as directory:
            file = str(Path(directory) / "settings.ini")
            settings = QSettings(file, QSettings.Format.IniFormat)
            settings.setValue("capture/screen", screen.name())
            settings.setValue("capture/size", screen.size())
            settings.setValue("capture/region", region)
            settings.sync()
            reopened = QSettings(file, QSettings.Format.IniFormat)
            self.assertEqual(saved_region(reopened, screen), region.translated(screen.geometry().topLeft()))
            reopened.setValue("capture/region", QRect(-15, 0, 180, 180))
            self.assertIsNone(saved_region(reopened, screen))
        app.processEvents()

    def test_start_analysis_uses_the_full_monitor_even_with_a_saved_region(self):
        app = QApplication.instance() or QApplication([])
        screen = supported_screen()
        region = QRect(31, 36, 420, 420)
        with TemporaryDirectory() as directory:
            settings = QSettings(str(Path(directory) / "settings.ini"), QSettings.Format.IniFormat)
            settings.setValue("capture/screen", screen.name())
            settings.setValue("capture/size", screen.size())
            settings.setValue("capture/region", region)
            settings.sync()
            with patch("desktop.GlobalShortcut.start"), patch.object(ChessLens, "start_capture", autospec=True) as start:
                window = ChessLens(settings=settings)
                try:
                    app.processEvents()
                    start.assert_not_called()
                    window.toggle_analysis()
                    start.assert_called_once_with(window, screen.geometry(), screen_review=True)
                    self.assertIsNone(window.selector)
                finally:
                    window.close()

    def test_two_games_with_one_capture_and_analysis_toggle(self):
        app = QApplication.instance() or QApplication([])
        cv2.setNumThreads(1)
        screen = supported_screen()
        seen_engine_boards = []
        engines = []

        class Engine:
            def __init__(self):
                engines.append(self)

            def analyse(self, board, _limit):
                seen_engine_boards.append(board.copy())
                return {"pv": [next(iter(board.legal_moves))],
                        "score": chess.engine.PovScore(chess.engine.Cp(0), chess.WHITE)}

            def quit(self):
                pass

        class Pipe:
            def __init__(self):
                read_fd, self.write_fd = os.pipe()
                self.stdout = os.fdopen(read_fd, "rb")
                self.closed = False

            def poll(self):
                return 0 if self.closed else None

            def terminate(self):
                self.closed = True
                os.close(self.write_fd)

            def wait(self, **_):
                return 0

            def frame(self, pixels, bounds):
                data = memoryview(HEADER.pack(time.monotonic(), 1, *bounds) + pixels)
                while data:
                    data = data[os.write(self.write_fd, data):]

        pipe = Pipe()
        with TemporaryDirectory() as directory:
            file = Path(directory) / "settings.ini"
            profile = Path(directory) / "pieces.npy"
            settings = QSettings(str(file), QSettings.Format.IniFormat)
            BoardRecognizer.calibrate(synthetic_board(chess.Board())).save(profile)
            with (patch("desktop.GlobalShortcut.start"), patch.object(capture, "PROFILE_PATH", profile),
                  patch.object(capture.subprocess, "Popen", return_value=pipe) as start_helper,
                  patch.object(capture, "PracticeEngine", partial(PracticeEngine, engine_factory=Engine))):
                window = ChessLens(settings=settings)
                try:
                    rough = QRect(100, 30, 500, 500).translated(screen.geometry().topLeft())
                    window.start_capture(rough, save=True)
                    worker = window.worker
                    window.toggle_analysis()
                    first_bounds = (100, 31, 480, 480)
                    second_bounds = (130, 74, 410, 410)

                    def observe(board, black, bounds, *, highlighted=None):
                        pixels = synthetic_board(board, black=black).tobytes()
                        fen = board.fen(en_passant="fen")
                        deadline = time.monotonic() + 3
                        while time.monotonic() < deadline:
                            pipe.frame(pixels, bounds)
                            app.processEvents()
                            time.sleep(0.032)
                            app.processEvents()
                            if (window.details.toolTip() == fen and window.overlay.black == black
                                    and (highlighted is None or bool(window.overlay.move) == highlighted)):
                                return
                        self.fail(window.details.text() + " · " + window.analysis_status.text())

                    board = chess.Board()
                    observe(board, False, first_bounds, highlighted=True)
                    self.assertEqual(saved_region(QSettings(str(file), QSettings.Format.IniFormat), screen), rough)
                    for move in ("f3", "e5", "g4", "Qh4#"):
                        board.push_san(move)
                        observe(board, False, first_bounds, highlighted=False if board.is_game_over() else None)
                    self.assertIn("Checkmate", window.details.text())
                    self.assertTrue(window.enabled)

                    board = chess.Board()
                    observe(board, True, second_bounds, highlighted=False)
                    self.assertEqual(window.overlay.geometry(), QRect(*second_bounds).translated(screen.geometry().topLeft()))
                    self.assertTrue(window.enabled)
                    window.toggle_analysis()
                    analyzed = len(seen_engine_boards)
                    board.push_san("d4")
                    observe(board, True, second_bounds, highlighted=False)
                    self.assertEqual(len(seen_engine_boards), analyzed)
                    window.toggle_analysis()
                    observe(board, True, second_bounds, highlighted=True)
                    self.assertEqual(seen_engine_boards[-1].move_stack, board.move_stack)
                    for move in ("Nf6", "c4", "e6"):
                        board.push_san(move)
                        observe(board, True, second_bounds)
                    pipe.frame(synthetic_board(board, black=True).tobytes(), (0, 0, 0, 0))
                    deadline = time.monotonic() + 1
                    while window.aligned and time.monotonic() < deadline:
                        app.processEvents()
                        time.sleep(0.02)
                    self.assertFalse(window.aligned)
                    board.push_san("Nc3")
                    third_bounds = (140, 64, 400, 400)
                    observe(board, True, third_bounds, highlighted=True)
                    self.assertEqual(seen_engine_boards[-1].move_stack, board.move_stack)
                    self.assertEqual(window.overlay.geometry(), QRect(*third_bounds).translated(screen.geometry().topLeft()))
                    # A completed-game review matches an unrelated position and submits
                    # the exported move stack, even when the side at the bottom is Black.
                    pgn = Path(directory) / "review.pgn"
                    pgn.write_text("1. Nf3 d5 2. d4 Nc6 0-1")
                    review = GameReview(pgn.read_text())
                    with (patch("desktop.QFileDialog.getOpenFileName", return_value=(str(pgn), "")),
                          patch("desktop.QInputDialog.getItem",
                                return_value=("Match the visible board automatically", True))):
                        window.open_review()
                    self.assertFalse(window.enabled)
                    window.toggle_analysis()
                    reviewed = review.board_at(4)
                    observe(reviewed, True, third_bounds, highlighted=True)
                    self.assertIn("Review · 2...Nc6 · White to move", window.details.text())
                    self.assertEqual(seen_engine_boards[-1].move_stack, reviewed.move_stack)

                    out_of_review = reviewed.copy()
                    out_of_review.push_san("c4")
                    pixels = synthetic_board(out_of_review, black=True).tobytes()
                    deadline = time.monotonic() + 2
                    while time.monotonic() < deadline:
                        pipe.frame(pixels, third_bounds)
                        app.processEvents()
                        time.sleep(0.032)
                        if window.overlay.move is None and "does not match" in window.details.text():
                            break
                    self.assertIsNone(window.overlay.move)
                    self.assertIn("does not match", window.details.text())
                    self.assertIs(window.worker, worker)
                    self.assertEqual(start_helper.call_count, 1)
                    self.assertEqual(len(engines), 1)
                finally:
                    window.close()
                    deadline = time.monotonic() + 3
                    while window.worker is not None and time.monotonic() < deadline:
                        app.processEvents()
                        time.sleep(0.02)
                    self.assertIsNone(window.worker)
