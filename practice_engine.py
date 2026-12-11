
import os
import time
import threading

import chess
import chess.engine

from pathlib import Path


class PracticeEngine:
    def __init__(self, emit):
        self.emit = emit
        self.condition = threading.Condition()
        self.requested = None
        self.revision = 0
        self.closed = False

        self.thread = threading.Thread(
            target=self.run, daemon=True
        )
        self.thread.start()

    def submit(self, fen):
        with self.condition:
            if fen == self.requested:
                return

            self.requested = fen
            self.revision += 1

            self.emit(
                "Analysing..." if fen
                else "Analysis inactive or position uncertain"
            )

            self.condition.notify()

    def run(self):
        engine = None
        handled = 0

        try:
            while True:
                with self.condition:
                    self.condition.wait_for(
                        lambda: self.closed or self.revision != handled
                    )

                    if self.closed:
                        break

                    handled = self.revision
                    fen = self.requested

                if fen is None:
                    continue

                try:
                    board = chess.Board(fen)

                    if not board.is_valid():
                        raise ValueError("Invalid position")

                    if board.is_game_over():
                        result = "Game complete"

                    else:
                        if engine is None:
                            directory = Path(__file__).with_name("engine")

                            binary = next(
                                p for p in directory.rglob("stockfish*")
                                if p.is_file() and os.access(p, os.X_OK)
                            )

                            engine = chess.engine.SimpleEngine.popen_uci(
                                str(binary.resolve()), timeout=3
                            )

                            engine.configure({
                                "Threads": 2,
                                "Hash": 64
                            })

                        started = time.perf_counter()

                        info = engine.analyse(
                            board,
                            chess.engine.Limit(time=0.1)
                        )

                        elapsed = (
                            time.perf_counter() - started
                        ) * 1000

                        move = info["pv"][0]
                        score = info["score"].white()

                        if score.is_mate():
                            evaluation = f"Mate {score.mate()}"
                        else:
                            evaluation = f"{score.score() / 100:+.2f}"

                        result = (
                            f"Best move: {board.san(move)} ({move.uci()})\n"
                            f"Evaluation (White): {evaluation}\n"
                            f"Depth: {info.get('depth')}\n"
                            f"Engine time: {elapsed:.2f} ms"
                        )

                except Exception as error:
                    result = f"Engine error: {error}"

                with self.condition:
                    if not self.closed and handled == self.revision:
                        self.emit(result)

        finally:
            if engine is not None:
                try:
                    engine.quit()
                except Exception:
                    engine.close()

    def close(self):
        with self.condition:
            self.closed = True
            self.condition.notify()

        self.thread.join(timeout=5)
