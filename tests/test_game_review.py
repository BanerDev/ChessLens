import unittest

import chess

from game_review import GameReview, ReviewSelection, ReviewTracker


class CompletedGameReviewTests(unittest.TestCase):
    def test_read_screenshot_move_sequence_and_match_both_orientations(self):
        game = GameReview("[Result \"0-1\"]\n\n1. Nf3 d5 2. d4 Nc6 0-1")
        board = game.board_at(4)
        fen = "r1bqkbnr/ppp1pppp/2n5/3p4/3P4/5N2/PPP1PPPP/RNBQKB1R w KQkq - 1 3"
        self.assertEqual(board.fen(en_passant="fen"), fen)
        for black in (False, True):
            with self.subTest(black=black):
                tracker = ReviewTracker(ReviewSelection(game, None))
                white = board.board_fen()
                placements = (white[::-1], white) if black else (white, white[::-1])
                first, _ = tracker.observe(placements, captured_at=1)
                result, shown_black = tracker.observe(placements, captured_at=1.1)
                self.assertIsNone(first.fen)
                self.assertEqual(result.fen, fen)
                self.assertEqual(shown_black, black)
                self.assertEqual(result.message, "Review · 2...Nc6 · White to move")
                self.assertEqual([move.uci() for move in tracker.board.move_stack],
                                 ["g1f3", "d7d5", "d2d4", "b8c6"])
                rejected, _ = tracker.observe(("?", "?"), captured_at=2)
                self.assertIsNone(rejected.fen)
                self.assertIsNone(tracker.board)

    def test_en_passant_castling_rights_and_move_counters(self):
        game = GameReview("1. e4 a6 2. e5 d5 3. exd6 0-1")
        before_capture = game.board_at(4)
        self.assertEqual(before_capture.fen(en_passant="fen").split()[1:], ["w", "KQkq", "d6", "0", "3"])
        self.assertTrue(before_capture.has_legal_en_passant())
        self.assertEqual(game.board_at(5).fen(en_passant="fen").split()[1:], ["b", "KQkq", "-", "0", "3"])

        king_game = GameReview("1. e4 e5 2. Ke2 Ke7 3. Ke1 Ke8 1/2-1/2")
        self.assertEqual(king_game.board_at(6).fen(en_passant="fen").split()[1:], ["w", "-", "-", "4", "4"])

        castled = GameReview("1. e4 e5 2. Nf3 Nc6 3. Bc4 Nf6 4. O-O 1-0").board_at(7)
        self.assertEqual(castled.piece_at(chess.G1).symbol(), "K")
        self.assertEqual(castled.piece_at(chess.F1).symbol(), "R")
        self.assertEqual(castled.castling_xfen(), "kq")

    def test_repeated_placement_requires_exact_ply(self):
        game = GameReview("1. Nf3 Nf6 2. Ng1 Ng8 1/2-1/2")
        initial = chess.STARTING_BOARD_FEN
        placements = initial, initial[::-1]
        automatic = ReviewTracker(ReviewSelection(game, None))
        ambiguous, black = automatic.observe(placements, captured_at=1)
        self.assertIsNone(black)
        self.assertIsNone(ambiguous.fen)
        self.assertIn("position repeats", ambiguous.message)

        exact = ReviewTracker(ReviewSelection(game, 4))
        exact.observe(placements, captured_at=1)
        result, black = exact.observe(placements, captured_at=1.1)
        self.assertEqual(result.fen.split()[4:], ["4", "3"])
        self.assertFalse(black)
        other = game.board_at(2).board_fen()
        absent, _ = exact.observe((other, other[::-1]), captured_at=2)
        self.assertIsNone(absent.fen)

    def test_in_progress_invalid_conflicting_and_multiple_games_are_rejected(self):
        for text in ("1. e4 e5 *", "1. e5 0-1", "[Result \"1-0\"]\n\n1. d4 0-1",
                     "1. e4 0-1\n\n1. d4 1-0", '[Variant "Crazyhouse"]\n\n1. d4 1-0'):
            with self.subTest(text=text), self.assertRaises(ValueError):
                GameReview(text)

    def test_terminal_position_carries_fen_and_suppresses_analysis_flag(self):
        game = GameReview("1. f3 e5 2. g4 Qh4# 0-1")
        tracker = ReviewTracker(ReviewSelection(game, None))
        placement = game.board_at(4).board_fen()
        tracker.observe((placement, placement[::-1]), captured_at=1)
        result, _ = tracker.observe((placement, placement[::-1]), captured_at=1.1)
        self.assertTrue(result.game_over)
        self.assertTrue(tracker.board.is_checkmate())
