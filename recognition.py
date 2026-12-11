"""Calibrated tile recognition and overlay colour compensation."""
from pathlib import Path
from tempfile import NamedTemporaryFile

import chess
import cv2
import numpy as np

from tracker import WHITE_OPENINGS

START_POSITION = "rnbqkbnr" + "pppppppp" + "." * 32 + "PPPPPPPP" + "RNBQKBNR"
OVERLAY_BGR = ((255, 255, 0), (255, 0, 255))
OVERLAY_ALPHA = 89
LIGHT_TILES = np.indices((8, 8)).sum(axis=0) % 2 == 0
START_OCCUPIED = np.array(list(START_POSITION)) != "."


def tiles_of(frame):
    if frame.shape != (512, 512, 3) or frame.dtype != np.uint8:
        raise ValueError("Expected a 512 × 512 BGR board")
    return frame.reshape(8, 64, 8, 64, 3).transpose(0, 2, 1, 3, 4)


def extract_features(tiles):
    pixels = tiles[:, 4:-4, 4:-4].reshape(-1, 56, 3)
    blue, green, red = np.moveaxis(pixels, -1, 0)
    brightest = np.maximum(np.maximum(blue, green), red)
    darkest = np.minimum(np.minimum(blue, green), red)
    mask = np.clip((25 - (brightest - darkest).astype(np.float32)) / 12, 0, 1)
    gray = (blue.astype(np.float32) + green + red) / 765
    features = np.stack((mask, gray * mask), axis=-1)
    return cv2.resize(features, (28, pixels.shape[0] // 2),
                      interpolation=cv2.INTER_AREA).reshape(len(tiles), -1)


def calibration_is_black(frame):
    tiles = tiles_of(frame)
    top, bottom = tiles[[0, 7], :, 16:48, 16:48].reshape(2, -1, 3)

    def brightness(samples):
        neutral = samples[np.ptp(samples, axis=1) < 20]
        if not len(neutral):
            raise ValueError("Calibration needs distinct light and dark pieces")
        return float(neutral.mean())

    difference = brightness(top) - brightness(bottom)
    if abs(difference) < 30:
        raise ValueError("Calibration cannot distinguish White and Black")
    return difference > 0


def screen_index(square):
    return (7 - chess.square_rank(square)) * 8 + chess.square_file(square)


def screen_square(square, black=False):
    row, column = 8 - int(square[1]), ord(square[0]) - ord("a")
    return (7 - row, 7 - column) if black else (row, column)


def remove_overlay_tints(frame, expected=(), *, clean_backgrounds=None):
    """Invert visible highlights using recent unobscured square colours when available."""
    if not expected and clean_backgrounds is None:
        return frame
    tiles = tiles_of(frame)
    corners = np.stack([tiles[:, :, y, x] for y in (8, 55) for x in (8, 55)], axis=2)
    background = np.median(corners, axis=2)
    if clean_backgrounds is not None:
        # Keep the last background seen without a matching ChessLens overlay.
        # A site may be tinting this square itself, e.g. to show its last move.
        visible = np.full((8, 8), True)
        for row, column, _ in expected:
            visible[row, column] = False
        clean_backgrounds[visible] = background[visible]
    if not expected:
        return frame

    bases = np.median(background[LIGHT_TILES], axis=0), np.median(background[~LIGHT_TILES], axis=0)
    tints = {}
    for row, column, colour in expected:
        board_base = bases[0 if LIGHT_TILES[row, column] else 1]
        current = background[row, column]
        recent = clean_backgrounds[row, column] if clean_backgrounds is not None else None
        reference = (recent, board_base) if recent is not None and np.isfinite(recent).all() else (board_base,)
        if np.max(np.abs(current - reference[0])) <= 2:
            continue
        rgb = np.asarray(colour)
        for base in reference:
            direction = rgb - base
            delta = current - base
            magnitude = direction @ direction
            if magnitude < 1:
                continue
            alpha = (delta @ direction) / magnitude
            if not 0.008 <= alpha <= (OVERLAY_ALPHA + 8) / 255:
                continue
            error = float(np.max(np.abs(delta - alpha * direction)))
            if error <= 4 and ((row, column) not in tints or error < tints[row, column][0]):
                tints[row, column] = (error, alpha, rgb)
    if not tints:
        return frame

    corrected = frame.copy()
    output = tiles_of(corrected)
    for (row, column), (_, alpha, colour) in tints.items():
        output[row, column] = np.clip(np.rint(
            (tiles[row, column].astype(np.float32) - alpha * colour) / (1 - alpha)
        ), 0, 255).astype(np.uint8)
    return corrected


def to_placement(squares):
    ranks = []
    for start in range(0, 64, 8):
        rank = "".join(squares[start:start + 8])
        for count in range(8, 0, -1):
            rank = rank.replace("." * count, str(count))
        ranks.append(rank)
    return "/".join(ranks)


class BoardRecognizer:
    def __init__(self, frame, *, black=False):
        features = extract_features(tiles_of(frame).reshape(64, 64, 64, 3))
        self._load_templates(features[::-1].copy() if black else features)
        if "".join(self.scan(frame)) != (START_POSITION[::-1] if black else START_POSITION):
            raise ValueError("Calibration cannot distinguish all starting pieces")

    @classmethod
    def calibrate(cls, frame):
        """Build templates only from a frame consistent with the initial setup."""
        black = calibration_is_black(frame)
        features = extract_features(tiles_of(frame).reshape(64, 64, 64, 3))
        if black:
            features = features[::-1].copy()
        area = features[:, ::2].mean(axis=1)
        occupied = area >= 0.12
        if np.any(area[~occupied] > 0.035):
            raise ValueError("Calibration needs a clear board")

        opening = None
        if not np.array_equal(occupied, START_OCCUPIED):
            if black:
                for placement, move in WHITE_OPENINGS.items():
                    start = screen_index(move.from_square)
                    end = screen_index(move.to_square)
                    target = START_OCCUPIED.copy()
                    target[start], target[end] = False, True
                    if np.array_equal(target, occupied):
                        opening = placement
                        features[[start, end]] = features[[end, start]]
                        break
            if opening is None:
                raise ValueError("Calibration needs the standard starting position or White’s first move")

        candidate = cls.__new__(cls)
        candidate._load_templates(features)
        squares = candidate.scan(frame)
        placement = to_placement(squares[::-1] if black else squares)
        if placement != (opening or chess.STARTING_BOARD_FEN):
            raise ValueError("Calibration cannot distinguish all opening pieces")
        # A template cannot validate its own label. Test duplicated starting
        # pieces against the other examples of that piece and its alternatives.
        for index, template in enumerate(candidate.pieces):
            distances = np.abs(candidate.pieces - template).mean(axis=1)
            distances[index] = np.inf
            scores = np.minimum.reduceat(distances, candidate.offsets)
            label = np.searchsorted(candidate.offsets, index, side="right") - 1
            if candidate.labels[label].lower() in ("k", "q"):
                continue
            best = scores.argmin()
            if best != label or scores[best] > 0.09 or np.partition(scores, 1)[1] - scores[best] < 0.012:
                raise ValueError("Calibration needs the standard starting position and a clear board")
        return candidate

    @classmethod
    def load(cls, path):
        instance = cls.__new__(cls)
        templates = np.load(path, allow_pickle=False)
        if not isinstance(templates, np.ndarray):
            templates.close()
            raise ValueError("Invalid calibration profile")
        if (templates.shape != (64, 1568) or templates.dtype.kind != "f"
                or not np.isfinite(templates).all()
                or templates.min() < 0 or templates.max() > 1):
            raise ValueError("Invalid calibration profile")
        instance._load_templates(templates.astype(np.float32, copy=False))
        return instance

    def save(self, path):
        with NamedTemporaryFile(dir=path.parent, suffix=".tmp", delete=False) as file:
            temporary = Path(file.name)
            try:
                np.save(file, self.templates, allow_pickle=False)
                file.close()
                temporary.replace(path)
            finally:
                temporary.unlink(missing_ok=True)

    def _load_templates(self, templates):
        self.templates = templates
        labels = np.array(list(START_POSITION))
        occupied = labels != "."
        area = templates[:, ::2].mean(axis=1)
        if np.any(area[occupied] < 0.12) or np.any(area[~occupied] > 0.035):
            raise ValueError("Calibration needs a tightly cropped, standard starting board")

        order = np.argsort(labels[occupied])
        self.pieces = templates[occupied][order]
        self.labels, self.offsets = np.unique(labels[occupied][order], return_index=True)
        self.previous = None
        self.motion = False
        self.squares = np.full(64, "?")
        self.foreground = None

    def classify(self, features):
        area = features[:, ::2].mean(axis=1)
        result = np.full(len(features), "?")
        result[area < 0.025] = "."
        for index in np.flatnonzero(area >= 0.10):
            distances = np.abs(self.pieces - features[index]).mean(axis=1)
            scores = np.minimum.reduceat(distances, self.offsets)
            best = scores.argmin()
            if scores[best] <= 0.12 and np.partition(scores, 1)[1] - scores[best] >= 0.018:
                result[index] = self.labels[best]
        return result

    def scan(self, frame):
        """Return screen order and classify only tiles whose relevant pixels changed."""
        self.motion = False
        if self.previous is not None:
            delta = cv2.absdiff(frame, self.previous)
            if not cv2.countNonZero(delta.reshape(1, -1)):
                return self.squares.copy()
            inner = tiles_of(delta)[:, :, 4:-4, 4:-4]
            changed = np.fromiter(
                (cv2.countNonZero(tile.reshape(56, -1)) != 0 for row in inner for tile in row),
                dtype=bool, count=64,
            )
        else:
            changed = np.ones(64, dtype=bool)

        if changed.any():
            selected = tiles_of(frame)[changed.reshape(8, 8)]
            features = extract_features(selected)
            foreground = features[:, ::2]
            if self.foreground is None:
                self.foreground = foreground.copy()
            else:
                displacement = np.abs(foreground - self.foreground[changed]).mean(axis=1)
                self.motion = bool(np.any(displacement > 0.025))
                self.foreground[changed] = foreground
            self.squares[changed] = self.classify(features)
        self.previous = frame.copy()
        return self.squares.copy()

    def read(self, frame):
        squares = self.scan(frame)
        return to_placement(squares), int((squares == "?").sum())


class Orientation:
    def __init__(self):
        self.black = None
        self.previous = None
        self.placements = None

    def placements_for(self, squares):
        if self.previous is None or not np.array_equal(squares, self.previous):
            self.previous = squares.copy()
            self.placements = to_placement(squares), to_placement(squares[::-1])
        return self.placements

    def opening_visible(self, squares, *, include_first_move):
        white, black = self.placements_for(squares)
        return (chess.STARTING_BOARD_FEN in (white, black)
                or (include_first_move and black in WHITE_OPENINGS))

    def canonical(self, squares, tracked_placement, *, opening_side=None, new_game=False):
        white, black = self.placements_for(squares)
        if self.black is None or (new_game and opening_side is not None):
            if opening_side is True and (black == chess.STARTING_BOARD_FEN or black in WHITE_OPENINGS):
                self.black = True
            elif opening_side is False and white == chess.STARTING_BOARD_FEN:
                self.black = False
        elif white != black:
            if white == tracked_placement:
                self.black = False
            elif black == tracked_placement:
                self.black = True
        if self.black is None:
            return None
        return black if self.black else white
