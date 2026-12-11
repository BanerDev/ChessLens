"""Read a visible Chess.com completed-game move list from desktop pixels."""
from dataclasses import dataclass
import re
import shutil
import subprocess

import chess
import cv2
import numpy as np

from game_review import COMPLETED_RESULTS


def spans(mask):
    return np.flatnonzero(np.diff(np.r_[False, mask, False])).reshape(-1, 2)


def move_panel(frame, bounds):
    x, y, w, _ = bounds
    return frame[min(y + 64, frame.shape[0]):, x + w + 22:x + w + 330]


def ink(image):
    # Standard light and dark panels both have small areas of contrasting text.
    background = np.median(image, axis=1, keepdims=True)
    return np.abs(image.astype(np.float32) - background) >= 65


def read_word(mask, binary, language):
    rows, columns = np.nonzero(mask)
    if not len(rows):
        return ""
    glyph = mask[rows.min():rows.max() + 1, columns.min():columns.max() + 1]
    glyph = cv2.resize(255 - glyph.astype(np.uint8) * 255, None, fx=5, fy=5,
                       interpolation=cv2.INTER_CUBIC)
    glyph = cv2.copyMakeBorder(glyph, 18, 18, 18, 18, cv2.BORDER_CONSTANT, value=255)
    started, png = cv2.imencode(".png", glyph)
    if not started:
        return ""
    output = subprocess.run([binary, "stdin", "stdout", "-l", language, "--psm", "7"],
                            input=png.tobytes(), capture_output=True, timeout=3, check=True)
    return re.sub(r"\s+", "", output.stdout.decode("utf-8"))


def notation(text, icon):
    text = text.strip(".,;:|").replace("—", "-").replace("–", "-")
    if text in {"0-0", "0-0-0"}:
        text = text.replace("0", "O")
    if text.isupper() and len(text) == 2:
        text = text.lower()
    # Common glyph confusions in the destination-rank slot at UI font sizes.
    repairs = {"s": "5", "a": "4", "g": "6"}
    if not icon:
        doubled = re.fullmatch(r"([a-h])([sa])([45])", text)
        if doubled and repairs[doubled[2]] == doubled[3]:
            return doubled[1] + doubled[3]
    return re.sub(r"([a-h])([sag])(?=[+#=]|$)",
                  lambda found: found[1] + repairs[found[2]], text)


def recognize_cell(mask, binary, language):
    runs = spans(mask.any(axis=0))
    if not len(runs):
        raise ValueError("A move cell is unreadable.")
    # Chess.com often draws an icon before the SAN text. Preserve the fact that
    # a figurine was present, then resolve its identity through legal replay.
    icon = False
    if len(runs) > 1:
        first, end = runs[0]
        next_start = runs[1][0]
        width = end - first
        height = np.count_nonzero(mask[:, first:end].any(axis=1))
        if width >= 8 and height >= 11 and next_start - end >= 3:
            icon = True
            mask = mask[:, next_start:]
    text = notation(read_word(mask, binary, language), icon)
    if not re.fullmatch(r"(?:O-O(?:-O)?|[KQRBN]?[a-h]?[1-8]?x?[a-h][1-8](?:=[QRBN])?)[+#]?", text):
        raise ValueError("A move cell is unreadable.")
    return text, icon


def read_panel(panel, *, binary, language):
    if panel.shape[0] < 80 or panel.shape[1] < 190:
        raise ValueError("Keep the completed game's board and move panel visible.")
    gray = cv2.cvtColor(panel, cv2.COLOR_BGR2GRAY)
    rail = ink(gray[:, :60])
    candidates = [(a, b) for a, b in spans(rail.any(axis=1)) if 7 <= b - a <= 19]
    # Search the number rail, then require consecutive numbering through the
    # explicit result row. Partial/scrolling lists cannot seed analysis.
    moves = []
    previous_y = None
    for y, bottom in candidates[:132]:
        label = read_word(rail[y:bottom], binary, language).replace("–", "-").replace("—", "-")
        if not moves and label not in {"1.", "1"}:
            continue
        if previous_y is not None and not 17 <= y - previous_y <= 44:
            moves.clear()
            previous_y = None
            continue
        result = label.replace("O", "0").replace("o", "0")
        if result in COMPLETED_RESULTS and moves:
            return result, moves
        expected = len(moves) + 1
        if label.rstrip(".") != str(expected):
            moves.clear()
            previous_y = None
            continue

        region = ink(gray[max(0, y - 5):min(bottom + 3, len(gray)), 64:])
        runs = spans(region.any(axis=0))
        groups = np.split(runs, np.flatnonzero(runs[1:, 0] - runs[:-1, 1] > 23) + 1)
        if not 1 <= len(groups) <= 2 or not len(runs):
            raise ValueError("Could not isolate the two move columns.")
        if moves and len(moves[-1]) != 2:
            raise ValueError("A move is missing before the end of the list.")
        if groups[0][0, 0] > 75:
            raise ValueError("The White move column is missing.")
        moves.append([recognize_cell(region[:, group[0, 0]:group[-1, 1]], binary, language)
                      for group in groups])
        previous_y = y
    raise ValueError("Show the move list from move 1 through its completed-game result.")


@dataclass(frozen=True)
class ScreenHistory:
    result: str
    rows: list

    def to_pgn(self):
        paths = [(chess.Board(), [])]
        for row in self.rows:
            for text, icon in row:
                paths = self.advance(paths, text, icon)
                if not paths or len(paths) > 24:
                    raise ValueError("The on-screen moves cannot be verified unambiguously.")
        if len(paths) != 1:
            raise ValueError("The on-screen moves admit multiple legal histories.")
        _, sans = paths[0]
        tokens = []
        for i, san in enumerate(sans):
            if i % 2 == 0:
                tokens.append(f"{i // 2 + 1}.")
            tokens.append(san)
        return " ".join((*tokens, self.result))

    @staticmethod
    def advance(paths, text, icon):
        advanced = []
        for board, sans in paths:
            if board.is_game_over():
                continue
            for move in board.legal_moves:
                san = board.san(move)
                # A missing check symbol does not change the identified move.
                candidate = san[1:] if icon and san[0] in "KQRBN" else san
                if icon and san[0] not in "KQRBN":
                    continue
                if candidate.rstrip("+#") != text.rstrip("+#"):
                    continue
                trial = board.copy()
                trial.push(move)
                advanced.append((trial, [*sans, san]))
                if len(advanced) > 24:
                    return advanced
        return advanced


def ocr_config():
    binary = shutil.which("tesseract")
    if not binary:
        raise ValueError("Screen review requires Tesseract OCR.")
    result = subprocess.run([binary, "--list-langs"], capture_output=True, text=True, timeout=3, check=True)
    languages = set(result.stdout.splitlines()[1:])
    for language in ("eng", "afr"):
        if language in languages:
            return binary, language
    raise ValueError("Install the English Tesseract language pack for screen review.")
