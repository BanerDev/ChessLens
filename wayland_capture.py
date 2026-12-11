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
CAPTURE_HZ = 30
MAX_FRAME_AGE = 0.35


def run(region):
    os.environ["QT_QPA_PLATFORM"] = "wayland"
    os.environ["QT_MEDIA_BACKEND"] = "ffmpeg"

    import cv2
    import numpy as np
    from board_alignment import find_board, grid_intact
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

    def receive_frame(frame):
        nonlocal next_frame, aligned, proposed, next_probe, missing_sent, rough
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
                candidate = find_board(matrix, rough)
                if candidate is None:
                    candidate = find_board(matrix, rough, wider=True)
                if candidate is not None and candidate == proposed:
                    aligned = candidate
                proposed = candidate
        if aligned is None:
            if not missing_sent:
                packets.put_nowait(HEADER.pack(started, 0.0, 0, 0, 0, 0) + empty)
                missing_sent = True
            return

        bx, by, bw, bh = aligned
        board = matrix[by:by + bh, bx:bx + bw]
        interpolator = cv2.INTER_AREA if min(bw, bh) >= BOARD_PIXELS else cv2.INTER_LINEAR
        pixels = cv2.resize(board, (BOARD_PIXELS, BOARD_PIXELS), interpolation=interpolator).tobytes()
        duration = (time.monotonic() - started) * 1000
        packets.put_nowait(HEADER.pack(started, duration, left + bx, top + by, bw, bh) + pixels)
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
