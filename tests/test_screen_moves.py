import os
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import patch

import chess
import cv2

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QSettings
from PySide6.QtWidgets import QApplication

import capture
from board_alignment import find_board
from capture import FrameStream
from desktop import ChessLens
from game_review import GameReview
from recognition import BoardRecognizer
from screen_moves import bot_markers, is_bot_game, move_panel, ocr_config, read_panel, ScreenHistory
from test_chesslens import synthetic_board
from wayland_capture import FRAME_BYTES, HEADER, REVIEW_BYTES


SCREEN_GAME = b"+1. Nf3 d5 2. d4 Nc6 0-1"


def packet(pixels, bounds, metadata):
    return HEADER.pack(time.monotonic(), 1.0, *bounds) + pixels + metadata.ljust(REVIEW_BYTES, b"\0")


class ScreenMovesTests(unittest.TestCase):
    def test_complete_list_resolves_figurines_through_legal_history(self):
        rows = [[("f3", True), ("d5", False)], [("d4", False), ("c6", True)]]
        pgn = ScreenHistory("0-1", rows).to_pgn()
        self.assertEqual(pgn, SCREEN_GAME[1:].decode())
        self.assertTrue(GameReview(pgn).board_at(4).turn)

    def test_two_possible_figurines_are_rejected(self):
        # Both the queen and a bishop could move to e2 here.
        rows = [[("e4", False), ("e5", False)], [("e2", True)]]
        with self.assertRaisesRegex(ValueError, "multiple legal histories"):
            ScreenHistory("1-0", rows).to_pgn()

    @unittest.skipUnless(os.environ.get("CHESSLENS_MOVELIST_CAPTURE"), "optional screenshot of the completed game")
    def test_ocr_of_the_supplied_chess_com_screenshot(self):
        binary, language = ocr_config()
        frame = cv2.imread(str(Path(os.environ["CHESSLENS_MOVELIST_CAPTURE"])))
        bounds = find_board(frame, (0, 0, 0, 0), wider=True)
        self.assertEqual(bounds, (46, 72, 1216, 1216))
        panel = move_panel(frame, bounds)
        result, rows = read_panel(panel, binary=binary, language=language)
        self.assertEqual(ScreenHistory(result, rows).to_pgn(), SCREEN_GAME[1:].decode())
        with self.assertRaisesRegex(ValueError, "through its result"):
            read_panel(panel[:143], binary=binary, language=language)

    @unittest.skipUnless(os.environ.get("CHESSLENS_BOT_CAPTURE"), "optional screenshot of a bot game")
    def test_ocr_of_the_supplied_play_bots_screenshot(self):
        binary, language = ocr_config()
        frame = cv2.imread(os.environ["CHESSLENS_BOT_CAPTURE"])
        bounds = find_board(frame, (0, 0, 0, 0), wider=True)
        self.assertEqual(bounds, (513, 151, 1216, 1216))
        address, header = bot_markers(frame, bounds)
        self.assertTrue(is_bot_game((address, header), binary, language))
        self.assertFalse(is_bot_game((address * 0, header), binary, language))
        result, rows = read_panel(move_panel(frame, bounds), binary=binary, language=language, bot_game=True)
        self.assertEqual(result, "*")
        placement = "1r1q1rk1/1b2np1p/p1pp2p1/1p1P4/P3P3/1QN2N2/1P3PPP/R2R2K1"
        pgn = ScreenHistory(result, rows).to_pgn((placement, placement[::-1]))
        game = GameReview(pgn, bot_game=True)
        self.assertEqual(len(game.moves), 32)
        self.assertEqual(game.labels[-1], "16...Rb8")
        self.assertEqual(game.board_at(32).fen(), placement + " w - - 2 17")
        with self.assertRaises(ValueError):
            GameReview(pgn)

    def test_metadata_stays_bound_to_its_frame(self):
        stream = FrameStream(screen_review=True)
        shape = (46, 72, 1216, 1216)
        first = packet(bytes(FRAME_BYTES), shape, SCREEN_GAME)
        second = packet(bytes(FRAME_BYTES), shape, b"")
        self.assertEqual(stream.receive(first[:100]), (None, 0))
        stream.receive(first[100:] + second[:100])
        self.assertEqual(stream.review_data, SCREEN_GAME)
        stream.receive(second[100:])
        self.assertEqual(stream.review_data, b"")

    def test_full_monitor_analysis_waits_for_completed_history_and_clears_on_loss(self):
        app = QApplication.instance() or QApplication([])
        cv2.setNumThreads(1)
        heads = []

        class Analyzer:
            def __init__(self, _emit):
                pass

            def set_enabled(self, enabled):
                self.enabled = enabled

            def submit(self, fen, **kwargs):
                if self.enabled:
                    heads.append(fen)

            def close(self):
                pass

        class Pipe:
            def __init__(self):
                read, self.write = os.pipe()
                self.stdout = os.fdopen(read, "rb")
                self.closed = False

            def poll(self):
                return 0 if self.closed else None

            def terminate(self):
                self.closed = True
                os.close(self.write)

            def wait(self, **_):
                return 0

            def frame(self, pixels, bounds, metadata):
                data = memoryview(packet(pixels, bounds, metadata))
                while data:
                    data = data[os.write(self.write, data):]

        pipe = Pipe()
        with TemporaryDirectory() as directory:
            profile = Path(directory) / "pieces.npy"
            BoardRecognizer.calibrate(synthetic_board(chess.Board())).save(profile)
            settings = QSettings(str(Path(directory) / "settings.ini"), QSettings.Format.IniFormat)
            with (patch("desktop.GlobalShortcut.start"), patch.object(capture, "PROFILE_PATH", profile),
                  patch.object(capture.subprocess, "Popen", return_value=pipe) as helper,
                  patch.object(capture, "PracticeEngine", Analyzer)):
                window = ChessLens(settings=settings)
                try:
                    window.toggle_analysis()
                    board = GameReview(SCREEN_GAME[1:].decode()).board_at(4)
                    pixels = synthetic_board(board, black=True).tobytes()
                    bounds = (45, 38, 512, 512)

                    def feed(metadata, n):
                        for _ in range(n):
                            pipe.frame(pixels, bounds, metadata)
                            app.processEvents()
                            time.sleep(0.031)
                        app.processEvents()

                    self.assertIn("--screen-review", helper.call_args.args[0])
                    feed(b"", 5)
                    self.assertNotIn(board.fen(), heads)
                    feed(SCREEN_GAME, 9)
                    self.assertEqual(heads[-1], board.fen())
                    self.assertIn("Review · 2...Nc6 · White to move", window.details.text())
                    rows = [[("f3", True), ("d5", False)], [("d4", False), ("c6", True)]]
                    bot_metadata = b"*" + json.dumps(rows).encode()
                    feed(bot_metadata, 13)
                    self.assertIsNone(heads[-1])  # Black is at the bottom and it is White's turn.
                    pixels = synthetic_board(board).tobytes()
                    feed(bot_metadata, 13)
                    self.assertEqual(heads[-1], board.fen())
                    self.assertIn("Bot game · 2...Nc6 · White to move", window.details.text())
                    # A premove and the bot reply arrive between frames, while
                    # the sidebar no longer exposes a readable first row.
                    board.push_san("e3")
                    board.push_san("e5")
                    pixels = synthetic_board(board).tobytes()
                    feed(b"@", 12)
                    self.assertEqual(heads[-1], board.fen(en_passant="fen"))
                    # Three unseen plies exceed the bounded legal search.
                    # Independently matching the complete sidebar restores it.
                    for san in ("Be2", "Nf6", "O-O"):
                        board.push_san(san)
                    pixels = synthetic_board(board).tobytes()
                    feed(b"@Move 1 is outside the panel", 10)
                    self.assertIsNone(heads[-1])
                    self.assertIn("Uncertain", window.details.text())
                    board.push_san("Be7")
                    pixels = synthetic_board(board).tobytes()
                    rows.extend([[("e3", False), ("e5", False)],
                                 [("e2", True), ("f6", True)],
                                 [("O-O", False), ("e7", True)]])
                    feed(b"*" + json.dumps(rows).encode(), 13)
                    self.assertEqual(heads[-1], board.fen(en_passant="fen"))
                    board.reset()
                    pixels = synthetic_board(board, black=True).tobytes()
                    feed(b"@", 12)
                    self.assertIsNone(heads[-1])
                    board.push_san("d4")
                    pixels = synthetic_board(board, black=True).tobytes()
                    feed(b"@", 12)
                    self.assertEqual(heads[-1], board.fen(en_passant="fen"))
                    feed(b"", 4)
                    self.assertIsNone(heads[-1])
                finally:
                    window.close()
                    deadline = time.monotonic() + 3
                    while window.worker is not None and time.monotonic() < deadline:
                        app.processEvents()
                        time.sleep(0.02)
                    self.assertIsNone(window.worker)
