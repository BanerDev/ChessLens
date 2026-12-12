"""Persistent Stockfish worker with revisioned results for the Qt consumer."""
from dataclasses import dataclass
import os
from pathlib import Path
import shutil
from threading import Condition, Thread
import time

import chess
import chess.engine


@dataclass(frozen=True)
class EngineResult:
    revision: int
    text: str
    move: str | None = None


def validated_board(fen):
    if len(fen.split()) != 6:
        raise ValueError("Expected a complete FEN")
    board = chess.Board(fen)
    if not board.is_valid():
        raise ValueError("Invalid position")
    return board


def validated_result(board, info, revision, elapsed):
    pv = info.get("pv")
    if not pv or pv[0] not in board.legal_moves:
        raise ValueError("Stockfish returned no legal move for this position")
    move = pv[0]
    score = info["score"].white()
    evaluation = f"Mate {score.mate()}" if score.is_mate() else f"{score.score() / 100:+.2f}"
    return EngineResult(
        revision,
        f"{board.san(move)} ({move.uci()}) · {evaluation} White\n"
        f"Depth {info.get('depth', '—')} · {elapsed:.0f} ms",
        move.uci(),
    )


def open_engine():
    bundled = Path(__file__).parent / "engine/stockfish/stockfish-linux-x86-64-universal"
    binary = os.environ.get("CHESSLENS_STOCKFISH") or (
        str(bundled) if os.access(bundled, os.X_OK) else shutil.which("stockfish")
    )
    if not binary:
        raise FileNotFoundError("Stockfish executable unavailable")
    engine = chess.engine.SimpleEngine.popen_uci(binary, timeout=3)
    try:
        engine.configure({"Threads": 2, "Hash": 64})
    except Exception:
        engine.close()
        raise
    return engine


class PracticeEngine:
    def __init__(self, emit, *, engine_factory=open_engine):
        self.emit = emit
        self.engine_factory = engine_factory
        self.condition = Condition()
        self.requested = None
        self.requested_board = None
        self.revision = 0
        self.enabled = False
        self.closed = False
        self.fresh_until = 0.0
        self.thread = Thread(target=self.run, name="chesslens-stockfish")
        self.thread.start()

    def set_enabled(self, enabled):
        with self.condition:
            self.enabled = enabled
            self.requested = None
            self.requested_board = None
            self.revision += 1
            self.condition.notify()

    def submit(self, fen, *, board=None, fresh_until=0.0):
        with self.condition:
            if self.closed or not self.enabled:
                return
            expired = self.fresh_until < time.monotonic()
            self.fresh_until = fresh_until
            if fen == self.requested and not (fen and expired):
                return
            self.requested = fen
            self.requested_board = board.copy() if fen and board is not None else None
            self.revision += 1
            text = "Analysing…" if fen else "Waiting for a verified position on your turn"
            self.emit(EngineResult(self.revision, text))
            self.condition.notify()

    def is_current(self, result):
        with self.condition:
            return (
                not self.closed and self.enabled and self.revision == result.revision
                and (result.move is None or time.monotonic() <= self.fresh_until)
            )

    def run(self):
        engine = None
        handled = 0
        try:
            while True:
                with self.condition:
                    self.condition.wait_for(lambda: self.closed or self.revision != handled)
                    if self.closed:
                        return
                    handled, fen, history = self.revision, self.requested, self.requested_board
                if fen is None:
                    continue

                try:
                    board = validated_board(fen)
                    if history is not None:
                        if history.fen(en_passant="fen") != fen:
                            raise ValueError("Stockfish request history does not match the position")
                        board = history
                    if board.is_game_over():
                        result = EngineResult(handled, "Game complete")
                    else:
                        if engine is None:
                            engine = self.engine_factory()
                        started = time.perf_counter()
                        info = engine.analyse(board, chess.engine.Limit(time=0.1))
                        elapsed = (time.perf_counter() - started) * 1000
                        result = validated_result(board, info, handled, elapsed)
                except (chess.engine.EngineError, TimeoutError) as error:
                    if engine is not None:
                        engine.close()
                        engine = None
                    result = EngineResult(handled, f"Stockfish connection failed · {error}")
                except (OSError, ValueError, KeyError) as error:
                    result = EngineResult(handled, f"Analysis unavailable · {error}")

                if self.is_current(result):
                    self.emit(result)
        finally:
            if engine is not None:
                try:
                    engine.quit()
                except (chess.engine.EngineError, TimeoutError, OSError):
                    engine.close()

    def close(self):
        with self.condition:
            self.closed = True
            self.condition.notify()
        self.thread.join()
