"""Recover the game state from independently observed piece placements."""
from dataclasses import dataclass

import chess

SETTLE_SECONDS = 0.080


def initial_white_moves():
    board = chess.Board()
    positions = {}
    ambiguous = set()
    for move in list(board.legal_moves):
        board.push(move)
        placement = board.board_fen()
        if placement in positions:
            ambiguous.add(placement)
        positions[placement] = move
        board.pop()
    return {placement: move for placement, move in positions.items() if placement not in ambiguous}


WHITE_OPENINGS = initial_white_moves()


@dataclass(frozen=True)
class Tracking:
    message: str
    fen: str | None = None
    game_over: bool = False
    opening_move: str | None = None


def placement_key(board):
    return (
        board.pawns, board.knights, board.bishops, board.rooks,
        board.queens, board.kings, board.occupied_co[chess.WHITE],
    )


def matching_path(board, placement):
    try:
        target = chess.BaseBoard(placement)
    except ValueError:
        return None
    if target.king(chess.WHITE) is None or target.king(chess.BLACK) is None:
        return None
    key = placement_key(target)
    trial = board.copy(stack=False)
    match = None

    def matches():
        return placement_key(trial) == key

    for first in list(trial.legal_moves):
        trial.push(first)
        if matches():
            if match is not None:
                return None
            match = (first,)
        for second in list(trial.legal_moves):
            trial.push(second)
            if matches():
                if match is not None:
                    return None
                match = (first, second)
            trial.pop()
        trial.pop()
    return match


class PositionTracker:
    def __init__(self):
        self.board = chess.Board()
        self.synced = False
        self.terminal = None
        self.last_observed = -float("inf")
        self.pending = None
        self.pending_since = 0.0
        self.rejected = None
        self.result = Tracking("Show the standard starting position")

    @property
    def can_start_new_game(self):
        # Standard chess cannot return to its starting placement after a pawn
        # leaves its home rank or a capture reduces the number of pieces.
        return self.terminal is not None or (
            self.synced and (self.board.pawns != (chess.BB_RANK_2 | chess.BB_RANK_7)
                             or self.board.occupied.bit_count() < 32)
        )

    def invalidate(self, message):
        self.pending = None
        self.result = Tracking(message)
        return self.result

    def observe(self, placement, unknown=0, *, captured_at, motion=False, black=False, confirmed_opening=None):
        if captured_at <= self.last_observed:
            return self.result
        self.last_observed = captured_at

        if unknown or "?" in placement:
            return self.invalidate("Waiting for a clear board")
        if motion:
            return self.invalidate("Waiting for board motion to stop")

        current = self.board.board_fen()
        initial = placement == chess.STARTING_BOARD_FEN
        opening = WHITE_OPENINGS.get(placement) if black and (not self.synced or self.terminal) else None
        new_game = self.synced and ((initial and current != placement and self.can_start_new_game)
                                    or (opening is not None and self.terminal is not None))
        if self.terminal:
            if placement == current:
                self.pending = None
                self.result = self.terminal
                return self.result
            if not new_game:
                return self.invalidate("Game complete · waiting for the next starting position")
        elif not self.synced and not initial and opening is None:
            return self.invalidate("Waiting for the starting position")
        elif self.synced and placement == current and self.result.fen:
            self.pending = None
            return self.result

        if placement != self.pending:
            self.pending = placement
            self.pending_since = captured_at
            self.result = Tracking("Waiting for the board to settle")
            return self.result
        if captured_at - self.pending_since < SETTLE_SECONDS:
            return self.result

        if opening is not None and opening.uci() != confirmed_opening:
            san = chess.Board().san(opening)
            self.result = Tracking(f"Confirm the move list contains only 1. {san}", opening_move=opening.uci())
            return self.result
        if new_game:
            self.board.reset()
            self.terminal = None
        if opening is not None:
            self.board.push(opening)
        elif self.synced and not new_game and placement != current:
            if placement != self.rejected:
                path = matching_path(self.board, placement)
                if path is None:
                    self.rejected = placement
                else:
                    for move in path:
                        self.board.push(move)
            if placement == self.rejected:
                self.result = Tracking("Uncertain position · waiting for a verified position or a new game")
                return self.result

        self.synced = True
        self.pending = None
        self.rejected = None
        turn = "White" if self.board.turn else "Black"
        last = self.board.peek().uci() if self.board.move_stack else "—"
        outcome = self.board.outcome()
        if outcome:
            reason = outcome.termination.name.replace("_", " ").capitalize()
            winner = "Draw" if outcome.winner is None else ("White wins" if outcome.winner else "Black wins")
            message = f"{reason} · {winner}"
        else:
            suffix = " · check" if self.board.is_check() else ""
            message = f"{turn} to move · last move {last}{suffix}"
        self.result = Tracking(message, self.board.fen(en_passant="fen"), outcome is not None)
        if outcome:
            # Keep the verified terminal FEN for display, but release the
            # preceding move history. Repetition outcomes are already recorded.
            self.terminal = self.result
            self.board.clear_stack()
        return self.result
