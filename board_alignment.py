"""Locate a square, axis-aligned chess grid inside a rough desktop crop."""
import cv2
import numpy as np


def edge_profile(image, *, horizontal=False):
    """Fraction of scan lines crossing a colour edge at each pixel boundary."""
    if horizontal:
        image = image.transpose(1, 0, 2)
    samples = np.ascontiguousarray(image[2::4])
    delta = cv2.absdiff(samples[:, 1:], samples[:, :-1])
    return np.r_[0.0, (delta.max(axis=2) >= 23).mean(axis=0), 0.0]


def axis_candidates(profile, offset, size):
    extent = len(profile) - 1
    pad = max(20, round(size * 0.18))
    widths = np.arange(max(80, size - pad), min(extent, size + pad) + 1)
    if not len(widths):
        return []

    lefts = np.arange(max(0, offset - pad), min(extent, offset + pad) + 1)
    spans = widths[:, None]
    boundaries = lefts[None, :, None] + np.rint(spans[:, :, None] * np.arange(1, 8) / 8).astype(int)
    # Rasterized cells are sometimes one pixel wider than their neighbours.
    peaks = cv2.dilate(profile.astype(np.float32)[None, :], np.ones((1, 5), np.uint8))[0]
    strengths = peaks[np.minimum(boundaries, extent)]
    scores = 0.65 * strengths.mean(axis=2) + 0.35 * strengths.min(axis=2)
    # Six distinct internal transitions must support each axis. Without
    # this check, a rectangular pattern can be clipped to a weaker square
    # candidate that agrees with only part of the visible checkerboard.
    supported = np.partition(strengths, 1, axis=2)[:, :, 1] >= 0.18
    scores[(lefts + spans > extent) | ~supported] = 0
    candidates = []
    for _ in range(18):
        row, col = np.unravel_index(scores.argmax(), scores.shape)
        score = float(scores[row, col])
        if score < 0.15:
            break
        start, width = int(lefts[col]), int(widths[row])
        predicted = boundaries[row, col]
        hits = []
        for position in predicted:
            low, high = max(0, position - 2), min(extent, position + 2)
            hits.append(low + profile[low:high + 1].argmax())
        step = float(np.dot(np.arange(-3, 4), hits) / 28)
        center = float(np.mean(hits))
        start, end = round(center - 4 * step), round(center + 4 * step)
        if (0 <= start < end <= extent and max(abs(np.asarray(hits) - center - np.arange(-3, 4) * step)) <= 2
                and not any(abs(start - left) <= 2 and abs(end - right) <= 2 for _, left, right in candidates)):
            candidates.append((score, start, end))
        scores[max(0, row - 5):row + 6, max(0, col - 4):col + 5] = 0
    return candidates


def checker_score(image, bounds):
    x, y, width, height = bounds
    # Background samples near the corners of every tile avoid the piece and
    # coordinate labels. Several outliers can be last-move or selected squares.
    offsets = np.array([0.17, 0.23, 0.77, 0.83])
    xs = x + ((np.arange(8)[:, None] + offsets) * width / 8).astype(int)
    ys = y + ((np.arange(8)[:, None] + offsets) * height / 8).astype(int)
    patches = image[ys[:, None, :, None], xs[None, :, None, :]]
    colours = np.median(patches.reshape(8, 8, 16, 3), axis=2)
    parity = np.indices((8, 8)).sum(axis=0) % 2 == 0
    bases = np.median(colours[parity], axis=0), np.median(colours[~parity], axis=0)
    separation = float(np.max(np.abs(bases[0] - bases[1])))
    if separation < 23:
        return 0.0
    expected = np.where(parity[:, :, None], bases[0], bases[1])
    agrees = np.max(np.abs(colours - expected), axis=2) <= max(12, separation * 0.35)
    if (int(agrees.sum()) < 51 or min(agrees[0].sum(), agrees[-1].sum(),
                                     agrees[:, 0].sum(), agrees[:, -1].sum()) < 5):
        return 0.0
    return float(agrees.mean())


def find_board(image, rough):
    """Return a native-pixel (x, y, width, height) with exclusive far edges."""
    x, y, width, height = rough
    columns = axis_candidates(edge_profile(image), x, width)
    rows = axis_candidates(edge_profile(image, horizontal=True), y, height)
    best = None
    for x_score, left, right in columns:
        for y_score, top, bottom in rows:
            w, h = right - left, bottom - top
            if abs(w - h) > max(3, 0.005 * max(w, h)):
                continue
            bounds = left, top, w, h
            checked = checker_score(image, bounds)
            if not checked:
                continue
            score = x_score + y_score + checked - 0.001 * abs(w - h)
            if best is None or score > best[0]:
                best = score, bounds
    return best[1] if best else None


def grid_intact(image, bounds):
    """Check that both sets of internal edges still align with the locked crop."""
    x, y, w, h = bounds
    board = image[y:y + h, x:x + w]
    for horizontal, extent in ((False, w), (True, h)):
        profile = edge_profile(board, horizontal=horizontal)
        lines = np.rint(np.arange(1, 8) * extent / 8).astype(int)
        if sum(float(profile[line - 2:line + 3].max()) >= 0.16 for line in lines) < 5:
            return False
    return bool(checker_score(image, bounds))
