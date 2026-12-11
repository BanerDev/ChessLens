"""Read a visible Chess.com review or computer-game move list from desktop pixels."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from functools import lru_cache
import os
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


def read_word(mask, binary, language, *, psm=7):
    rows, columns = np.nonzero(mask)
    if not len(rows):
        return ""
    glyph = mask[rows.min():rows.max() + 1, columns.min():columns.max() + 1]
    return read_glyph(glyph.tobytes(), glyph.shape, binary, language, psm)


@lru_cache(maxsize=1024)
def read_glyph(data, shape, binary, language, psm):
    glyph = 255 - np.frombuffer(data, dtype=np.uint8).reshape(shape) * 255
    glyph = cv2.resize(glyph, None, fx=5, fy=5, interpolation=cv2.INTER_CUBIC)
    glyph = cv2.copyMakeBorder(glyph, 18, 18, 18, 18, cv2.BORDER_CONSTANT, value=255)
    started, png = cv2.imencode(".png", glyph)
    if not started:
        return ""
    output = subprocess.run([binary, "stdin", "stdout", "-l", language, "--psm", str(psm)],
                            input=png.tobytes(), capture_output=True, timeout=3, check=True,
                            env={**os.environ, "OMP_THREAD_LIMIT": "1"})
    return re.sub(r"\s+", "", output.stdout.decode("utf-8"))


SAN_PATTERN = re.compile(r"(?:O-O(?:-O)?|[KQRBN]?[a-h]?[1-8]?x?[a-h][1-8](?:=[QRBN])?)[+#]?")


def notation(text, icon):
    text = text.strip(".,;:|?!").replace("—", "-").replace("–", "-")
    if text in {"0-0", "0-0-0"}:
        text = text.replace("0", "O")
    if text.isupper() and len(text) == 2:
        text = text.lower()
    if text.startswith("X"):
        text = "x" + text[1:]
    repairs = {"s": "5", "a": "4", "g": "6"}
    if not icon:
        doubled = re.fullmatch(r"(.*[a-h])([sa])([45])", text)
        if doubled and repairs[doubled[2]] == doubled[3]:
            return doubled[1] + doubled[3]
    return re.sub(r"([a-h])([sag])(?=[+#=]|$)",
                  lambda found: found[1] + repairs[found[2]], text)


def glyph_vector(mask):
    rows = np.flatnonzero(mask.any(axis=1))
    if not len(rows):
        return None
    return cv2.resize(mask[rows[0]:rows[-1] + 1].astype(np.float32), (14, 18),
                      interpolation=cv2.INTER_AREA)


def recognize_cell(contrast, binary, language, rank_templates):
    mask = contrast >= 65
    runs = spans(mask.any(axis=0))
    if not len(runs):
        raise ValueError("A move cell is unreadable.")
    first, end = runs[0]
    icon = (len(runs) > 1 and end - first >= 8
            and np.count_nonzero(mask[:, first:end].any(axis=1)) >= 11 and runs[1, 0] - end >= 3)
    if icon:
        contrast = contrast[:, runs[1, 0]:]
        mask = contrast >= 65

    readings = [read_word(mask, binary, language)]
    options = {text} if SAN_PATTERN.fullmatch(text := notation(readings[0], icon)) else set()
    if not options:
        for threshold, psm in ((65, 8), (54, 8), (78, 7), (95, 7)):
            raw = read_word(contrast >= threshold, binary, language, psm=psm)
            readings.append(raw)
            text = notation(raw, icon)
            if SAN_PATTERN.fullmatch(text):
                options.add(text)

    # Digits sometimes OCR as letters. Compare the last isolated character
    # against the numbered rows of this same pane, rather than inventing a rank.
    if rank_templates and not any(option.startswith("O-O") for option in options):
        last_x, end_x = spans(mask.any(axis=0))[-1]
        vector = glyph_vector(mask[:, last_x:end_x])
        scores = sorted((float(np.abs(vector - sample).mean()), digit)
                        for digit, sample in rank_templates.items())
        for error, digit in scores:
            if error > 0.30 or error - scores[0][0] > 0.05:
                break
            for raw in (*readings, *tuple(options)):
                cleaned = notation(raw, icon)
                if len(cleaned) >= 2 and cleaned[-2] in "abcdefgh":
                    text = cleaned[:-1] + digit
                    if SAN_PATTERN.fullmatch(text):
                        options.add(text)
    if not options:
        raise ValueError("A move cell is unreadable.")
    return tuple(sorted(options)), bool(icon)


def read_panel(panel, *, binary, language, bot_game=False):
    if panel.shape[0] < 80 or panel.shape[1] < 190:
        raise ValueError("Keep the game board and move panel visible.")
    gray = cv2.cvtColor(panel, cv2.COLOR_BGR2GRAY)
    rail = ink(gray[:, :60])
    candidates = [(a, b) for a, b in spans(rail.any(axis=1)) if 7 <= b - a <= 19]
    rows = []
    result = None
    previous_y = None
    for y, bottom in candidates[:132]:
        label = read_word(rail[y:bottom], binary, language).replace("–", "-").replace("—", "-")
        if not rows and label not in {"1.", "1"}:
            continue
        if previous_y is not None and not 17 <= y - previous_y <= 44:
            if bot_game:
                break
            rows.clear()
            previous_y = None
            continue
        end = label.replace("O", "0").replace("o", "0")
        if end in COMPLETED_RESULTS and rows:
            result = end
            break
        expected = len(rows) + 1
        if label.rstrip(".") != str(expected):
            rows.clear()
            previous_y = None
            continue
        rows.append((y, bottom))
        previous_y = y
    if not rows or (result is None and not bot_game):
        raise ValueError("Show the move list from move 1 through its result, or open Play Bots.")

    rank_templates = {}
    for rank, (y, bottom) in enumerate(rows[:8], 1):
        first, end = spans(rail[y:bottom].any(axis=0))[0]
        vector = glyph_vector(rail[y:bottom, first:end])
        if vector is not None:
            rank_templates[str(rank)] = vector

    cells = []
    for y, bottom in rows:
        region = gray[max(0, y - 5):min(bottom + 3, len(gray)), 64:]
        contrast = np.abs(region.astype(np.float32) - np.median(region, axis=1, keepdims=True))
        runs = spans((contrast >= 65).any(axis=0))
        groups = np.split(runs, np.flatnonzero(runs[1:, 0] - runs[:-1, 1] > 23) + 1)
        if not 1 <= len(groups) <= 2 or not len(runs):
            raise ValueError("Could not isolate the two move columns.")
        if cells and len(cells[-1]) != 2:
            raise ValueError("A move is missing before the end of the list.")
        if groups[0][0, 0] > 75:
            raise ValueError("The White move column is missing.")
        cells.append([contrast[:, group[0, 0]:group[-1, 1]] for group in groups])

    def read_row(job):
        number, row = job
        try:
            return [recognize_cell(cell, binary, language, rank_templates) for cell in row]
        except ValueError as error:
            raise ValueError(f"Move {number}: {error}") from error

    with ThreadPoolExecutor(max_workers=4) as pool:
        moves = list(pool.map(read_row, enumerate(cells, 1)))
    return result or "*", moves


def bot_markers(frame, bounds):
    x, y, width, _ = bounds
    return (frame[36:min(y, 94), :frame.shape[1] // 2],
            frame[max(0, y - 60):y, x + width:x + width + 560])


def is_bot_game(markers, binary, language):
    address, header = markers
    if min(address.shape[:2]) == 0 or min(header.shape[:2]) == 0:
        return False
    gray = cv2.cvtColor(header[:, header.shape[1] // 5:], cv2.COLOR_BGR2GRAY)
    header_text = read_word(ink(gray), binary, language).lower()
    if not re.search(r"playboe?ts", header_text):
        return False
    address = address.astype(np.int16)
    red = address[:, :, 2] - np.maximum(address[:, :, 0], address[:, :, 1]) >= 38
    gray = cv2.cvtColor(address.astype(np.uint8), cv2.COLOR_BGR2GRAY)
    for mask in (red, ink(gray)):
        runs = spans(mask.any(axis=0))
        for group in np.split(runs, np.flatnonzero(runs[1:, 0] - runs[:-1, 1] > 9) + 1):
            if not len(group) or group[-1, 1] - group[0, 0] < 95:
                continue
            text = read_word(mask[:, group[0, 0]:group[-1, 1]], binary, language).lower()
            if re.fullmatch(r"(?:https?://)?(?:www\.)?chess\.com/play/computer/?", text):
                return True
    return False


@dataclass(frozen=True)
class ScreenHistory:
    result: str
    rows: list

    def to_pgn(self, placements=()):
        paths = [(chess.Board(), [])]
        for row in self.rows:
            for text, icon in row:
                paths = self.advance(paths, text, icon)
                if not paths or len(paths) > 64:
                    raise ValueError("The on-screen moves cannot be verified unambiguously.")
        if placements:
            paths = [(board, sans) for board, sans in paths if board.board_fen() in placements]
            if not paths:
                raise ValueError("The on-screen moves do not match the board.")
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
        choices = (text,) if isinstance(text, str) else text
        choices = {choice.rstrip("+#") for choice in choices}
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
                if candidate.rstrip("+#") not in choices:
                    continue
                trial = board.copy()
                trial.push(move)
                advanced.append((trial, [*sans, san]))
                if len(advanced) > 64:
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
