"""Reconstruct verified positions from a completed game's PGN."""
from collections import defaultdict
from dataclasses import dataclass
from io import StringIO

import chess
import chess.pgn

from tracker import SETTLE_SECONDS, Tracking

MAX_PGN_BYTES = 1_000_000
COMPLETED_RESULTS = {"1-0", "0-1", "1/2-1/2"}


class CompletedGameBuilder(chess.pgn.GameBuilder):
    def __init__(self):
        super().__init__()
        self.movetext_result = None

    def visit_result(self, result):
        self.movetext_result = result
        super().visit_result(result)

    def handle_error(self, error):
        self.game.errors.append(error)


class GameReview:
    def __init__(self, text, *, bot_game=False):
        stream = StringIO(text.lstrip("\ufeff"))
        builder = CompletedGameBuilder()

        def visitor():
            return builder

        game = chess.pgn.read_game(stream, Visitor=visitor)
        if game is None or game.errors or chess.pgn.read_game(stream, Visitor=chess.pgn.SkipVisitor) is not None:
            raise ValueError("Choose a valid PGN containing one complete game.")
        results = COMPLETED_RESULTS | {"*"} if bot_game else COMPLETED_RESULTS
        if builder.movetext_result not in results or game.headers.get("Result") != builder.movetext_result:
            raise ValueError("The PGN must record a completed game and a consistent result.")

        self.initial = game.board()
        if type(self.initial) is not chess.Board or self.initial.chess960 or not self.initial.is_valid():
            raise ValueError("Choose a valid standard-chess PGN.")

        self.moves = tuple(game.mainline_moves())
        self._placements = defaultdict(list)
        self.labels = ["Starting position"]
        board = self.initial.copy()
        self._placements[board.board_fen()].append(0)
        for ply, move in enumerate(self.moves, 1):
            if board.is_game_over() or move not in board.legal_moves:
                raise ValueError("The PGN contains a move after the game ended or an illegal move.")
            separator = "." if board.turn == chess.WHITE else "..."
            self.labels.append(f"{board.fullmove_number}{separator}{board.san(move)}")
            board.push(move)
            self._placements[board.board_fen()].append(ply)

    def matching_plies(self, placement):
        return self._placements.get(placement, ())

    def board_at(self, ply):
        board = self.initial.copy()
        for move in self.moves[:ply]:
            board.push(move)
        return board


@dataclass(frozen=True)
class ReviewSelection:
    game: GameReview
    ply: int | None
    bot_game: bool = False


class ReviewTracker:
    def __init__(self, selection):
        self.selection = selection
        self.reset()

    def reset(self):
        self.match = None
        self.since = 0.0
        self.board = None

    def observe(self, placements, *, captured_at, motion=False):
        if motion or any("?" in placement for placement in placements):
            self.reset()
            return Tracking("Review · waiting for a clear board"), None
        matches = [
            (ply, bool(black))
            for black, placement in enumerate(placements)
            for ply in self.selection.game.matching_plies(placement)
            if self.selection.ply is None or ply == self.selection.ply
        ]
        if len(matches) != 1:
            self.reset()
            if matches:
                return Tracking("Review · position repeats. Open the PGN and choose the exact move"), None
            return Tracking("Review · visible board does not match the selected PGN position"), None

        ply, black = matches[0]
        if self.match != matches[0]:
            self.match = matches[0]
            self.since = captured_at
            self.board = None
        if captured_at - self.since < SETTLE_SECONDS:
            return Tracking("Review · waiting for the board to settle"), black

        if self.board is None:
            self.board = self.selection.game.board_at(ply)
        turn = "White" if self.board.turn else "Black"
        label = self.selection.game.labels[ply]
        terminal = self.board.is_game_over()
        mode = "Bot game" if self.selection.bot_game else "Review"
        message = f"{mode} · {label} · " + ("game over" if terminal else f"{turn} to move")
        return Tracking(message, self.board.fen(en_passant="fen"), terminal), black
