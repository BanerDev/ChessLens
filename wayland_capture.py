"""Qt Wayland ScreenCast helper, invoked through ChessLens.py."""
import os
import queue
import struct
from threading import Thread
import time

BOARD_PIXELS = 512
FRAME_BYTES = BOARD_PIXELS ** 2 * 3
HEADER = struct.Struct("<df4i")  # timestamp, preparation ms, native board rectangle
PACKET_BYTES = HEADER.size + FRAME_BYTES
REVIEW_BYTES = 8192
CAPTURE_HZ = 30
MAX_FRAME_AGE = 0.35


def run(region, *, screen_review=False):
    os.environ["QT_QPA_PLATFORM"] = "wayland"
    os.environ["QT_MEDIA_BACKEND"] = "ffmpeg"

    import hashlib
    import json
    import subprocess
    import cv2
    import numpy as np
    from board_alignment import find_board, grid_intact
    from screen_moves import bot_markers, is_bot_game, move_panel, ocr_config, read_panel, ScreenHistory
    from PySide6.QtCore import QTimer
    from PySide6.QtGui import QImage
    from PySide6.QtMultimedia import QMediaCaptureSession, QScreenCapture, QVideoSink
    from PySide6.QtWidgets import QApplication
    import sys

    x, y, width, height, screen_width, screen_height = region
    margin = max(24, round(max(width, height) * 0.09))
    left, top = max(0, x - margin), max(0, y - margin)
    right, bottom = min(screen_width, x + width + margin), min(screen_height, y + height + margin)
    rough = (x - left, y - top, width, height)
    aligned = None
    proposed = None
    next_probe = 0.0
    missing_sent = False
    empty = bytes(FRAME_BYTES)
    cv2.setNumThreads(1)
    app = QApplication([])
    capture = QScreenCapture()
    session = QMediaCaptureSession()
    sink = QVideoSink()
    session.setScreenCapture(capture)
    session.setVideoSink(sink)

    packets = queue.Queue(maxsize=1)
    scans = queue.Queue(maxsize=1)
    reading = None
    bot_identity = None
    queued_scan = None
    visible_panel = None
    stable_since = 0.0
    next_frame = 0.0

    def send_frames():
        while True:
            packet = packets.get()
            try:
                sys.stdout.buffer.write(packet)
                sys.stdout.buffer.flush()
            except BrokenPipeError:
                return

    Thread(target=send_frames, daemon=True, name="chesslens-frame-pipe").start()

    def read_moves():
        nonlocal reading, bot_identity
        try:
            binary, language = ocr_config()
        except (OSError, ValueError, subprocess.SubprocessError):
            reading = (None, b"Install Tesseract and a language pack for screen review.")
            return
        while True:
            key, identity, panel, markers = scans.get()
            try:
                if bot_identity is None or bot_identity[0] != identity:
                    bot_identity = (identity, is_bot_game(markers, binary, language))
                bot_game = bot_identity[1]
                result, rows = read_panel(panel, binary=binary, language=language, bot_game=bot_game)
                payload = (b"*" + json.dumps(rows, separators=(",", ":")).encode("utf-8")
                           if result == "*" else b"+" + ScreenHistory(result, rows).to_pgn().encode("utf-8"))
                if len(payload) > REVIEW_BYTES:
                    raise ValueError("The move list is too long for screen review.")
                reading = (key, payload)
            except (OSError, ValueError, subprocess.SubprocessError) as error:
                prefix = b"@" if bot_identity == (identity, True) else b""
                reading = (key, (prefix + str(error).encode("utf-8"))[:REVIEW_BYTES])

    if screen_review:
        Thread(target=read_moves, daemon=True, name="chesslens-move-reader").start()

    def send_packet(timestamp, duration, bounds, pixels, metadata=b""):
        packet = HEADER.pack(timestamp, duration, *bounds) + pixels
        if screen_review:
            packet += metadata.ljust(REVIEW_BYTES, b"\0")
        packets.put_nowait(packet)

    def receive_frame(frame):
        nonlocal next_frame, aligned, proposed, next_probe, missing_sent, rough
        nonlocal queued_scan, visible_panel, stable_since
        started = time.monotonic()
        if not frame.isValid() or started < next_frame or packets.full():
            return
        next_frame = started + 1 / CAPTURE_HZ
        image = frame.toImage()
        if image.isNull():
            return
        if (image.width(), image.height()) != (screen_width, screen_height):
            print("Share the full selected monitor at its native resolution", file=sys.stderr)
            app.exit(2)
            return

        # DPR=1 is required by the selector. Crop native screen pixels before
        # measuring the grid or resampling the recognizer's input.
        crop = image.copy(left, top, right - left, bottom - top).convertToFormat(QImage.Format_BGR888)
        pixels = np.frombuffer(crop.bits(), np.uint8).reshape(crop.height(), crop.bytesPerLine())
        matrix = pixels[:, :crop.width() * 3].reshape(crop.height(), crop.width(), 3)
        if started >= next_probe:
            next_probe = started + 0.25
            if aligned is not None and not grid_intact(matrix, aligned):
                rough = aligned
                aligned = None
                proposed = None
            if aligned is None:
                candidate = find_board(matrix, rough, wider=True) if screen_review else find_board(matrix, rough)
                if candidate is None and not screen_review:
                    candidate = find_board(matrix, rough, wider=True)
                if candidate is not None and candidate == proposed:
                    aligned = candidate
                proposed = candidate
        if aligned is None:
            if not missing_sent:
                send_packet(started, 0.0, (0, 0, 0, 0), empty)
                missing_sent = True
            return

        bx, by, bw, bh = aligned
        board = matrix[by:by + bh, bx:bx + bw]
        interpolator = cv2.INTER_AREA if min(bw, bh) >= BOARD_PIXELS else cv2.INTER_LINEAR
        pixels = cv2.resize(board, (BOARD_PIXELS, BOARD_PIXELS), interpolation=interpolator).tobytes()
        metadata = b""
        if screen_review:
            panel = move_panel(matrix, aligned)
            markers = bot_markers(matrix, aligned)
            fingerprint = hashlib.blake2s()
            for marker in markers:
                fingerprint.update(marker.tobytes())
            identity = fingerprint.digest()
            fingerprint.update(panel.tobytes())
            key = fingerprint.digest()
            if bot_identity == (identity, True):
                metadata = b"@"
            if key != visible_panel:
                visible_panel = key
                stable_since = started
            latest = reading
            if latest is not None and latest[0] is None:
                metadata = latest[1]
            else:
                if key != queued_scan and started - stable_since >= 0.35 and not scans.full():
                    scans.put_nowait((key, identity, panel.copy(), tuple(marker.copy() for marker in markers)))
                    queued_scan = key
                if latest is not None and latest[0] == key:
                    metadata = latest[1]
        duration = (time.monotonic() - started) * 1000
        send_packet(started, duration, (left + bx, top + by, bw, bh), pixels, metadata)
        missing_sent = False

    def error_occurred(_error, message):
        print(f"Wayland capture error: {message}", file=sys.stderr)
        app.exit(2)

    sink.videoFrameChanged.connect(receive_frame)
    capture.errorOccurred.connect(error_occurred)
    QTimer.singleShot(0, lambda: capture.setActive(True))
    code = app.exec()
    capture.setActive(False)
    return code
