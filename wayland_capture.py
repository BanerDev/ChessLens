"""Qt Wayland ScreenCast helper, invoked through ChessLens.py."""
import os
import queue
import struct
from threading import Thread
import time

BOARD_PIXELS = 512
FRAME_BYTES = BOARD_PIXELS ** 2 * 3
HEADER = struct.Struct("<df")  # monotonic callback seconds, preparation milliseconds
PACKET_BYTES = HEADER.size + FRAME_BYTES
CAPTURE_HZ = 30
MAX_FRAME_AGE = 0.35


def run(region):
    os.environ["QT_QPA_PLATFORM"] = "wayland"
    os.environ["QT_MEDIA_BACKEND"] = "ffmpeg"

    from PySide6.QtCore import Qt, QTimer
    from PySide6.QtGui import QImage
    from PySide6.QtMultimedia import QMediaCaptureSession, QScreenCapture, QVideoSink
    from PySide6.QtWidgets import QApplication
    import sys

    x, y, width, height = region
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
        nonlocal next_frame
        started = time.monotonic()
        if not frame.isValid() or started < next_frame or packets.full():
            return
        next_frame = started + 1 / CAPTURE_HZ
        image = frame.toImage()
        if image.isNull():
            return
        if x < 0 or y < 0 or x + width > image.width() or y + height > image.height():
            print("Selected region exceeds the shared monitor", file=sys.stderr)
            app.exit(2)
            return

        image = image.copy(x, y, width, height).scaled(
            BOARD_PIXELS, BOARD_PIXELS, Qt.IgnoreAspectRatio, Qt.SmoothTransformation
        ).convertToFormat(QImage.Format.Format_BGR888)
        pixels = image.bits().tobytes()
        duration = (time.monotonic() - started) * 1000
        packets.put_nowait(HEADER.pack(started, duration) + pixels)

    def error_occurred(_error, message):
        print(f"Wayland capture error: {message}", file=sys.stderr)
        app.exit(2)

    sink.videoFrameChanged.connect(receive_frame)
    capture.errorOccurred.connect(error_occurred)
    QTimer.singleShot(0, lambda: capture.setActive(True))
    code = app.exec()
    capture.setActive(False)
    return code
