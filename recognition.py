
import numpy as np

START_POSITION = (
    "rnbqkbnr" + "pppppppp" + "." * 32
    + "PPPPPPPP" + "RNBQKBNR"
)


def extract_features(frame):
    if frame.shape[:2] != (512, 512):
        raise ValueError("Expected a 512 x 512 board")

    tiles = (
        frame[:, :, :3].reshape(8, 64, 8, 64, 3)
        .transpose(0, 2, 1, 3, 4)
        .reshape(64, 64, 64, 3)
    )[:, 4:-4, 4:-4]

    b, g, r = np.moveaxis(tiles, -1, 0)

    chroma = (
        np.maximum(np.maximum(b, g), r)
        - np.minimum(np.minimum(b, g), r)
    )

    mask = np.clip(
        (25 - chroma.astype(np.float32)) / 12, 0, 1
    )

    gray = (b.astype(np.float32) + g + r) / 765

    features = np.stack([mask, gray * mask], axis=-1)
    features = features.reshape(64, 28, 2, 28, 2, 2)

    return features.mean(axis=(2, 4)).reshape(64, -1)


class BoardRecognizer:
    def __init__(self, frame):
        self._load_templates(extract_features(frame))

    @classmethod
    def load(cls, path):
        instance = cls.__new__(cls)
        templates = np.load(path, allow_pickle=False)

        if templates.shape != (64, 1568):
            raise ValueError("Invalid calibration profile")

        if not np.isfinite(templates).all():
            raise ValueError("Invalid template values")

        instance._load_templates(templates)
        return instance

    def save(self, path):
        temporary = path.with_suffix(".tmp")

        with temporary.open("wb") as file:
            np.save(file, self.templates)

        temporary.replace(path)

    def _load_templates(self, templates):
        self.templates = templates
        labels = np.array(list(START_POSITION))
        occupied = labels != "."
        area = self.templates[:, ::2].mean(axis=1)

        if np.any(area[occupied] < 0.12) or np.any(area[~occupied] > 0.035):
            raise ValueError(
                "Calibration rejected: reset to the starting position "
                "with White at the bottom and select only the board."
            )

        self.pieces = self.templates[occupied]
        self.labels = labels[occupied]

        self.groups = [
            (piece, self.labels == piece)
            for piece in sorted(set(self.labels))
        ]

    def read(self, frame):
        result = []

        for feature in extract_features(frame):
            area = feature[::2].mean()

            if area < 0.025:
                result.append(".")
                continue

            if area < 0.10:
                result.append("?")
                continue

            distances = np.abs(
                self.pieces - feature
            ).mean(axis=1)

            scores = sorted(
                (float(distances[group].min()), piece)
                for piece, group in self.groups
            )

            if scores[0][0] > 0.12 or scores[1][0] - scores[0][0] < 0.018:
                result.append("?")
            else:
                result.append(scores[0][1])

        ranks = []

        for row in range(8):
            rank = ""
            empty = 0

            for piece in result[row * 8:(row + 1) * 8]:
                if piece == ".":
                    empty += 1
                else:
                    if empty:
                        rank += str(empty)
                        empty = 0

                    rank += piece

            if empty:
                rank += str(empty)

            ranks.append(rank)

        return "/".join(ranks), result.count("?")
