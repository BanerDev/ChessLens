
import chess


class PositionTracker:
    def __init__(self):
        self.board = chess.Board()
        self.synced = False

    def observe(self, placement, unknown=0):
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
